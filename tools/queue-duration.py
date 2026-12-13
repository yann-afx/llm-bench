#!/usr/bin/env python3
"""Estimated duration of the dashboard's waiting queue, from past runs.

    tools/queue-duration.py            remaining time and end time
    tools/queue-duration.py --detail   one line per job

Reads .dashboard/queue.json (waiting jobs) and the running logs in
.dashboard/jobs/. Method: benchlib/estimation.py (median of the latest comparable runs).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
from benchlib import estimation  # noqa: E402
from benchlib.i18n import _  # noqa: E402

END = re.compile(r"^# exit code (-?\d+), (\w+)(?:, duration ([\d.]+) s)?")


def running(folder: Path) -> list[tuple[str, float]]:
    """Logs without an end line, written less than an hour ago: (command, start)."""
    found = []
    for log in sorted((folder / "jobs").glob("*.log")):
        try:
            if time.time() - log.stat().st_mtime > 3600:
                continue
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
            if not lines or not lines[0].startswith("$ ") or END.match(lines[-1]):
                continue
            timestamps = log.with_suffix(".times").read_text().split()
            found.append((lines[0][2:], float(timestamps[0]) if timestamps else log.stat().st_ctime))
        except (OSError, ValueError):
            continue
    return found


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--detail", action="store_true")
    args = p.parse_args()
    folder = estimation.FOLDER
    try:
        waiting = [(e["command"], None) for e in json.loads((folder / "queue.json").read_text())]
    except (OSError, ValueError):
        waiting = []
    jobs = running(folder) + waiting
    if not jobs:
        print(_("queue empty"))
        return 0
    h = estimation.History(folder)
    if args.detail:
        for command, start in jobs:
            duration, exact = h.estimate(command)
            d = "    ?" if duration is None else f"{duration / 60:5.1f}"
            print(f"{d} min {_('running') if start else '        '} {'' if exact or duration is None else _('(approximate)') + ' '}"
                  f"{command[:110]}")
    r = estimation.rest(jobs, h)
    print(_("{n} job(s): {estimate}").format(n=r["jobs"], estimate=estimation.text(r))
          + (" " + _("; {n} estimated by approximation").format(n=r["approached"])
             if r["approached"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
