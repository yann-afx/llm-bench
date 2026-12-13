"""Translation of the messages shown to the user.

The bench speaks English; `_(text)` returns the translation of `text` in the user's
language when `locales/<lang>.json` has it (a JSON object, English text → translation),
otherwise `text` itself. The language comes from BENCH_LANG, else from LC_ALL,
LC_MESSAGES or LANG (`fr_FR.UTF-8` → `fr`). BENCH_LANG=en forces English.

Messages with values use named placeholders, filled after translation:
`_("{model} loaded in {seconds} s").format(model=m, seconds=s)`.

Only what a person reads is translated: prompts sent to models, log lines that tools
parse, file formats and command names stay English.
"""
from __future__ import annotations

import functools
import json
import os
from pathlib import Path

LOCALES = Path(__file__).resolve().parent.parent / "locales"


def language() -> str:
    for var in ("BENCH_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var)
        if value:
            return value.split("_")[0].split(".")[0].lower() or "en"
    return "en"


@functools.lru_cache(maxsize=None)
def _table(lang: str) -> dict[str, str]:
    if lang in ("en", "c", "posix"):
        return {}
    try:
        return json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _(text: str) -> str:
    return _table(language()).get(text, text)
