#!/usr/bin/env python3
"""Dashboard state in one command, for a human or an agent: running jobs (progress, last
line), the waiting queue in order, the last finished jobs. Read-only: it starts, stops and
writes nothing.

    tools/status.py                  readable summary
    tools/status.py --json           the same state as JSON (stable fields, see docs/dashboard-api.md)
    tools/status.py --done 10        number of finished jobs shown (5 by default)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from benchlib import jobs as tv  # noqa: E402
from benchlib.i18n import _  # noqa: E402

FOLDER = Path(os.environ["BENCH_DASHBOARD"]) if os.environ.get("BENCH_DASHBOARD") \
    else ROOT / ".dashboard"



def _shown(f: Path) -> str:
    """A log's path, relative to the bench when it is inside it."""
    return str(f.relative_to(ROOT)) if f.is_relative_to(ROOT) else str(f)

def _json(f: Path, default=None):
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _steps(f: Path) -> list[dict]:
    try:
        return [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    except (OSError, ValueError):
        return []


def _log(f: Path) -> tuple[str, list[str]]:
    lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
    return (lines[0][2:] if lines and lines[0].startswith("$ ") else ""), lines


def state(n_done: int = 5) -> dict:
    opened = False
    try:
        pid = int((FOLDER / "dashboard.pid").read_text().strip())
        opened = Path(f"/proc/{pid}").exists()
    except (OSError, ValueError):
        pass
    waiting = _json(FOLDER / "queue.json", []) or []
    alive = tv._live_commands()
    running, done_jobs = [], []
    logs = sorted((FOLDER / "jobs").glob("*.log"), key=tv._log_key)
    for f in reversed(logs[-200:]):
        command, lines = _log(f)
        end = tv.LOG_END.match(lines[-1]) if lines else None
        start = tv._real_start(f, f.stat().st_mtime)
        if end is None:
            if not tv.still_running(command, alive):
                continue                       # interrupted with a previous session
            info = _json(f.with_suffix(".infos.json"), {}) or {}
            steps = [e for e in _steps(tv.steps_of(f)) if e.get("level") == 0]
            done_items = [e for e in steps if e.get("state") in ("done", "failed")
                          and str(e.get("label", "")).startswith("[")]
            running.append({
                "id": f.stem, "command": command, "start": round(start),
                "duration_s": round(time.time() - start),
                "total": info.get("total"),
                "done": info.get("done") if info.get("done") is not None else len(done_items),
                "unit": info.get("unit"),
                "model": info.get("model"),
                "failures": sum(1 for e in done_items if e.get("state") == "failed"),
                "step": next((e["label"] for e in reversed(steps) if e.get("state") == "running"),
                             next((e["label"] for e in reversed(steps) if e.get("end") is None), None)),
                "last_line": next((l for l in reversed(lines) if l.strip()), ""),
                "pause_requested": f.with_suffix(".stop").exists(),
                "log": _shown(f),
            })
        elif len(done_jobs) < n_done:
            info = _json(f.with_suffix(".infos.json"), {}) or {}
            done_jobs.append({
                "id": f.stem, "command": command, "state": end.group(2),
                "code": int(end.group(1)),
                "duration_s": round(float(end.group(3))) if end.group(3) else None,
                "end": round(start + float(end.group(3))) if end.group(3) else None,
                "resume": info.get("resume") if end.group(2) == tv.PAUSED else None,
                "log": _shown(f),
            })
    return {
        "dashboard_open": opened,
        "running": running,
        "waiting": [{"rank": k + 1, "id": e["id"], "command": e["command"],
                     "gpu": tv._is_gpu(e), "after": e.get("after"), "batch": e.get("batch")}
                    for k, e in enumerate(waiting)],
        "done": done_jobs,
    }


def duration(s: float | None) -> str:
    if s is None:
        return "?"
    s = int(s)
    return f"{s // 3600} h {s % 3600 // 60:02d}" if s >= 3600 else f"{s // 60} min {s % 60:02d} s"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--json", action="store_true")
    p.add_argument("--done", type=int, default=5)
    a = p.parse_args()
    e = state(a.done)
    if a.json:
        print(json.dumps(e, ensure_ascii=False, indent=1))
        return 0
    print(_("dashboard: {state}").format(
        state=_("open") if e["dashboard_open"] else _("closed")))
    print("\n" + _("running ({n})").format(n=len(e["running"])))
    for t in e["running"]:
        ahead = f"{t['done']}/{t['total']} {t['unit'] or ''}" if t["total"] else _("no progress")
        print(f"  {t['id']}  {duration(t['duration_s'])}  {ahead}"
              + (", " + _("{n} failure(s)").format(n=t["failures"]) if t["failures"] else "")
              + ("  " + _("[pause requested]") if t["pause_requested"] else ""))
        print(f"    $ {t['command']}")
        print(f"    {t['last_line'][:150]}")
    print("\n" + _("waiting ({n})").format(n=len(e["waiting"])))
    for t in e["waiting"]:
        print(f"  {t['rank']:>2}. {t['id']}  {'GPU ' if t['gpu'] else '    '}{t['command'][:110]}")
    print("\n" + _("last finished"))
    for t in e["done"]:
        print(f"  {t['id']}  {t['state']:<9} code {t['code']:<3} {duration(t['duration_s']):>12}  "
              f"{t['command'][:90]}")
        if t["resume"]:
            print("    " + _("resume: {command}").format(command=t["resume"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
