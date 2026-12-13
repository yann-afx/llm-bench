#!/usr/bin/env python3
"""Dashboard screenshots for the README, taken during a real run.

A second dashboard, read-only and off screen, follows a mirror of .dashboard rebuilt every
second. The mirror drops private jobs (commented commands, paths to terrains/, and the
pattern of the BENCH_CAPTURES_PRIVATE variable, a regular expression: the tasks of your
terrains, for example) and replaces personal paths. The charts show the real machine: run
the tool during a run, after at least one minute of run.

    tools/readme-captures.py captures/readme/output.svg --tab model --duration 45
    options: --layout columns|table, --tab description|model|log|llama,
             --size 200x56, --png (also converts to PNG with headless Firefox)

Nothing is started or stopped: the main dashboard alone drives the queue.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / ".dashboard"
sys.path.insert(0, str(ROOT))
from benchlib.i18n import _  # noqa: E402

PRIVATE = re.compile(r"#" + (f"|{os.environ['BENCH_CAPTURES_PRIVATE']}"
                           if os.environ.get("BENCH_CAPTURES_PRIVATE") else "") + r"|terrains/")
SUFFIXES = (".log", ".steps.jsonl", ".infos.json", ".times", ".stream.jsonl", ".calls.jsonl")
HISTORY = 6          # finished jobs kept in the list, the most recent


def anonymize(text: str) -> str:
    return text.replace(str(ROOT), "~/llm-bench").replace(str(Path.home()), "~")


def log_command(f: Path) -> str:
    try:
        with f.open(encoding="utf-8", errors="replace") as fh:
            return fh.readline()[2:].strip()
    except OSError:
        return ""


def mirror(dest: Path) -> None:
    """Rebuild the mirror: filtered queue, recent public logs, anonymous paths."""
    (dest / "jobs").mkdir(parents=True, exist_ok=True)
    try:
        queue = json.loads((SOURCE / "queue.json").read_text())
    except (OSError, ValueError):
        queue = None
    if queue is not None:
        queue = [e for e in queue if not PRIVATE.search(e["command"])]
        tmp = dest / "queue.json.tmp"
        tmp.write_text(anonymize(json.dumps(queue, ensure_ascii=False)))
        tmp.replace(dest / "queue.json")
    logs = sorted((SOURCE / "jobs").glob("*.log"), key=lambda f: f.stem)
    public = [f for f in logs[-200:] if not PRIVATE.search(log_command(f))]
    retained = {f.stem for f in public[-HISTORY:]}
    for f in (dest / "jobs").iterdir():
        if f.name.split(".")[0] not in retained:
            f.unlink()
    for identifier in retained:
        for suffix in SUFFIXES:
            src = SOURCE / "jobs" / f"{identifier}{suffix}"
            if not src.exists():
                continue
            target = dest / "jobs" / f"{identifier}{suffix}"
            st = src.stat()
            try:
                if target.exists() and target.stat().st_mtime == st.st_mtime:
                    continue
            except OSError:
                pass
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text(anonymize(src.read_text(encoding="utf-8", errors="replace")))
            os.utime(tmp, (st.st_atime, st.st_mtime))
            tmp.replace(target)


def progress(t, dest: Path) -> None:
    """Progress reaches the main dashboard through a pipe, not through the disk: the
    read-only one does not have it. It is rebuilt from infos.json (total) and the finished steps."""
    from benchlib.console import ProgressState
    if t.tracking is None and t.info.get("total"):
        t.tracking = ProgressState(int(t.info["total"]), t.info.get("unit") or "steps",
                             t.info.get("model") or "")
        t.tracking.start_measure()
    if t.tracking is None:
        return
    try:
        lines = (dest / "jobs" / f"{t.id}.steps.jsonl").read_text().splitlines()
    except OSError:
        return
    finished = sum(1 for l in map(json.loads, lines)
               if l.get("level") == 0 and l.get("state") in ("done", "failed")
               and str(l.get("label", "")).startswith("["))
    if finished != t.tracking.finished:
        t.tracking.mark_progress(finished)


def as_png(svg: Path) -> Path:
    """PNG through headless Firefox (the snap Firefox only reads the home folder)."""
    png = svg.with_suffix(".png")
    profile = Path(tempfile.mkdtemp(prefix="ff-captures-", dir=svg.parent))
    try:
        subprocess.run(["firefox", "--headless", "--no-remote", "--profile", str(profile),
                        "--window-size", "2460,1420", "--screenshot", str(png.resolve()),
                        svg.resolve().as_uri()], capture_output=True, timeout=120)
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    return png


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("output", type=Path)
    p.add_argument("--layout", choices=("columns", "table"), default="columns", dest="layout_name")
    p.add_argument("--tab", choices=("description", "model", "log", "llama"),
                   default="model")
    p.add_argument("--duration", type=float, default=45,
                   help=_("seconds of following before the capture"))
    p.add_argument("--size", default="200x56")
    p.add_argument("--png", action="store_true")
    a = p.parse_args()
    widths, top = map(int, a.size.split("x"))

    dest = Path(tempfile.mkdtemp(prefix="dashboard-captures-"))
    mirror(dest)
    (dest / "layout.txt").write_text(a.layout_name)
    for name in ("theme.txt", "sort.txt"):
        if (SOURCE / name).exists():
            shutil.copy(SOURCE / name, dest / name)
    done = threading.Event()

    def follow():
        while not done.wait(1.0):
            try:
                mirror(dest)
            except OSError:
                pass
    threading.Thread(target=follow, daemon=True).start()

    import dashboard
    from benchlib import jobs as tv
    app = dashboard.Dashboard(folder=dest, start_llamaswap=False, reading=1,
                          terminal=False)   # never the real session in a capture

    async def run():
        async with app.run_test(size=(widths, top)) as pilot:
            await pilot.pause(1.0)
            for input_text in app.query("#input"):   # absent when the dashboard has no input box
                input_text.placeholder = ("command, e.g. ./bench.py run --profile full "
                                          "--model qwen35-9b")
                input_text.disabled = False
            app.clear_notifications()
            deadline = time.time() + a.duration
            while time.time() < deadline:
                await pilot.pause(1.0)
                running = [t for t in app.jobs.items if t.state == tv.RUNNING]
                if running:
                    progress(running[-1], dest)
                    if app.selection is not running[-1]:
                        app._select(running[-1])
            app.action_tab("job-log" if a.tab == "log" else a.tab)
            app.clear_notifications()
            await pilot.pause(1.5)
            a.output.parent.mkdir(parents=True, exist_ok=True)
            # The list title says "READ-ONLY": meaningless on a screenshot.
            left = app.query_one("#left")
            left.border_title = re.sub(r"(READ-ONLY|LECTURE SEULE) · ", "",
                                       str(left.border_title))
            a.output.write_text(anonymize(app.export_screenshot().replace(
                str(dest), "~/llm-bench/.dashboard")))
    try:
        asyncio.run(run())
    finally:
        done.set()
        shutil.rmtree(dest, ignore_errors=True)
    print(_("written"), a.output)
    if a.png:
        print(_("written"), as_png(a.output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
