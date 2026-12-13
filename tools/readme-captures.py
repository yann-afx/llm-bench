#!/usr/bin/env python3
"""Dashboard screenshots for the README, taken during a real run.

A second dashboard, read-only and off screen, follows a mirror of .dashboard rebuilt every
second. The mirror drops private jobs (commented commands, paths to terrains/, and the
pattern of the BENCH_CAPTURES_PRIVATE variable, a regular expression: the tasks of your
terrains, for example) and replaces personal paths. The charts show the real machine: run
the tool during a run, after at least one minute of run.

    tools/readme-captures.py captures/readme/output.svg --tab model --duration 45
    options: --layout columns|table, --tab description|model|log|llama,
             --size 200x56, --png (also converts to PNG with headless Firefox),
             --type "tools/status.py" (commands typed in the terminal), --no-terminal,
             --demo-queue FILE (commands shown waiting instead of the real queue)

The terminal shows a demo session, never yours: a bare shell (empty home, neutral prompt,
no history) whose tools read the mirror (BENCH_DASHBOARD), in which the --type commands
are typed one after the other.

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

DEMO_QUEUE: list[str] | None = None   # --demo-queue: commands shown waiting, instead of the queue
PRIVATE = re.compile(r"#" + (f"|{os.environ['BENCH_CAPTURES_PRIVATE']}"
                           if os.environ.get("BENCH_CAPTURES_PRIVATE") else "") + r"|terrains/")
SUFFIXES = (".log", ".steps.jsonl", ".infos.json", ".times", ".stream.jsonl", ".calls.jsonl")
HISTORY = 6          # finished jobs kept in the list, the most recent


def _reverse_table() -> list[tuple[re.Pattern, str]]:
    """French messages of locales/fr.json as patterns, with their English text: a job run
    by a French-speaking dashboard writes its log in French."""
    try:
        table = json.loads((ROOT / "locales" / "fr.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for en, fr in sorted(table.items(), key=lambda kv: -len(kv[1])):
        if len(fr) < 4 or en == fr:
            continue
        names = re.findall(r"\{(\w+)[^}]*\}", fr)
        pattern = re.escape(fr)
        for n in names:
            pattern = pattern.replace(re.escape("{" + n + "}"), f"(?P<{n}>.+?)", 1)
        if len(set(names)) != len(names):
            continue
        if set(names) != set(re.findall(r"\{(\w+)[^}]*\}", en)):
            continue

        def english(m: re.Match, en: str = en) -> str:
            try:
                return en.format(**m.groupdict())
            except (KeyError, ValueError, IndexError):
                return m.group(0)
        out.append((re.compile(r"(?<![\w])" + pattern + (r"(?![\w])" if not names else "")), english))
    return out


REVERSE: list | None = None


def anonymize(text: str, translate: bool = False) -> str:
    text = text.replace(str(ROOT), "~/llm-bench").replace(str(Path.home()), "~")
    from benchlib.i18n import language
    if translate and language() == "en":
        global REVERSE
        if REVERSE is None:
            REVERSE = _reverse_table()
        lines = text.split("\n")
        for i, line in enumerate(lines):
            if not re.search(r"[éèàù]|tentative", line):
                continue
            for rx, en in REVERSE:
                line = rx.sub(en, line)
            lines[i] = line
        text = "\n".join(lines)
    return text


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
    if DEMO_QUEUE is not None:
        queue = [{"id": f"20000101-000000-c{i + 1}", "command": c, "origin": "claude", "after": None,
                  "created": 0, "batch": None, "gpu": True} for i, c in enumerate(DEMO_QUEUE)]
    if queue is not None:
        queue = [e for e in queue if not PRIVATE.search(e["command"])]
        tmp = dest / "queue.json.tmp"
        tmp.write_text(anonymize(json.dumps(queue, ensure_ascii=False)))
        tmp.replace(dest / "queue.json")
    if (SOURCE / "dashboard.pid").exists():   # so that tools in the demo terminal see it open
        shutil.copy(SOURCE / "dashboard.pid", dest / "dashboard.pid")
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
            tmp.write_text(anonymize(src.read_text(encoding="utf-8", errors="replace"),
                                     translate=suffix in (".log", ".steps.jsonl")))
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
        if t.start:   # measured from the job's real start, not from the capture's
            t.tracking.start = t.tracking.measure_start = \
                time.monotonic() - (time.time() - t.start)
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
    p.add_argument("--type", action="append", default=None, metavar="COMMAND",
                   help=_("command typed in the demo terminal (repeatable)"))
    p.add_argument("--no-terminal", action="store_true")
    p.add_argument("--demo-queue", type=Path, metavar="FILE",
                   help=_("text file, one command per line: shown as the waiting jobs instead "
                          "of the real queue (which is left untouched)"))
    a = p.parse_args()
    global DEMO_QUEUE
    if a.demo_queue:
        DEMO_QUEUE = [l.strip() for l in a.demo_queue.read_text().splitlines()
                      if l.strip() and not l.startswith("#")]
    typed = a.type if a.type is not None else ["tools/status.py"]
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
    home = Path(tempfile.mkdtemp(prefix="dashboard-captures-home-"))
    demo = ["env", "-i", f"HOME={home}", "PATH=/usr/local/bin:/usr/bin:/bin",
            "TERM=xterm-256color", "COLORTERM=truecolor", "BENCH_TERMINAL=1",
            f"BENCH_DASHBOARD={dest}", f"LANG={os.environ.get('LANG', 'C.UTF-8')}",
            *([f"BENCH_LANG={os.environ['BENCH_LANG']}"] if os.environ.get("BENCH_LANG") else []),
            r"PS1=\[\e[1;32m\]user@bench\[\e[0m\]:\[\e[1;34m\]~/llm-bench\[\e[0m\]$ ",
            "bash", "--norc", "--noprofile"]
    # Never the real session in a capture: a demo shell in the mirror's folder.
    app = dashboard.Dashboard(folder=dest, start_llamaswap=False, reading=1,
                              terminal=not a.no_terminal, terminal_command=demo)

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
            if not a.no_terminal:   # typed at the end, so that they show the run's progress
                terminal = app.query_one("#terminal")
                for c in typed:
                    terminal.type_text(c + "\r")
                    await pilot.pause(2.0)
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
        try:   # the demo shell's daemon lives in the mirror: stop it
            os.kill(int((dest / "terminal.pid").read_text().split()[0]), 15)
        except (OSError, ValueError):
            pass
        shutil.rmtree(dest, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)
    print(_("written"), a.output)
    if a.png:
        print(_("written"), as_png(a.output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
