"""Local extensions of the dashboard and the bench, for your own tools (never published with the bench).

If a file `local_extensions.py` exists at the root of the bench, the dashboard imports it
once and calls its `register(ext)` with this module, so that it can add to:

- `GPU`: regular expressions; a command that matches one is a GPU job (one at a time);
- `RESUMES`: functions `f(job) -> str | None`, tried in order before the bench's own
  rule, giving the command that resumes a stopped job;
- `CALLS`: functions `f(job) -> list[Stream]`, the model calls of a job of an earlier
  session that has no `calls.jsonl`;
- `DESCRIPTIONS`: functions `f(words, opt) -> list[Section] | None`, the "Description" tab of
  a command (`words`: its words; `opt(name, default)`: an option's value);
- `RUN_DONE`: functions `f(args, summary, results_path)` called at the end of a
  `bench.py run` (`summary`: task id -> list of passed/failed per pass), e.g. to attach
  the result to your own ticket tool (`--ticket ID` is passed along in `args.ticket`).

Put `local_extensions.py` in your git ignore list. A failing extension is reported on
standard error and ignored.
"""
from __future__ import annotations

import importlib
import sys
import traceback

GPU: list[str] = []
RESUMES: list = []
CALLS: list = []
DESCRIPTIONS: list = []
RUN_DONE: list = []
_loaded = False


def load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        module = importlib.import_module("local_extensions")
    except ModuleNotFoundError as e:
        if e.name != "local_extensions":
            traceback.print_exc()
        return
    except Exception:
        traceback.print_exc()
        return
    try:
        module.register(sys.modules[__name__])
    except Exception:
        traceback.print_exc()


def attempt(functions: list, *args):
    """First non-None answer of the registered functions."""
    for f in functions:
        try:
            r = f(*args)
        except Exception:
            traceback.print_exc()
            continue
        if r is not None:
            return r
    return None
