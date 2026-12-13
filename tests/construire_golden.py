#!/usr/bin/env python3
"""Build tests/golden/answers.jsonl: real model answers from results/, with the verdict
the bench gave them, for test_golden.py to replay.

Only the bench's own tasks (not those of private terrains), and only answers recorded after
the task's last change (its .toml, its check, its fixture config): an older verdict may come
from an older check.
For each task: up to PER_OUTCOME answers per outcome (passed, each failing gate, format
error), newest first, so the corpus covers both directions of each check.

    python3 tests/build_golden.py
"""
import json
import tomllib
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from benchlib import runner  # noqa: E402

PER_OUTCOME = 2
OUT = ROOT / "tests" / "golden" / "answers.jsonl"


def changed(task: runner.Task) -> float:
    files = [ROOT / "tasks" / task.family / f"{task.id}.toml",
             task.fixture.path / "fixture.toml" if (task.fixture.path / "fixture.toml").exists()
             else ROOT / "fixtures" / task.fixture.name / "fixture.toml"]
    if task.check:
        files.append(task.check)
    files += [ROOT / "solutions" / f"{p}.txt" for p in task.prerequisites]
    return max(f.stat().st_mtime for f in files if f.exists())


def run_time(path: Path) -> float | None:
    try:
        return datetime.strptime(path.stem[:15], "%Y%m%d-%H%M%S").timestamp()
    except ValueError:
        return None


def main() -> int:
    clean = {tomllib.loads(p.read_text())["id"] for p in (ROOT / "tasks").glob("*/*.toml")}
    tasks = {t.id: t for t in runner.load_tasks() if t.id in clean}
    since = {tid: changed(t) for tid, t in tasks.items()}
    picked: dict[tuple, list] = defaultdict(list)
    files = sorted(ROOT.glob("results/*/*.jsonl"), key=lambda p: p.stem, reverse=True)
    for path in files:
        when = run_time(path)
        if when is None:
            continue
        for line in path.read_text().splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            tid = rec.get("task")
            if tid not in tasks or when < since[tid]:
                continue
            for log in rec.get("attempt_log", []):
                if "answer" not in log or log.get("finish_reason") == "length" or "error" in log:
                    continue
                if log.get("pattern") == "handoff":
                    continue
                outcome = ("format" if log.get("edit_error") else
                           next((g for g, s in log["gates"].items() if s == "fail"), "passed"))
                key = (tid, outcome)
                if len(picked[key]) < PER_OUTCOME and all(a["answer"] != log["answer"] for a in picked[key]):
                    picked[key].append({
                        "task": tid, "outcome": outcome, "answer": log["answer"],
                        "edit_error": log.get("edit_error"),
                        "blocks": log.get("blocks"), "exact": log.get("exact"), "fuzzy": log.get("fuzzy"),
                        "gates": log.get("gates", {}), "source": f"{path.parent.name}/{path.name}",
                    })
    OUT.parent.mkdir(exist_ok=True)
    rows = [a for key in sorted(picked) for a in picked[key]]
    OUT.write_text("".join(json.dumps(a, ensure_ascii=False) + "\n" for a in rows))
    by_task = defaultdict(list)
    for a in rows:
        by_task[a["task"]].append(a["outcome"])
    for tid in sorted(tasks):
        print(f"{tid:28} {', '.join(by_task.get(tid, [])) or '(none)'}")
    print(f"{len(rows)} answers -> {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
