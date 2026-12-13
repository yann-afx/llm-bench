#!/usr/bin/env python3
"""Announce a step to the dashboard from a shell script (substeps).
Without a dashboard (BENCH_EVENTS unset), does nothing.

    tools/step.py "qwen35-9b, 6 tasks"             opens a step (level 0)
    tools/step.py --level 1 "run 2"                nested step
    tools/step.py --end "9/16"                     closes the level-0 step, successful
    tools/step.py --end --failed "code 1"          ... failed
    tools/step.py --end --level 1 "ok"             closes the level-1 step

--end targets a level (0 by default), not the most nested step: those that a tool
(bench.py...) opened below it are closed with it.

So that a tool launched afterwards (bench.py, evaluate.py) puts its own steps under the
script's: BENCH_LEVEL=1 ./bench.py run ...
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from benchlib.console import Events  # noqa: E402
from benchlib.i18n import _  # noqa: E402

p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
p.add_argument("text", nargs="?", default="", help=_("label of the step, or detail with --end"))
p.add_argument("--level", type=int, default=None)
p.add_argument("--end", action="store_true", help=_("close the open step"))
p.add_argument("--failed", action="store_true", help=_("with --end: failed step"))
a = p.parse_args()
ev = Events()
if a.end:
    ev.send("step_end", state="failed" if a.failed else "done", detail=a.text,
            level=a.level or 0)
else:
    if not a.text:
        p.error(_("step label missing"))
    ev.send("step", label=a.text, level=a.level or 0)
