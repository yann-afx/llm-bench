#!/usr/bin/env python3
"""Summary of a set of dashboard jobs: one line per job (state, duration) and, from its
results file, what it measured; then a summary per model.

    tools/batch-summary.py LIST                 jobs whose logs are listed in LIST (the output
                                             of tools/submit.py, saved to a file)
    tools/batch-summary.py --ids ID [ID…]       these jobs
    tools/batch-summary.py --batch ID           the jobs of a dashboard batch (id of any of them)
    tools/batch-summary.py --since 2026-12-12   jobs started since a date (or a date and time)
    --json                                   for a program (an agent)

Measures, from the results file named in the job's log:
  bench.py run         tasks, passed, passed at the first attempt, failure kinds,
                       median generation and prompt speeds (server timings), s per task;
                       without timings (some engines), tokens generated / wall time;
  understanding/evaluate  questions, recall, precision, tokens generated / wall time.

A resumed run (--resume) appends to the file of the first one: both jobs show the same
file, and the summary per model counts it once.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics as st
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
from benchlib.i18n import _  # noqa: E402
DASHBOARD = ROOT_DIR / ".dashboard"
END = re.compile(r"^# exit code (-?\d+), (\w+)(?:, duration ([\d.]+) s)?$")
RESULTS = re.compile(r"^(?:results in|resuming|results:|results \(partial\):) "
                       r"(\S+\.jsonl)")


def json_lines(p: Path) -> list[dict]:
    out = []
    try:
        text = p.read_text(errors="replace")
    except OSError:
        return out
    for l in text.splitlines():
        try:
            d = json.loads(l)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def flat(v) -> list:
    return v if isinstance(v, list) else [v]


def median(values: list) -> float | None:
    v = [x for x in values if isinstance(x, (int, float)) and x > 0]
    return round(st.median(v), 1) if v else None


def measure(file: Path) -> dict:
    """What a results file measured (see the module's text)."""
    L = json_lines(file)
    if not L:
        return {"file": str(file), "kind": None, "n": 0}
    wall = sum(x.get("wall_s") or 0 for x in L)
    generated = sum(v or 0 for x in L for v in flat(x.get("completion_tokens")))
    wall_rate = round(generated / wall, 1) if wall else None
    if "task" in L[0]:
        return {
            "file": str(file), "kind": "bench", "n": len(L),
            "passed": sum(1 for x in L if x.get("passed")),
            "first_try": sum(1 for x in L if x.get("first_pass")),
            "failures": dict(Counter(x.get("failure") for x in L
                                   if not x.get("passed") and x.get("failure"))),
            "gen_tps": median([v for x in L for v in flat(x.get("gen_tps"))]),
            "prompt_tps": median([v for x in L for v in flat(x.get("prefill_tps"))]),
            "generated_per_wall_s": wall_rate,
            "s_per_task": round(wall / len(L)),
        }
    return {
        "file": str(file), "kind": "questions", "n": len(L),
        "recall": round(st.mean(x.get("recall") or 0 for x in L), 3),
        "precision": round(st.mean(x.get("precision") or 0 for x in L), 3),
        "generated_per_wall_s": wall_rate,
        "s_per_question": round(wall / len(L)),
    }


def read_job(log: Path) -> dict:
    tid = log.name[:-4] if log.name.endswith(".log") else log.name
    d = {"id": tid, "log": str(log), "command": None, "state": "waiting", "code": None,
         "duration_s": None, "model": None, "tool": None, "results": None}
    try:
        lines = log.read_text(errors="replace").splitlines()
    except OSError:
        return d   # not started (or cancelled while waiting)
    if lines and lines[0].startswith("$ "):
        d["command"] = lines[0][2:]
    m = END.match(lines[-1]) if lines else None
    if m:
        d["code"], d["state"] = int(m.group(1)), m.group(2)
        d["duration_s"] = float(m.group(3)) if m.group(3) else None
    else:
        d["state"] = "running or interrupted"
    c = re.sub(r"\s+#.*$", "", d["command"] or "")   # a trailing comment is not an option
    mm = re.search(r"--model[ =](\S+)", c)
    try:
        info = json.loads(log.with_suffix(".infos.json").read_text())
    except (OSError, ValueError):
        info = {}
    d["model"] = mm.group(1) if mm else info.get("model")
    words = [m for m in c.split() if m not in ("python3", "python", "bash", "sh")]
    d["tool"] = ("bench" if "bench.py" in c else "evaluate" if "evaluate.py" in c
                  else Path(words[0]).name if words else "?")
    if info.get("resume") and d["state"] == "done":
        d["state"] = "paused"
    sampling_part = re.search(r"--sampling[ =](\S+)", c)
    d["sampling"] = sampling_part.group(1) if sampling_part else None
    depth = re.search(r"--profiles?[ =](\S+)", c)
    d["profile"] = depth.group(1) if depth else None
    for l in lines:
        r = RESULTS.match(l)
        if r:
            p = Path(r.group(1)).expanduser()
            d["results"] = str(p if p.is_absolute() else ROOT_DIR / p)
    if d["results"]:
        d["measure"] = measure(Path(d["results"]))
    return d


def logs(a) -> list[Path]:
    folder = DASHBOARD / "jobs"
    if a.items:
        return [Path(n) for n in re.findall(r"\S+\.log", a.items.read_text())]
    if a.ids:
        return [folder / f"{i}.log" for i in a.ids]
    if a.batch:
        batches = {}
        for d in json_lines(DASHBOARD / "batches.jsonl"):
            batches[d.get("job")] = d.get("batch")
        batch = batches.get(a.batch, a.batch)
        ids = [t for t, b in batches.items() if b == batch] or [a.batch]
        return sorted(folder / f"{i}.log" for i in ids)
    start = datetime.fromisoformat(a.since).timestamp()
    return sorted(f for f in folder.glob("*.log") if f.stat().st_mtime >= start)


def measure_text(m: dict | None) -> str:
    if not m or not m.get("kind"):
        return _("no results yet") if m else ""
    if m["kind"] == "bench":
        speed = (_("gen {gen} t/s, prompt {prompt:.0f} t/s").format(
                     gen=m["gen_tps"], prompt=m["prompt_tps"])
                 if m["gen_tps"] and m["prompt_tps"] else
                 _("{rate} generated t/s (wall, no server timings)").format(
                     rate=m["generated_per_wall_s"]))
        failures = ", ".join(f"{k} {v}" for k, v in sorted(m["failures"].items(), key=lambda x: -x[1]))
        return (_("{passed}/{n} passed ({first} first try)").format(
                    passed=m["passed"], n=m["n"], first=m["first_try"])
                + f" · {speed} · " + _("{s} s/task").format(s=m["s_per_task"])
                + (" · " + _("failures: {failures}").format(failures=failures) if failures else ""))
    return (_("{n} questions").format(n=m["n"])
            + " · " + _("recall {recall:.0%}, precision {precision:.0%}").format(
                recall=m["recall"], precision=m["precision"])
            + " · " + _("{rate} generated t/s (wall)").format(rate=m["generated_per_wall_s"])
            + " · " + _("{s} s/question").format(s=m["s_per_question"]))


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog=__doc__.split("\n\n", 1)[1])
    choice = p.add_mutually_exclusive_group(required=True)
    choice.add_argument("items", metavar="LIST", nargs="?", type=Path, help=_("file listing job logs"))
    choice.add_argument("--ids", nargs="+")
    choice.add_argument("--batch")
    choice.add_argument("--since")
    p.add_argument("--json", action="store_true")
    a = p.parse_args()
    jobs = [read_job(j) for j in logs(a)]
    # One results file per model: the last job that wrote it has the most results.
    by_file = {t["results"]: t for t in jobs if t.get("results")}
    if a.json:
        print(json.dumps({"jobs": jobs, "files": [t["measure"] for t in
                                                         by_file.values()]},
                         ensure_ascii=False, indent=1))
        return 0
    if not jobs:
        print(_("no job"))
        return 0
    for i, t in enumerate(jobs, 1):
        duration = f"{t['duration_s'] / 60:.0f} min" if t["duration_s"] is not None else ""
        state = t["state"] + (" " + _("(code {code})").format(code=t["code"]) if t["code"] not in (None, 0) else "")
        print(f"{i:2}. {t['id']:22} {t['tool'] or '?':8} {t['model'] or '':36} "
              f"{state:20} {duration}")
        if t.get("measure"):
            print(f"      {measure_text(t['measure'])}")
    if len(by_file) > 1:
        print("\n" + _("by results file:"))
        for f, t in by_file.items():
            print(f"  {t['model'] or '?':36} {measure_text(t['measure'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
