"""Estimated duration of dashboard jobs, from the logs of past runs.

Each log .dashboard/jobs/<id>.log gives a command (first line "$ ...") and a duration
(last line "# exit code N, <state>, duration S s"). A waiting command is estimated by the
median of the latest comparable runs:

    bench.py run  same model and same target (family or tasks), scaled by --runs;
                  failing that, same target, any model
    other         same command, word for word

Runs stopped by hand do not count, nor do failures shorter than a minute (a model that
does not load). Long failures count: a run that fails takes its time.
The estimate updates itself: each finished run adds a log.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import statistics
import time
from pathlib import Path

from benchlib.i18n import _

FOLDER = Path(os.environ["BENCH_DASHBOARD"]) if os.environ.get("BENCH_DASHBOARD") \
    else Path(__file__).resolve().parent.parent / ".dashboard"
FIN = re.compile(r"^# exit code (-?\d+), (\w+)(?:, duration ([\d.]+) s)?")
LATEST = 6          # comparable runs taken into account, the most recent ones


def _option(words: list[str], name: str, default: str | None = None) -> str | None:
    for i, m in enumerate(words):
        if m == name and i + 1 < len(words):
            return words[i + 1]
        if m.startswith(name + "="):
            return m.split("=", 1)[1]
    return default


def keys(command: str, model: str | None = None) -> tuple[list[tuple], float]:
    """Comparison keys, from the most precise to the widest, and the scale factor
    (number of passes for bench.py). `model`: the one announced by the run (infos.json),
    safer than the defaults when the command does not say."""
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    if any(m.endswith("bench.py") for m in words) and "run" in words:
        target = _option(words, "--task") or _option(words, "--family") or "all"
        try:
            passes = float(_option(words, "--runs", "3"))
        except ValueError:
            passes = 3.0
        return [("bench", target, _option(words, "--model", "?")), ("bench", target)], max(passes, 1.0)
    return [("other", command.strip())], 1.0


class History:
    """Past durations, grouped by key (values scaled to one pass), in chronological order."""

    def __init__(self, folder: Path = FOLDER) -> None:
        self.by_key: dict[tuple, list[float]] = {}
        for log in sorted((folder / "jobs").glob("*.log")):
            try:
                # First line, then only the end of the file: some logs weigh several MB
                # and the dashboard rereads the history regularly.
                with log.open("rb") as f:
                    first_line = f.readline().decode("utf-8", errors="replace").rstrip("\n")
                    f.seek(0, 2)
                    f.seek(max(f.tell() - 400, 0))
                    tail = f.read().decode("utf-8", errors="replace").splitlines()
                    latest = tail[-1] if tail else first_line
            except OSError:
                continue
            end = FIN.match(latest)
            if not first_line.startswith("$ ") or not end or not end.group(3):
                continue
            state, duration = end.group(2), float(end.group(3))
            if state not in ("done", "failed") or (state == "failed" and duration < 60):
                continue
            model = None
            try:
                model = json.loads(log.with_suffix(".infos.json").read_text()).get("model")
            except (OSError, ValueError):
                pass
            items, scale = keys(first_line[2:], model)
            for key in items:
                self.by_key.setdefault(key, []).append(duration / scale)

    def estimate(self, command: str) -> tuple[float | None, bool]:
        """(seconds, exact?); (None, False) if nothing comparable."""
        items, scale = keys(command)
        for rank, key in enumerate(items):
            durations = self.by_key.get(key)
            if durations:
                return statistics.median(durations[-LATEST:]) * scale, rank == 0
        return None, False


def rest(jobs: list[tuple[str, float | None]], history: History | None = None,
          now: float | None = None) -> dict:
    """`jobs`: (command, start time or None if waiting), in queue order.
    Returns the estimated remaining time and what is needed to judge its reliability."""
    h = history or History()
    now = now or time.time()
    total, approached, unknown = 0.0, 0, 0
    for command, start in jobs:
        duration, exact = h.estimate(command)
        if duration is None:
            unknown += 1
            continue
        if not exact:
            approached += 1
        # A running job past its estimate: give it another minute.
        total += duration if start is None else max(duration - (now - start), 60.0)
    return {"seconds": total, "end": now + total, "jobs": len(jobs),
            "approached": approached, "unknown": unknown}


def text(r: dict) -> str:
    """Text such as: ≈ 2 h 40, ends around 04:35 (2 without reference)."""
    if r["jobs"] == r["unknown"]:
        return _("unknown duration")
    m = round(r["seconds"] / 60)
    duration = f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d}"
    t = _("≈ {duration}, ends around {time}").format(
        duration=duration, time=time.strftime("%H:%M", time.localtime(r["end"])))
    if r["unknown"]:
        t += " " + _("({count} without reference)").format(count=r["unknown"])
    return t
