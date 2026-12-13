#!/usr/bin/env python3
"""Submit commands to the dashboard (dashboard.py), which runs them like its own: GPU queue,
live model output, log in .dashboard/jobs/.

    tools/submit.py "./bench.py run --profile smoke --model qwen35-9b"
    tools/submit.py "cmd 1" "cmd 2"                batch: cmd 2 after cmd 1 succeeds,
                                                     a failure cancels the rest
    tools/submit.py --separate "cmd 1" "cmd 2"     independent jobs (a failure stops nothing)
    --wait                                           returns when the last one has finished
    --position N                                     puts the commands at rank N of the
                                                     waiting queue (1 = the next to start), in
                                                     the order given; no effect on a dashboard
                                                     started before this option existed
                                                     (appended at the end of the queue)
    --gpu                                            GPU queue (one at a time, between two runs)
                                                     even without --model in the command
    tools/submit.py --cancel ID [ID...]            removes a waiting job (and the rest of its
                                                     batch), stops a running job
    tools/submit.py --pause ID                     clean pause after the current task

Prints the log path of each command. Exit code: 3 if the dashboard is not open (nothing is
submitted); with --wait, that of the last command.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from benchlib.i18n import _  # noqa: E402

FOLDER = Path(os.environ["BENCH_DASHBOARD"]) if os.environ.get("BENCH_DASHBOARD") \
    else Path(__file__).resolve().parent.parent / ".dashboard"
END = re.compile(r"^# exit code (-?\d+), (\w+)")


def dashboard_open() -> bool:
    try:
        os.kill(int((FOLDER / "dashboard.pid").read_text().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def capabilities() -> set[str]:
    """What the open dashboard can do (.dashboard/capabilities.json, written when it starts);
    empty for an older dashboard."""
    try:
        pid = int((FOLDER / "dashboard.pid").read_text().strip())
        c = json.loads((FOLDER / "capabilities.json").read_text())
        return set(c["capabilities"]) if c.get("pid") == pid else set()
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def last_line(f: Path) -> str:
    try:
        lines = f.read_text(errors="replace").splitlines()
    except OSError:
        return ""
    return lines[-1] if lines else ""


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("commands", nargs="*")
    p.add_argument("--wait", action="store_true")
    p.add_argument("--separate", action="store_true",
                   help=_("one submission per command: no batch, a failure does not cancel the rest"))
    p.add_argument("--position", type=int, metavar="N",
                   help=_("rank in the waiting queue (1 = the next to start)"))
    p.add_argument("--gpu", action="store_true",
                   help=_("GPU queue even without --model in the command"))
    p.add_argument("--cancel", nargs="+", metavar="ID", help=_("ids of jobs to cancel"))
    p.add_argument("--pause", nargs="+", metavar="ID", help=_("ids of jobs to pause"))
    args = p.parse_args()
    if args.cancel or args.pause:
        if args.commands:
            p.error(_("--cancel and --pause do not go with commands"))
        if not dashboard_open():
            print(_("dashboard closed: no order submitted"), file=sys.stderr)
            return 3
        if "orders" not in capabilities():
            print(_("the open dashboard is older and does not read orders: restart it, "
                    "or act in the dashboard (x, p)"), file=sys.stderr)
            return 4
        inbox = FOLDER / "requests"
        inbox.mkdir(parents=True, exist_ok=True)
        for suffix, ids in ((".cancel", args.cancel), (".pause", args.pause)):
            if ids:
                name = f"{time.strftime('%Y%m%d-%H%M%S')}-{random.randint(1, 999)}"
                tmp = inbox / f".{name}.tmp"
                tmp.write_text("\n".join(ids) + "\n")
                tmp.rename(inbox / f"{name}{suffix}")
                print(f"{suffix[1:]}: {', '.join(ids)}")
        return 0
    if not args.commands:
        p.error(_("at least one command, or --cancel / --pause"))
    if args.gpu and dashboard_open() and "gpu" not in capabilities():
        print(_("the open dashboard is older and does not know --gpu: restart it, or put "
                "--model in the command"), file=sys.stderr)
        return 4
    if args.position is not None and args.position < 1:
        p.error(_("--position starts at 1"))
    if args.separate and args.wait:
        p.error(_("--separate and --wait do not go together"))
    if not dashboard_open():
        print(_("dashboard closed: nothing submitted"), file=sys.stderr)
        return 3
    base = time.strftime("%Y%m%d-%H%M%S")
    n = random.randint(1, 999)
    ids = [f"{base}-c{n + i}" for i in range(len(args.commands))]
    inbox = FOLDER / "requests"
    inbox.mkdir(parents=True, exist_ok=True)
    packages = [[x] for x in zip(ids, args.commands)] if args.separate else [list(zip(ids, args.commands))]
    rank = args.position
    for package in packages:
        tmp = inbox / f".{package[0][0]}.tmp"
        option = "\tgpu" if args.gpu else ""
        tmp.write_text("".join(f"{i}\t{c}{option}\n" for i, c in package))
        suffix = f".pos{rank}.cmd" if rank is not None else ".cmd"
        tmp.rename(inbox / f"{package[0][0]}{suffix}")   # rename : the dashboard never reads a half-written submission
        if rank is not None:
            rank += len(package)
    logs = [FOLDER / "jobs" / f"{i}.log" for i in ids]
    for j in logs:
        print(j)
    if not args.wait:
        return 0
    # A batch stops at the first failure: the following jobs will never have a log.
    while True:
        for j in logs:
            m = END.match(last_line(j))
            if m is None:
                break
            if m.group(2) != "done":
                print(_("{name}: {state} (code {code})").format(name=j.name, state=m.group(2),
                                                         code=m.group(1)))
                return int(m.group(1)) or 1
        else:
            print(last_line(logs[-1]))
            return 0
        if not dashboard_open():
            print(_("dashboard closed while waiting"), file=sys.stderr)
            return 3
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
