#!/usr/bin/env python3
"""Run history: a SQLite database to query (by you, your AI agent, a script).

Scope: runs only, with their final state and the failure reason already present in the
logs. The database is rebuilt entirely at each import (a few seconds): it holds nothing that
is not in the files, so it can be deleted or moved without loss.

Sources:
  .dashboard/jobs/<id>.log (+ .infos.json)     a dashboard job: command, state, duration
  results/<model>/*.jsonl                      one line per bench task (bench.py)
  understanding/results/<model>/*.jsonl        one line per question (understanding/evaluate.py)

Tables:
  jobs       id, machine, command, tool, model, sampling, start, end, duration_s,
             code, state (done | failed | stopped | paused | running | interrupted),
             reason, results, resumes, log
  tasks      file, line, model, task, family, run, passed, attempts, reason,
             duration_s, prompt_tokens, completion_tokens, prompt_tps, gen_tps, variant
  questions  file, line, model, question, type, level, sampling, recall,
             precision, format_ok, duration_s, prompt_tokens, completion_tokens
  View file_summary: a results file, its jobs and its score.
  Link: jobs.results = tasks.file = questions.file (paths relative to the root).

  tools/runs-history.py import
  tools/runs-history.py jobs [--model qwen4] [--state failed] [--since 2026-12-12]
  tools/runs-history.py sql "SELECT model, count(*) FROM jobs GROUP BY 1"
  tools/runs-history.py schema
"""
import argparse
import json
import os
import re
import socket
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
from benchlib.i18n import _  # noqa: E402

BASE = ROOT_DIR / "knowledge" / "runs.db"
JOBS = ROOT_DIR / ".dashboard" / "jobs"

SCHEMA = """
CREATE TABLE jobs (
  id TEXT PRIMARY KEY, machine TEXT, command TEXT, tool TEXT, model TEXT,
  sampling TEXT, start TEXT, "end" TEXT, duration_s REAL, code INTEGER, state TEXT,
  reason TEXT, results TEXT, resumes TEXT, log TEXT);
CREATE TABLE tasks (
  file TEXT, line INTEGER, model TEXT, task TEXT, family TEXT, run INTEGER,
  passed INTEGER, attempts INTEGER, reason TEXT, duration_s REAL, prompt_tokens INTEGER,
  completion_tokens INTEGER, prompt_tps REAL, gen_tps REAL, variant TEXT,
  PRIMARY KEY (file, line));
CREATE TABLE questions (
  file TEXT, line INTEGER, model TEXT, question TEXT, type TEXT, level TEXT,
  sampling TEXT, recall REAL, precision REAL, format_ok INTEGER, duration_s REAL,
  prompt_tokens INTEGER, completion_tokens INTEGER, PRIMARY KEY (file, line));
CREATE INDEX jobs_model ON jobs (model);
CREATE INDEX tasks_model ON tasks (model, task);
CREATE VIEW file_summary AS
  SELECT f.file, f.model, f.kind, f.n, f.score,
         (SELECT group_concat(t.id || ':' || t.state, ' ') FROM jobs t
           WHERE t.results = f.file) AS jobs
  FROM (SELECT file, model, 'bench' AS kind, count(*) AS n,
               round(100.0 * sum(passed) / count(*), 1) AS score
          FROM tasks GROUP BY file
        UNION ALL
        SELECT file, model, 'questions', count(*), round(100.0 * avg(recall), 1)
          FROM questions GROUP BY file) AS f;
"""

# Log lines that say why a job did not succeed (the last one wins).
PATTERN = re.compile(r"(cannot|Error|error:|cancel|failed|Killed|"
                   r"KeyboardInterrupt|refus|exceeds|out of memory|OOM|paused)", re.I)
END = re.compile(r"^# exit code (-?\d+), (\w+), duration ([\d.]+) s")


def relative(path: str) -> str:
    p = Path(os.path.expanduser(path))
    try:
        return str(p.resolve().relative_to(ROOT_DIR))
    except ValueError:
        return str(p)


def sc(v):
    """Scalar value for SQLite (lists and dicts as JSON)."""
    return json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v


def time_of_day(ts: float) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def option(command: str, name: str) -> str | None:
    m = re.search(rf"{name}[ =](\S+)", command)
    return m.group(1) if m else None


def live_jobs() -> set[str]:
    """Ids of the jobs whose process is still running (BENCH_STOP variable set by the dashboard)."""
    alive = set()
    for env in Path("/proc").glob("[0-9]*/environ"):
        try:
            m = re.search(rb"BENCH_STOP=[^\0]*/([^/\0]+)\.stop", env.read_bytes())
        except OSError:
            continue
        if m:
            alive.add(m.group(1).decode())
    return alive


