"""Braille curves, btop style (no dependency other than rich).

Each braille character carries 2 x 4 dots: 2 successive measures, 4 levels per line.
Over `height` lines, a measure therefore has 4 x height levels. The color depends on the
height in the chart (fixed gradient, green at the bottom to red at the top), hence on the
absolute value: a chart that is red at the top means "near the maximum", never "near the
maximum of what is displayed".
"""
from __future__ import annotations

from collections.abc import Sequence

from rich.color import Color
from rich.style import Style
from rich.text import Text

# Braille dots, bottom to top: left column (7, 3, 2, 1), right column (8, 6, 5, 4).
_LEFT = (0x40, 0x04, 0x02, 0x01)
_RIGHT = (0x80, 0x20, 0x10, 0x08)

GRADIENTS = {
    "chaud": ("#3fb950", "#d29922", "#f85149"),     # green -> yellow -> red (loads)
    "froid": ("#2f81f7", "#a371f7", "#f778ba"),     # blue -> purple -> pink (throughputs)
}


def _mix(a: str, b: str, x: float) -> str:
    try:
        ca, cb = Color.parse(a).triplet, Color.parse(b).triplet
    except Exception:   # noqa: BLE001: a color must never crash the display
        return a if a.startswith("#") and len(a) == 7 else "#808080"
    if ca is None or cb is None:   # the terminal's "default" color: no RGB
        return "#808080"
    return "#" + "".join(f"{round(u + (v - u) * x):02x}" for u, v in zip(ca, cb))


def color(position: float, gradient: str | tuple[str, str, str] = "chaud") -> str:
    """Color at a relative height (0 = bottom, 1 = top). `gradient`: a name from
    GRADIENTS, or three colors (bottom, middle, top), for example those of the theme."""
    bottom, middle, top = GRADIENTS[gradient] if isinstance(gradient, str) else gradient
    position = min(1.0, max(0.0, position))
    if position < 0.5:
        return _mix(bottom, middle, position * 2)
    return _mix(middle, top, (position - 0.5) * 2)


def chart(values: Sequence[float | None], width: int, height: int, maximum: float,
           gradient: str | tuple[str, str, str] = "chaud", background: str | None = None) -> Text:
    """The last 2 x width values, the most recent on the right. None = no measure."""
    width, height = max(1, width), max(1, height)
    levels = 4 * height
    n = 2 * width
    series = list(values)[-n:]
    series = [None] * (n - len(series)) + series

    def level(v: float | None) -> int:
        if v is None or maximum <= 0:
            return 0
        x = max(0.0, min(1.0, v / maximum))
        return max(1, round(x * levels)) if v > 0 else 0   # the slightest signal shows

    top_values = [level(v) for v in series]
    text = Text()
    for line in range(height - 1, -1, -1):          # from the top line to the bottom one
        style = Style(color=color((line + 0.5) / height, gradient), bgcolor=background)
        base = 4 * line
        cases = []
        for i in range(width):
            g, d = top_values[2 * i] - base, top_values[2 * i + 1] - base
            bits = 0
            for k in range(min(4, max(0, g))):
                bits |= _LEFT[k]
            for k in range(min(4, max(0, d))):
                bits |= _RIGHT[k]
            # Empty cell: a space rather than the empty braille (U+2800), which some
            # fonts lack and render as a rectangle.
            cases.append(chr(0x2800 + bits) if bits else " ")
        text.append("".join(cases), style=style)
        if line:
            text.append("\n")
    return text
