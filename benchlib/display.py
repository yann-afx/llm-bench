"""Readable display of console output, without dependencies.

    duration(252)         -> "4 min 12 s"
    count(50312)          -> "50,312"
    count(90.94, 1)       -> "90.9"
    pct(0.913)            -> "91%"
    table(headers, lines)                     -> aligned columns for the terminal
    table(headers, lines, markdown=True)  -> Markdown table (to paste elsewhere)

Cells are already formatted strings; None becomes "–". Numbers keep a fixed format
(space as thousands separator, decimal comma) so that reports stay comparable.
"""
from __future__ import annotations

import os
import re
import sys
import unicodedata

EMPTY = "–"
_NUMERIC = re.compile(r"^[-+−]?\d")


def duration(seconds: float | None) -> str:
    if seconds is None:
        return EMPTY
    if seconds < 10:
        return f"{count(seconds, 1)} s"
    s = round(seconds)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        m, s = divmod(s, 60)
        return f"{m} min {s:02d} s" if s else f"{m} min"
    h, rest = divmod(s, 3600)
    return f"{h} h {rest // 60:02d} min"


def count(value: float | None, decimals: int = 0) -> str:
    """Thousands separated by a comma, decimal point."""
    if value is None:
        return EMPTY
    return f"{value:,.{decimals}f}"


def pct(part: float | None, total: float | None = None, decimals: int = 0) -> str:
    """pct(0.91) or pct(105, 194) -> "91%" / "54%"."""
    if part is None or total == 0:
        return EMPTY
    ratio = part / total if total is not None else part
    return f"{count(100 * ratio, decimals)}%"


def width(text: str) -> int:
    """Width on screen: combining accents count 0, wide characters 2."""
    n = 0
    for c in text:
        if unicodedata.combining(c):
            continue
        n += 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
    return n


def _pad(text: str, size: int, right: bool) -> str:
    margin = " " * (size - width(text))
    return margin + text if right else text + margin


def colors() -> bool:
    """Bold and underlines only towards a terminal (not in a file or a pipe)."""
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"


def _bold(text: str) -> str:
    return f"\033[1m{text}\033[0m" if colors() else text


def caption(text: str, level: int = 1, *, markdown: bool = False) -> str:
    if markdown:
        return f"{'#' * level} {text}"
    trait = ("═" if level == 1 else "─") * width(text)
    return f"{_bold(text)}\n{trait}"


def table(headers: list[str], lines: list[list], *, markdown: bool = False,
            right: list[bool] | None = None) -> str:
    """Aligned columns. `right` forces the alignment; by default a column whose cells
    all start with a digit is right-aligned."""
    lines = [[EMPTY if c is None else str(c) for c in l] for l in lines]
    n = len(headers)
    if right is None:
        # A column that is entirely empty ("–" everywhere) is right-aligned too.
        right = [bool(col) and all(c == EMPTY or _NUMERIC.match(c) for c in col)
                  for col in ([l[i] for l in lines] for i in range(n))]

    if markdown:
        sep = ["---:" if d else "---" for d in right]
        ranks = [headers, sep] + lines
        return "\n".join("| " + " | ".join(r) + " |" for r in ranks)

    sizes = [max([width(headers[i])] + [width(l[i]) for l in lines]) for i in range(n)]
    gap = "  "
    head = gap.join(_pad(e, t, d) for e, t, d in zip(headers, sizes, right)).rstrip()
    output = [_bold(head), gap.join("─" * t for t in sizes)]
    output += [gap.join(_pad(c, t, d) for c, t, d in zip(l, sizes, right)).rstrip()
               for l in lines]
    return "\n".join(output)