def read_job(log: Path, machine: str, alive: set[str] = frozenset()) -> tuple:
    lines = log.read_text(errors="replace").splitlines()
    command = lines[0][2:] if lines and lines[0].startswith("$ ") else ""
    code = state = duration = None
    for l in reversed(lines):
        m = END.match(l)
        if m:
            code, state, duration = int(m.group(1)), m.group(2), float(m.group(3))
            break
    ended = log.stat().st_mtime
    start = ended - duration if duration is not None else None
    reason = None
    if state != "done":
        for l in reversed(lines):
            if not l.startswith("# exit code") and PATTERN.search(l):
                reason = l.strip()[:500]
                break
        if reason is None and code not in (None, 0):
            reason = next((l.strip()[:500] for l in reversed(lines)
                          if l.strip() and not l.startswith("#")), None)
    results = None
    for l in lines:
        m = re.match(r"results in (\S+)", l)
        if m:
            results = relative(m.group(1))
            break
    info = {}
    try:
        info = json.loads(log.with_suffix(".infos.json").read_text())
    except (OSError, ValueError):
        pass
    # The tool: the first script of the command (python3 and bash skipped).
    words = [m for m in re.sub(r"\s+#.*$", "", command).split()
            if m not in ("python3", "python", "bash", "sh")]
    tool = re.sub(r"\.(py|sh)$", "", Path(words[0]).name) if words else None
    if state == "done" and info.get("resume"):
        state = "paused"
    if state is None:   # no end line: still running, or cut off (shutdown, crash)
        state = "running" if log.stem in alive else "interrupted"
    return (log.stem, machine, command, tool, option(command, "--model") or info.get("model"),
            option(command, "--sampling"), time_of_day(start) if start else None, time_of_day(ended),
            duration, code, state or "unknown", reason, results,
            relative(option(command, "--resume")) if option(command, "--resume") else None,
            relative(str(log)))


def import_runs(base: Path) -> None:
    base.parent.mkdir(parents=True, exist_ok=True)
    tmp = base.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript(SCHEMA)
    machine = socket.gethostname()
    alive = live_jobs()
    n = {"jobs": 0, "tasks": 0, "questions": 0}
    for j in sorted(JOBS.glob("*.log")):
        db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", read_job(j, machine, alive))
        n["jobs"] += 1
    for f in sorted(ROOT_DIR.glob("results/*/*.jsonl")):
        for i, l in enumerate(f.open(errors="replace"), 1):
            try:
                d = json.loads(l)
            except ValueError:
                continue
            if "task" not in d:
                continue
            db.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", tuple(map(sc, (
                relative(str(f)), i, d.get("model"), d["task"], d.get("family"),
                d.get("seed", d.get("run")), int(bool(d.get("passed"))), d.get("attempts"),
                d.get("failure"), d.get("wall_s"), d.get("prompt_tokens"),
                d.get("completion_tokens"), d.get("prefill_tps"), d.get("gen_tps"),
                ",".join(map(str, d["variant"])) if isinstance(d.get("variant"), list) else d.get("variant")))))
            n["tasks"] += 1
    for f in sorted(ROOT_DIR.glob("understanding/results/*/*.jsonl")):
        for i, l in enumerate(f.open(errors="replace"), 1):
            try:
                d = json.loads(l)
            except ValueError:
                continue
            if "id" not in d or "recall" not in d:
                continue
            db.execute("INSERT INTO questions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", tuple(map(sc, (
                relative(str(f)), i, d.get("model"), d["id"], d.get("type"), d.get("level"),
                d.get("sampling"), d.get("recall"), d.get("precision"),
                None if d.get("format_ok") is None else int(bool(d["format_ok"])),
                d.get("wall_s"), d.get("prompt_tokens"), d.get("completion_tokens")))))
            n["questions"] += 1
    db.commit()
    db.close()
    tmp.replace(base)
    print(_("{base}: {jobs} jobs, {tasks} tasks, {questions} questions").format(
        base=base, jobs=n["jobs"], tasks=n["tasks"], questions=n["questions"]))


def show(db: sqlite3.Connection, sql: str, params=()) -> None:
    cur = db.execute(sql, params)
    names = [c[0] for c in cur.description or []]
    lines = [["" if v is None else str(v) for v in r] for r in cur.fetchall()]
    if not names:
        return
    widths = [min(60, max([len(n)] + [len(r[i]) for r in lines])) for i, n in enumerate(names)]
    print("  ".join(n.ljust(w) for n, w in zip(names, widths)))
    for r in lines:
        print("  ".join(v[:w].ljust(w) for v, w in zip(r, widths)))
    print(_("({n} row(s))").format(n=len(lines)))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base", type=Path, default=BASE)
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("import", help=_("rebuild the database from the logs and the results"))
    t = sp.add_parser("jobs", help=_("list of jobs, most recent first"))
    t.add_argument("--model")
    t.add_argument("--state")
    t.add_argument("--since", help=_("ISO date, e.g. 2026-12-12"))
    t.add_argument("-n", type=int, default=30)
    s = sp.add_parser("sql", help=_("free SQL query (read-only)"))
    s.add_argument("query")
    sp.add_parser("schema", help=_("tables and columns"))
    a = p.parse_args()
    if a.cmd == "import":
        import_runs(a.base)
        return
    if not a.base.exists():
        sys.exit(_("{base} is missing: run \"import\" first").format(base=a.base))
    db = sqlite3.connect(f"file:{a.base}?mode=ro", uri=True)
    if a.cmd == "schema":
        for (sql,) in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL"):
            print(sql.strip() + ";\n")
    elif a.cmd == "sql":
        show(db, a.query)
    else:
        w, params = [], []
        if a.model:
            w.append("model LIKE ?"); params.append(f"%{a.model}%")
        if a.state:
            w.append("state = ?"); params.append(a.state)
        if a.since:
            w.append('"end" >= ?'); params.append(a.since)
        show(db, "SELECT id, model, tool, state, code, round(duration_s/60) AS min, "
                 "substr(\"end\",1,16) AS \"end\", reason FROM jobs"
                 + (" WHERE " + " AND ".join(w) if w else "")
                 + " ORDER BY \"end\" DESC LIMIT ?", (*params, a.n))


if __name__ == "__main__":
    main()
