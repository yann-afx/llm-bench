#!/usr/bin/env python3
"""Dashboard of the bench: run its commands, follow the hardware and the models.

    ./dashboard.py

On the left, the jobs, and below them a terminal: a real shell, which survives closing
the dashboard (benchlib/terminal_session.py), where a Claude Code session can be run; F1
passes the keyboard from the terminal to the list and back. Jobs are submitted there with
tools/submit.py. A command with --model goes through the GPU queue (one at a time, when
llama-swap answers); the others start at once. The waiting queue survives closing the
dashboard (.dashboard/queue.json): jobs not yet started are picked up again at the next
launch; the one that was running is not restarted.
The log tab timestamps each line and gives the time elapsed since the previous one.
On the right: llama-swap and the loaded model, the hardware curves (GPU, VRAM, RAM, CPU and
their temperatures, tokens/s, disk throughput), the progress of the selected job, then in
tabs the live output of the model, the job's log and llama-swap's log.

llama-swap is started by the dashboard if it is not already running, and stopped on exit.
Logs: .dashboard/jobs/<id>.log and .dashboard/llama-swap.log. Needs Textual and pyte
(sudo apt install python3-textual python3-pyte).
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from typing import Callable

try:
    from textual.app import App, ComposeResult
    from textual import events
    from textual.binding import Binding
    from textual.css.query import NoMatches
    from textual.color import Color as TColor
    from textual.message import Message
    from textual.containers import VerticalScroll, Grid, Horizontal, Vertical
    from textual.theme import Theme
    from textual.widget import Widget
    from textual.widgets import (Footer, Label, ListItem, ListView, RichLog, Static,
                                 TabbedContent, TabPane)
except ImportError:
    sys.exit(_("Textual is required: sudo apt install python3-textual"))

from rich.text import Text

from benchlib import llamaswap
from benchlib.i18n import _
from benchlib.display import duration, count
from benchlib.chart import chart
from benchlib.metrics import Hardware
try:
    from benchlib.terminal import Terminal
except ImportError:
    sys.exit(_("pyte is required for the dashboard terminal: sudo apt install python3-pyte"))
from benchlib.jobs import (STOPPED, WAITING, RUNNING, FOLDER, FAILED, DONE, SKIPPED,
                              PAUSED, Step, resume_command,
                              Job, Jobs, load_calls,
                              load_log)

HISTORY_MEASUREMENTS = 600       # seconds of curve kept
DEFAULT_THEME = "tokyo-night"
RELOADED_JOBS = 50             # jobs of previous sessions put back in the list
RESUME_LINES = 2000          # log lines shown again when switching job

# Icon and colour (palette() key) of each state.
ICONS = {WAITING: ("◷", None), RUNNING: ("▶", "info"), DONE: ("✔", "ok"),
          FAILED: ("✘", "error"), STOPPED: ("■", "attention"), SKIPPED: ("–", None),
          PAUSED: ("‖", "info")}

# Soft light themes: slightly tinted background (no pure white), desaturated accents,
# footer in the tone of the background. The light themes shipped with Textual are
# saturated (vivid orange, purple): too harsh in use.
SOFT_THEMES = [
    # Lavender: the Dracula colour family, lightened and softened.
    Theme(name="lavender", dark=False, foreground="#3B3651", background="#ECEAF2",
          surface="#E4E1EC", panel="#D9D5E4", primary="#7E6BAE", secondary="#6B7BA6",
          accent="#A86C93", warning="#A87F3E", error="#B4545A", success="#4E8C66",
          variables={"footer-background": "#E1DDEA", "footer-key-foreground": "#7E6BAE",
                     "footer-description-foreground": "#5A5470"}),
    # Paper: warm beige, brown ink.
    Theme(name="paper", dark=False, foreground="#3E3A33", background="#EEEAE0",
          surface="#E7E2D6", panel="#DCD6C8", primary="#5F7A8C", secondary="#7A8C6F",
          accent="#A0745A", warning="#A8823C", error="#A85450", success="#5E8A5A",
          variables={"footer-background": "#E4DFD2", "footer-key-foreground": "#5F7A8C",
                     "footer-description-foreground": "#5C5649"}),
    # Mist: light grey-blue (Nord palette).
    Theme(name="mist", dark=False, foreground="#2E3440", background="#E5E9F0",
          surface="#DDE2EA", panel="#D2D8E2", primary="#5E81AC", secondary="#81A1C1",
          accent="#8F7AA6", warning="#B5835A", error="#B0565E", success="#6E9A6A",
          variables={"footer-background": "#DCE1E9", "footer-key-foreground": "#5E81AC",
                     "footer-description-foreground": "#4C566A"}),
]

_PALETTES: dict[str, dict[str, str]] = {}

# Fallback colours (dark theme) when the theme gives no usable one.
_FALLBACK = {"ok": "#4EBF71", "attention": "#FFA62B", "error": "#BA3C5B", "info": "#0178D4",
            "accent": "#FFA62B", "second": "#6B7BA6", "empty": "#3A3D4A"}


def _style(value: str | None, key: str) -> str:
    """Colour usable by rich for text. Themes can give ANSI colours ("ansi_yellow",
    textual-ansi theme: kept, so that the terminal applies its own palette), the terminal's
    default colour ("ansi_default"), or relative values ("auto 60%") that Color.parse
    refuses."""
    try:
        c = TColor.parse(value)
    except Exception:   # noqa: BLE001 (ColorParseError, None…)
        return _FALLBACK[key]
    if c.ansi == -1:
        return "bright_black" if key == "empty" else "default"
    if c.ansi is not None:
        return value.removeprefix("ansi_")
    return c.hex6


def _rgb(value: str | None, key: str) -> str:
    """Always "#rrggbb" (curve gradients, which blend colours)."""
    try:
        c = TColor.parse(value)
    except Exception:   # noqa: BLE001
        return _FALLBACK[key]
    return _FALLBACK[key] if c.ansi == -1 else c.hex6


def palette(app: App) -> dict[str, str]:
    """Interface colours taken from the active theme (cached per theme): ok, attention,
    error, info, accent, second, empty (background of an empty bar) for text, and the
    same keys suffixed "_rgb" for the curve gradients."""
    name = app.theme
    if name not in _PALETTES:
        v = app.get_css_variables()
        plain = not app.current_theme.dark
        sources = {"ok": "success", "attention": "warning", "error": "error",
                   "info": "primary", "accent": "accent", "second": "secondary",
                   "empty": "panel-darken-2" if plain else "panel-lighten-2"}
        p = {}
        for key, var in sources.items():
            value = v.get(var) or v.get("panel")
            p[key] = _style(value, key)
            p[key + "_rgb"] = _rgb(value, key)
        _PALETTES[name] = p
    return _PALETTES[name]
# Orders of the job list (Ctrl+T): key → title shown (saved in .dashboard/sort.txt).
# "queue": what is running, then what remains to start in order of passage, then what is
# finished (the latest finished first): the upper part empties as runs go. Default mode.
SORTS = {"queue": _("queue"), "oldest": _("oldest on top"),
        "newest": _("newest on top"), "state": _("by state")}
# Charts grouped by theme. "columns" (3 × 2 grid): one column per theme, CPU above RAM,
# GPU above VRAM, then throughput and disks. "table" (2 × 3 grid): one row per theme.
CHART_ORDER = {"columns": ("g-cpu", "g-gpu", "g-tok", "g-ram", "g-vram", "g-disks"),
                 "table": ("g-cpu", "g-ram", "g-gpu", "g-vram", "g-tok", "g-disks")}
STATE_RANK = {RUNNING: 0, PAUSED: 1, WAITING: 2, FAILED: 3, STOPPED: 4, DONE: 5}

STATES = {WAITING: _("waiting"), RUNNING: _("running"), DONE: _("done"), FAILED: _("failed"),
         STOPPED: _("stopped"), SKIPPED: _("skipped"), PAUSED: _("paused")}


def _gb(mb: float | None) -> str:
    return "–" if mb is None else count(mb / 1024, 1)


# --- widgets ---------------------------------------------------------------------------

class Chart(Widget):
    """A braille curve in a frame; the frame title carries the current value."""

    DEFAULT_CSS = """
    Chart { border: round $foreground 30%; border-title-color: $foreground 85%;
                height: 1fr; padding: 0 0; }
    """

    def __init__(self, caption: str, maximum: float | None = None, gradient: str = "warm",
                 **kw):
        super().__init__(**kw)
        self.caption, self.maximum, self.gradient = caption, maximum, gradient
        self.values: deque[float | None] = deque(maxlen=HISTORY_MEASUREMENTS)
        self.lines: list[Text] = []   # text under the curve (throughput of each disk)
        self.border_title = caption

    def push(self, value: float | None, legend: str, maximum: float | None = None,
                lines: list[Text] | None = None) -> None:
        """legend: text of the frame title, Textual markup allowed ([b], [$warning])."""
        self.values.append(value)
        if maximum:
            self.maximum = maximum
        if lines is not None:
            self.lines = lines
        self.border_title = f"{self.caption} {legend}"
        self.refresh()

    def render(self) -> Text:
        size = self.content_size
        maximum = self.maximum
        if not maximum:   # automatic scale (tokens/s): at least 10, rounded
            seen = [v for v in self.values if v]
            maximum = max([10.0] + seen) * 1.1
        p = palette(self.app)
        gradient = ((p["ok_rgb"], p["attention_rgb"], p["error_rgb"]) if self.gradient == "warm"
                   else (p["second_rgb"], p["info_rgb"], p["accent_rgb"]))
        height = max(1, size.height - len(self.lines))
        curve = chart(self.values, size.width, height, maximum, gradient)
        if not self.lines:
            return curve
        return Text("\n").join([curve] + [l[:size.width] for l in self.lines])


def rate(mb_s: float | None) -> str:
    """Readable disk throughput: "0", "12 MB/s", "1.8 GB/s"."""
    if mb_s is None:
        return "–"
    if mb_s < 0.5:
        return "0"
    return f"{count(mb_s)} MB/s" if mb_s < 1000 else f"{count(mb_s / 1000, 1)} GB/s"


def heat(temp: float | None, attention: float, alert: float) -> str:
    """Temperature for a frame title, coloured beyond the thresholds."""
    if temp is None:
        return ""
    text = f"{temp:.0f} °C"
    if temp >= alert:
        return f"[bold $error]{text}[/]"
    return f"[$warning]{text}[/]" if temp >= attention else text


class StreamView(Widget):
    """What the model writes (reasoning in grey italics), call by call: those of the
    chosen job, or of the chosen step and its substeps. Follows the last call and its end
    as long as one does not scroll up; [ and ] (active list) move from one call to the
    other; wheel or PgUp/PgDn to scroll, F5 to go back to live."""

    DEFAULT_CSS = "StreamView { height: 1fr; }"

    def __init__(self, **kw):
        super().__init__(**kw)
        self._job: Job | None = None
        self._step: Step | None = None
        self.rank: int | None = None   # call shown among those seen; None = the last
        self.top: int | None = None   # first line displayed; None = follow the end
        self._key = None               # (call, tokens, width) of the last wrapping
        self._lines: list[Text] = []

    @property
    def job(self) -> Job | None:
        return self._job

    def choose(self, t: Job | None, step: Step | None = None) -> None:
        if t is not self._job or step is not self._step:
            self._job, self._step, self.rank, self.top = t, step, None, None

    def calls(self) -> list:
        """Calls of the job, or of the chosen step and its substeps."""
        t = self._job
        if t is None:
            return []
        if self._step is None:
            return list(t.calls)
        steps = list(t.steps)
        if self._step not in steps:
            return []
        i = steps.index(self._step)
        sub = {id(self._step)}
        for e in steps[i + 1:]:
            if e.level <= self._step.level:
                break
            sub.add(id(e))
        return [a for a in t.calls if a.step is not None and id(a.step) in sub]

    def current(self):
        seen = self.calls()
        if not seen:
            return None, 0, 0
        rank = len(seen) - 1 if self.rank is None else min(self.rank, len(seen) - 1)
        return seen[rank], rank, len(seen)

    def change_call(self, direction: int) -> None:
        """direction -1: previous call, +1: next (the last one: back to live)."""
        f, rank, n = self.current()
        if f is None:
            return
        rank = max(0, min(n - 1, rank + direction))
        self.rank = None if rank == n - 1 else rank
        self.top = None
        self.refresh()

    def _height(self) -> int:
        return max(0, self.content_size.height - 2)   # minus the header and the blank line

    def _split(self, f) -> list[Text]:
        """Lines of the call at the width of the area; recomputed only when they changed
        (up to ~35,000 characters per call, refreshed 4 times a second)."""
        width = max(10, self.content_size.width)
        key = (id(f), f.n, len(f.chunks), width)
        if key != self._key:
            if (self._key or (None,))[0] != id(f):
                self.top = None                       # other call: from the end
            text = Text()
            for kind, chunk in f.chunks:
                text.append(chunk, style="dim italic" if kind == "reasoning" else None)
            self._lines = list(text.wrap(self.app.console, width))
            self._key = key
        return self._lines

    def scroll(self, delta: int | None) -> None:
        """delta in lines (negative = scroll up); None = back to live (last call, end)."""
        f, _rank, _total = self.current()
        if f is None:
            return
        if delta is None:
            self.top = self.rank = None
            self.refresh()
            return
        n, h = len(self._split(f)), self._height()
        bottom = max(0, n - h)
        top = min(bottom, max(0, (bottom if self.top is None else self.top) + delta))
        self.top = None if top >= bottom else top
        self.refresh()

    def on_mouse_scroll_up(self, event) -> None:
        self.scroll(-3)
        event.stop()

    def on_mouse_scroll_down(self, event) -> None:
        self.scroll(3)
        event.stop()

    def render(self) -> Text:
        t = self._job
        if t is None:
            return Text(_("No job selected."), style="dim")
        f, rank, n = self.current()
        if f is None:
            return Text(_("No call to the model for this step.") if self._step is not None
                        else _("No model output for this job (not yet, or the command "
                               "does not call a model)."), style="dim")
        # First line: call k/N · model · title · tokens · tok/s; then the output.
        model = t.tracking.model if t.tracking and t.tracking.model else ""
        lines, h = self._split(f), self._height()
        bottom = max(0, len(lines) - h)
        top = bottom if self.top is None else min(self.top, bottom)
        pieces = [_("call {rank}/{total}").format(rank=rank + 1, total=n) + (" ([ ])" if n > 1 else ""),
                  model, f.header()]
        if f.step is not None and f.step is not self._step:
            pieces.append(_("step {label}").format(label=f.step.label))
        if f.time_of_day is not None:
            pieces.append(time.strftime("%H:%M:%S", time.localtime(f.time_of_day)))
        if self.top is not None or self.rank is not None:
            pieces.append((_("↑ lines {first}-{last} of {total} · ").format(
                first=top + 1, last=min(len(lines), top + h), total=len(lines))
                if self.top is not None else "") + _("F5 = live"))
        header = Text(" · ".join(x for x in pieces if x),
                      style=f"bold {palette(self.app)['accent']}")
        seen = lines[top:top + h] if h else []
        return Text("\n").join([header, Text("")] + seen)


class JobItem(ListItem):
    def __init__(self, job: Job):
        self.job = job
        self.expanded = False
        self.seen_version = job.steps_version   # step lines made for this version
        self.label = Label(self._text())
        super().__init__(self.label)

    def _text(self, rank: int | None = None) -> Text:
        if getattr(self.app, "layout_name", "") == "table":
            return self._line(rank)
        t = self.job
        icon, key = ICONS[t.state]
        text = Text()
        text.append(f"{icon} ", style=f"bold {palette(self.app)[key]}" if key else "dim")
        text.append(t.command + "\n", style="bold" if t.state == RUNNING else None)
        if t.steps:   # substeps: ▸ collapsed, ▾ expanded (click, → or ←)
            n = sum(1 for e in t.steps if e.state != SKIPPED)
            done_items = sum(1 for e in t.steps if e.state in (DONE, FAILED, STOPPED))
            text.append(f"  {'▾' if self.expanded else '▸'} "
                         + (_("{done}/{total} steps").format(done=done_items, total=n)
                            if done_items < n else
                            (_("1 step") if n == 1 else _("{total} steps").format(total=n)))
                         + "\n",
                         style=palette(self.app)["accent"])
        detail = STATES[t.state] + (" · " + _("started by Claude") if t.origin == "claude" else "")
        if t.state == RUNNING and t.pause_requested:
            detail += " · " + _("pause requested (end of the current task)")
        elif to_resume(t):
            detail += " · " + _("r to resume")
        elif to_resume(t) is False:
            detail += " · " + _("resume started")
        if t.state == WAITING and t.after is not None and t.after.state != DONE:
            detail += " · " + _("waits for the previous command of the batch")
        elif t.state == WAITING and rank:
            detail += " · " + (_("#{rank} in the GPU queue").format(rank=rank) if rank > 1
                               else _("next on the GPU"))
        if t.state == FAILED and t.code is not None:
            detail += " " + _("(code {code})").format(code=t.code)
        if t.duration() is not None:
            detail += f" · {duration(t.duration())}"
        if t.start is not None:   # start time, and the date if it is not today
            day = time.strftime("%d/%m ", time.localtime(t.start))
            detail += " · " + ("" if day == time.strftime("%d/%m ") else day) \
                + time.strftime("%H:%M", time.localtime(t.start))
        if t.state == RUNNING and t.tracking and t.tracking.total:
            detail += f" · {t.tracking.progress_state()}"
        text.append("  " + detail, style="dim")
        return text

    def _line(self, rank: int | None) -> Text:
        t = self.job
        icon, key = ICONS[t.state]
        p = palette(self.app)
        command = Text("  " if t.batch_id else "")
        if t.steps:
            command.append("▾ " if self.expanded else "▸ ", style=p["accent"])
        command.append(t.command, style="bold" if t.state == RUNNING else None)
        return table_row({
            "state": Text(icon, style=f"bold {p[key]}" if key else "dim"),
            "command": command,
            "start": Text(short_time(t.start), style="dim"),
            "duration": Text(duration(t.duration()) if t.duration() is not None else "", style="dim"),
            "progress": progress_of(t, self.app.column_width("progress")),
            "model": Text(model_of(t), style=p["accent"]),
            "result": Text(result_of(t, rank),
                             style=p["error"] if t.state == FAILED else "dim"),
            "origin": Text("Claude" if t.origin == "claude" else "", style="dim"),
        }, self.app.columns())

    def update_view(self, rank: int | None) -> None:
        self.label.update(self._text(rank))


# --- "table" layout: one line per job, in columns -----------------------------------------

# (key, title, width); width 0: the command takes the rest, up to COMMAND_MAX; beyond, the
# free space goes to the columns of WIDER, then to the command again.
COLUMNS = [("state", "", 1), ("command", _("Command"), 0), ("start", _("Start"), 11),
           ("duration", _("Duration"), 11), ("progress", _("Progress"), 18),
           ("model", _("Model(s)"), 30), ("result", _("Result"), 20), ("origin", _("Origin"), 7)]
COMMAND_MAX = 64
# On a wide screen, in this order: whole model names (40 characters and more), a longer
# progress bar beside counts such as 12345/12345, then a little more of the result.
WIDER = (("model", 44), ("progress", 26), ("result", 38))
# Columns removed, in this order, when the command has no room left.
OPTIONAL_COLUMNS = ("origin", "model", "progress", "start", "result")
COMMAND_WIDTH = 46   # the task name stays readable


def widths(total: int) -> list[tuple[str, str, int]]:
    cols = list(COLUMNS)

    def fixed() -> int:
        return sum(width for _key, _title, width in cols) + len(cols) - 1

    for key in OPTIONAL_COLUMNS:
        if total - fixed() >= COMMAND_WIDTH:
            break
        cols = [c for c in cols if c[0] != key]
    rest = max(10, total - fixed())
    sizes = {c: l for c, _t, l in cols}
    sizes["command"] = min(rest, COMMAND_MAX)
    rest -= sizes["command"]
    for key, most in WIDER:
        if key in sizes:
            more = min(rest, most - sizes[key])
            sizes[key] += more
            rest -= more
    sizes["command"] += rest
    return [(c, t, sizes[c]) for c, t, _l in cols]


def table_row(cells: dict, cols: list[tuple[str, str, int]]) -> Text:
    """The cells (text or Text) cut or padded to the width of their column."""
    line = Text(no_wrap=True, overflow="crop")
    for i, (key, _title, l) in enumerate(cols):
        c = cells.get(key) or ""
        c = c.copy() if isinstance(c, Text) else Text(str(c))
        c.truncate(l, overflow="ellipsis", pad=True)
        if i:
            line.append(" ")
        line.append_text(c)
    return line


def short_time(when: float | None) -> str:
    if when is None:
        return ""
    day = time.strftime("%d/%m ", time.localtime(when))
    return ("" if day == time.strftime("%d/%m ") else day) \
        + time.strftime("%H:%M", time.localtime(when))


def model_of(t: Job) -> str:
    """The model(s) announced by the script, otherwise read from the command."""
    if t.tracking is not None and t.tracking.model:
        return t.tracking.model
    if t.info.get("model"):
        return t.info["model"]
    found = re.findall(r"--(?:model|planificateur|executeur)[= ](\S+)", t.command)
    return " + ".join(found)


def bar(finished: int, total: int, width: int = 6) -> str:
    full = round(width * min(1.0, finished / total)) if total else 0
    return "▰" * full + "▱" * (width - full)


def bar_and_count(finished: int, total: int, width: int) -> Text:
    """The count always whole; the bar takes what is left of the column (6 blocks or more)."""
    count = f" {finished}/{total}"
    return Text(bar(finished, total, max(6, width - len(count))) + count)


def progress_of(t: Job, width: int = 0) -> Text:
    """Tasks done/planned (announced by the script), otherwise steps."""
    s = t.tracking
    finished, total = (s.finished, s.total) if s is not None and s.total else \
        (t.info.get("done", 0), t.info.get("total", 0))
    if not total and t.steps:
        finished = sum(1 for e in t.steps if e.state in (DONE, FAILED, STOPPED))
        total = sum(1 for e in t.steps if e.state != SKIPPED)
    if not total:
        return Text("")
    # The estimated remainder is not here (narrow column): it is in the list title, for
    # the whole queue.
    return bar_and_count(finished, total, width)


def result_of(t: Job, rank: int | None = None) -> str:
    """Exit code and detail of the last finished level-0 step."""
    if t.state == RUNNING and t.pause_requested:
        return _("pause requested")
    if t.state == PAUSED:
        return _("resume started") if to_resume(t) is False else _("r to resume")
    if t.state == WAITING:
        if t.after is not None and t.after.state != DONE:
            return _("waits for the previous one")
        return (_("#{rank} in the GPU queue").format(rank=rank) if rank and rank > 1
                else _("next on the GPU") if rank else "")
    detail = next((e.detail for e in reversed(t.steps)
                   if e.level == 0 and e.ended is not None and e.detail), "")
    code = _("code {code}").format(code=t.code) if t.state == FAILED and t.code is not None else ""
    return " · ".join(x for x in (code, detail) if x)


def to_resume(t: Job) -> bool | None:
    """True: paused, to resume (r); False: paused but already resumed; None: not paused."""
    if t.state != PAUSED:
        return None
    return not t.info.get("resumed_by")


def resumable(t: Job) -> bool:
    """r possible: paused, or bench run stopped / failed (resume on its file)."""
    return to_resume(t) is True or (t.state in (STOPPED, FAILED)
                                      and resume_command(t) is not None)


def batch_state(jobs: list[Job]) -> str:
    """Overall state of a batch: running if one is running, failed or stopped if it
    stopped there, done if everything succeeded, otherwise waiting."""
    # A paused job already resumed counts as succeeded: its resume carries the rest.
    states = {DONE if to_resume(t) is False else t.state for t in jobs}
    for e in (RUNNING, PAUSED, FAILED, STOPPED):
        if e in states:
            return e
    return DONE if states == {DONE} else WAITING


class BatchItem(ListItem):
    """Node of a batch of commands: expanded (click, →), it shows its commands below."""

    def __init__(self, batch: str, members: Callable[[], list[Job]]):
        self.batch, self.members = batch, members
        self.expanded = False
        self.label = Label(self._text())
        super().__init__(self.label, classes="batch")

    def representative(self) -> Job | None:
        """The job shown on the right when the batch is highlighted: the running one,
        otherwise the last started, otherwise the first."""
        m = self.members()
        if not m:
            return None
        return next((t for t in m if t.state == RUNNING), None) \
            or next((t for t in reversed(m) if t.start is not None), m[0])

    def _text(self) -> Text:
        if getattr(self.app, "layout_name", "") == "table":
            return self._line()
        m = self.members()
        state = batch_state(m)
        icon, key = ICONS[state]
        p = palette(self.app)
        text = Text()
        text.append(f"{icon} ", style=f"bold {p[key]}" if key else "dim")
        text.append(_("Batch of {count} commands").format(count=len(m)), style="bold")
        text.append(f"  {'▾' if self.expanded else '▸'}\n", style=p["accent"])
        done_jobs = sum(1 for t in m if t.state == DONE)
        detail = f"{STATES[state]} · " + _("{done}/{total} succeeded").format(done=done_jobs, total=len(m))
        starts = [t.start for t in m if t.start is not None]
        if starts:
            end_times = [t.ended for t in m if t.ended is not None]
            ended = time.time() if any(t.state == RUNNING for t in m) or not end_times else max(end_times)
            detail += f" · {duration(ended - min(starts))}"
            day = time.strftime("%d/%m ", time.localtime(min(starts)))
            detail += " · " + ("" if day == time.strftime("%d/%m ") else day) \
                + time.strftime("%H:%M", time.localtime(min(starts)))
        running = next((t for t in m if t.state == RUNNING), None)
        if running is not None:
            name = running.command if len(running.command) < 50 else running.command[:47] + "…"
            detail += f"\n  ▶ {name}"
        text.append("  " + detail, style="dim")
        return text

    def _line(self) -> Text:
        m = self.members()
        state = batch_state(m)
        icon, key = ICONS[state]
        p = palette(self.app)
        starts = [t.start for t in m if t.start is not None]
        end_times = [t.ended for t in m if t.ended is not None]
        running = any(t.state == RUNNING for t in m)
        elapsed = ((time.time() if running or not end_times else max(end_times)) - min(starts)) \
            if starts else None
        done_jobs = sum(1 for t in m if t.state == DONE)
        command = Text("▾ " if self.expanded else "▸ ", style=p["accent"])
        command.append(_("Batch of {count} commands").format(count=len(m)), style="bold")
        models = list(dict.fromkeys(x for x in map(model_of, m) if x))
        return table_row({
            "state": Text(icon, style=f"bold {p[key]}" if key else "dim"),
            "command": command,
            "start": Text(short_time(min(starts) if starts else None), style="dim"),
            "duration": Text(duration(elapsed) if elapsed is not None else "", style="dim"),
            "progress": bar_and_count(done_jobs, len(m), self.app.column_width("progress")),
            "model": Text(", ".join(models), style=p["accent"]),
            "result": Text(_("{done}/{total} succeeded").format(done=done_jobs, total=len(m)),
                             style=p["error"] if state == FAILED else "dim"),
            "origin": Text("Claude" if any(t.origin == "claude" for t in m) else "",
                            style="dim"),
        }, self.app.columns())

    def update_view(self) -> None:
        self.label.update(self._text())


class StepItem(ListItem):
    """A substep, under its expanded job; choosing it shows its part of the log."""

    def __init__(self, job: Job, step: Step):
        self.job, self.step = job, step
        self.label = Label(self._text())
        super().__init__(self.label, classes="step" + (" in-batch" if job.batch_id else ""))

    def _text(self) -> Text:
        if getattr(self.app, "layout_name", "") == "table":
            return self._line()
        e = self.step
        icon, key = ICONS.get(e.state, ICONS[RUNNING])
        text = Text("  " * e.level)
        text.append(f"{icon} ", style=f"{palette(self.app)[key]}" if key else "dim")
        if e.planned or e.state == SKIPPED:      # upcoming, or passed over without having happened
            text.append(e.label, style="dim strike" if e.state == SKIPPED else "dim")
            if e.state == SKIPPED:
                text.append("  " + _("skipped"), style="dim")
            return text
        text.append(e.label, style="bold" if e.opened else None)
        detail = " · ".join(x for x in (duration(e.duration()), e.detail) if x)
        text.append(f"  {detail}", style="dim")
        return text

    def _line(self) -> Text:
        e = self.step
        icon, key = ICONS.get(e.state, ICONS[RUNNING])
        p = palette(self.app)
        indent = "  " * (1 + (1 if self.job.batch_id else 0) + e.level)
        style = "dim strike" if e.state == SKIPPED else "dim" if e.planned else \
            "bold" if e.opened else None
        return table_row({
            "state": Text(icon, style=p[key] if key else "dim"),
            "command": Text(indent + e.label, style=style),
            "start": Text(time.strftime("%H:%M:%S", time.localtime(e.start))
                          if e.start else "", style="dim"),
            "duration": Text(duration(e.duration()) if e.duration() is not None else "", style="dim"),
            "result": Text(_("skipped") if e.state == SKIPPED else e.detail,
                             style=p["error"] if e.state == FAILED else "dim"),
        }, self.app.columns())

    def update_view(self) -> None:
        self.label.update(self._text())


class JobList(ListView):
    BINDINGS = [
        Binding("enter", "app.edit", _("Resubmit")),
        Binding("x", "app.stop", _("Stop")),
        Binding("p", "app.pause", _("Pause")),
        Binding("r", "app.resume", _("Resume"), show=False),
        Binding("delete", "app.remove", _("Remove")),
        Binding("right", "app.expand(True)", _("Steps"), show=False),
        Binding("left", "app.expand(False)", _("Collapse"), show=False),
        Binding("left_square_bracket", "app.call(-1)", _("Prev. call"), key_display="["),
        Binding("right_square_bracket", "app.call(1)", _("Next call"), key_display="]"),
    ]


# --- application -----------------------------------------------------------------------

class Dashboard(App):
    TITLE = "llm-bench"
    CSS = """
    /* Two layouts on the same grid (Ctrl+B), designed for 1920×1080 (about 240×60
       characters); the terminal is moved in the order of the children
       (_place_terminal):
       "columns": jobs, hardware, outputs, terminal. Jobs top left and terminal below,
       half the height each; hardware top right, outputs below.
       "table": jobs, terminal, hardware, outputs. Jobs as a table over the full width,
       terminal as a strip below, then hardware on the left and outputs on the right. */
    #screen-grid { layout: grid; grid-size: 2 3; grid-columns: 38% 1fr; grid-rows: 19 1fr 50%; }
    #screen-grid.table { grid-columns: 62 1fr; grid-rows: 28% 36% 1fr; }
    #left { row-span: 2; height: 100%; border: round $primary;
              border-title-color: $primary; border-title-style: bold; }
    #screen-grid.table #left { row-span: 1; column-span: 2; }
    #hardware { height: 100%; }
    #outputs { row-span: 2; height: 100%; }
    #screen-grid.table #outputs { row-span: 1; }
    #terminal-frame { height: 100%; border: round $primary; border-title-color: $primary;
                      border-title-style: bold; }
    #terminal-frame:focus-within { border: round $accent; }
    #screen-grid.table #terminal-frame { column-span: 2; }
    /* Fullscreen (F10): the terminal alone, over the whole grid; the other frames are
       hidden (display: none takes no cell). */
    #screen-grid.full { grid-size: 1 1; grid-columns: 1fr; grid-rows: 1fr; }
    #screen-grid.full #left, #screen-grid.full #hardware, #screen-grid.full #outputs { display: none; }
    #screen-grid.full #terminal-frame, #screen-grid.full.table #terminal-frame { column-span: 1;
                                                                          row-span: 1; }
    #screen-grid.table #charts { grid-size: 2 3; height: 1fr; }
    #headers { display: none; height: 1; padding: 0 1; }
    #screen-grid.table #headers { display: block; }
    /* Table: one line per job, aligned on the columns (the indentation of the commands
       of a batch and of the steps is in the Command column). */
    #screen-grid.table JobList > ListItem { margin-bottom: 0; padding: 0 1; }
    #left:focus-within { border: round $accent; }
    JobList { height: 1fr; background: transparent; }
    JobList > ListItem { padding: 0 1; margin-bottom: 1; background: transparent; }
    /* Hover: tint of the primary colour, lighter than the highlighted line (defined
       after, it wins when both coincide). */
    JobList > ListItem.-hovered { background: $primary 18%; }
    JobList > ListItem.-highlight { background: $boost; }
    JobList > ListItem.-highlight.-hovered { background: $primary 30%; }
    JobList > ListItem.expanded { margin-bottom: 0; }
    JobList > ListItem.step { margin-bottom: 0; padding: 0 1 0 3; }
    JobList > ListItem.step.last-step { margin-bottom: 1; }
    JobList > ListItem.batch.expanded { margin-bottom: 0; }
    JobList > ListItem.member { padding: 0 1 0 3; margin-bottom: 0; }
    JobList > ListItem.member.last-member { margin-bottom: 1; }
    JobList > ListItem.member.expanded { margin-bottom: 0; }
    JobList > ListItem.step.in-batch { padding: 0 1 0 5; }
    #state { height: 1; padding: 0 1; }
    #charts { grid-size: 3 2; height: 14; }
    #progress { height: 4; border: round $foreground 30%; border-title-color: $foreground 85%;
                   padding: 0 1; }
    #outputs TabbedContent { height: 1fr; }
    TabPane { padding: 0 1; }
    RichLog { background: transparent; }
    """
    BINDINGS = [
        Binding("f1", "switch_focus", _("Terminal/list"), priority=True),
        Binding("f10", "fullscreen", _("Fullscreen"), priority=True),
        Binding("shift+f1", "fullscreen", _("Fullscreen"), show=False, priority=True),
        Binding("ctrl+l", "clear", _("Clear the list")),
        Binding("ctrl+t", "sort", _("Sort")),
        Binding("ctrl+b", "layout", _("Layout")),
        Binding("f2", "llamaswap", _("Restart llama-swap")),
        Binding("f3", "unload", _("Unload")),
        Binding("f4", "theme(1)", _("Theme")),
        Binding("shift+f4", "theme(-1)", _("Previous theme"), show=False),
        Binding("f12", "tab('description')", _("Description"), show=False),
        Binding("f5", "tab('model')", _("Output"), show=False),
        Binding("f6", "tab('job-log')", _("Log"), show=False),
        Binding("f7", "tab('llama')", _("llama-swap"), show=False),
        # Priority bindings: otherwise the job list (scrollable) takes them when it has
        # the focus. They act on the displayed tab.
        Binding("pageup", "page(-1)", _("Scroll"), show=False, priority=True),
        Binding("pagedown", "page(1)", _("Scroll"), show=False, priority=True),
        Binding("f8", "read", _("Read (less)")),
        Binding("f9", "copy", _("Copy")),
        Binding("ctrl+q", "quit_app", _("Quit"), priority=True),
    ]

    # Actions without purpose in read-only mode (second dashboard): they start, stop or
    # modify the queue, which only the main dashboard drives.
    DRIVING_ACTIONS = frozenset({"clear", "llamaswap", "unload", "edit", "stop",
                                 "pause", "resume", "remove"})

    def __init__(self, *, folder: Path = FOLDER, start_llamaswap: bool = True,
                 reading: int = 0, terminal: bool = True,
                 terminal_command: list[str] | None = None):
        """terminal=False: no terminal session (tests). terminal_command: the program of
        the terminal session instead of the user's shell (screenshots)."""
        super().__init__()
        self.with_terminal = terminal
        self.terminal_command = terminal_command
        self.reading = reading                # process number of the main dashboard, or 0
        self.theme_file = folder / "theme.txt"
        self.layout_file = folder / "layout.txt"
        try:
            layout_value = self.layout_file.read_text().strip()
        except OSError:
            layout_value = ""
        self.layout_name = layout_value if layout_value in ("columns", "table") else "columns"
        self.sort_file = folder / "sort.txt"
        try:
            sort = self.sort_file.read_text().strip()
        except OSError:
            sort = ""
        self.sort = sort if sort in SORTS else "queue"
        for theme in SOFT_THEMES:
            self.register_theme(theme)
        self.llama = llamaswap.LlamaSwap(log=folder / "llama-swap.log")
        self.jobs = Jobs(folder, gpu_ready=lambda: self.llama.ready,
                               history=RELOADED_JOBS, reading=bool(reading))
        self.hardware = Hardware(interval=1.0)
        self.start_llamaswap = start_llamaswap and not reading
        self._tic = 0
        self.selection: Job | None = None
        self.step_seen: Step | None = None    # substep whose log is read
        self._step_without_line = False         # it was still planned (not started)
        self._lines_seen = 0                 # log lines already displayed
        self._llama_seen = 0
        self._states: dict[str, str] = {}      # to spot state changes
        self._n_stream: dict[str, int] = {}     # tokens seen at the previous measure
        self._quit_before = 0.0
        self._ends_written: set[str] = set()

    def compose(self) -> ComposeResult:
        with Grid(id="screen-grid", classes=self.layout_name):
            with Vertical(id="left"):
                yield Static(id="headers")
                yield JobList(id="list")
            with Vertical(id="hardware"):
                yield Static(id="state")
                with Grid(id="charts"):
                    charts = {"g-cpu": Chart("CPU", 100, id="g-cpu"),
                               "g-ram": Chart("RAM", id="g-ram"),
                               "g-gpu": Chart("GPU", 100, id="g-gpu"),
                               "g-vram": Chart("VRAM", id="g-vram"),
                               "g-tok": Chart(_("Generation"), None, "cold", id="g-tok"),
                               "g-disks": Chart(_("Disks"), None, "cold", id="g-disks")}
                    for identifier in CHART_ORDER[self.layout_name]:
                        yield charts[identifier]
                yield Static(id="progress")
            with Vertical(id="outputs"), TabbedContent(initial="model"):
                # Description: what the highlighted job corresponds to (task, models,
                # settings, usual duration); benchlib/description.py.
                with TabPane(_("Description (F12)"), id="description"):
                    with VerticalScroll(id="description-scroll"):
                        yield Static(id="description-text")
                with TabPane(_("Model output (F5)"), id="model"):
                    yield StreamView(id="stream")
                with TabPane(_("Log (F6)"), id="job-log"):
                    yield RichLog(id="log", max_lines=20_000, wrap=False, min_width=40)
                with TabPane(_("llama-swap (F7)"), id="llama"):
                    yield RichLog(id="log-llama", max_lines=5000, wrap=False, min_width=40)
            with Vertical(id="terminal-frame"):
                yield Terminal(folder=self.jobs.folder, cwd=Path(__file__).resolve().parent,
                               command=self.terminal_command,
                               active=self.with_terminal, id="terminal")
        yield Footer()

    def on_mount(self) -> None:
        # Theme: the last one chosen (F4, Shift+F4, or Ctrl+P → "Change theme").
        self.theme_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            chosen = self.theme_file.read_text().strip()
        except OSError:
            chosen = ""
        self.theme = chosen if chosen in self.available_themes else DEFAULT_THEME
        self._theme_initial = self.theme   # its announcement at startup is not notified
        self.theme_changed_signal.subscribe(self, self._theme_change)
        self._list_title()
        self.hardware.begin()
        self.llama.watch()
        if self.start_llamaswap:
            self.llama.begin()
        self._place_terminal()
        self.query_one("#terminal-frame").border_title = _("Terminal (F1)")
        if self.reading:
            # The terminal stays usable: it is the same session as the other dashboard.
            self.query_one("#list").focus()
            self.notify(_("Read-only: another dashboard is already open and drives the "
                          "queue. This one shows it without starting or stopping anything."),
                        timeout=10)
        else:
            self.query_one("#terminal").focus()
            # Presence of the dashboard, for tools/submit.py.
            (self.jobs.folder / "dashboard.pid").write_text(str(os.getpid()))
        self.set_interval(0.25, self._fast)
        self.set_interval(1.0, self._every_second)
        self._fast()
        if self.jobs.items:   # the most recent of the reloaded jobs, once the list is mounted
            self.call_after_refresh(self._select, self.jobs.items[-1])
        if self.jobs.resumed:
            self.notify(_("{count} waiting job(s) picked up from the previous session.")
                        .format(count=self.jobs.resumed), timeout=8)

    # --- refreshes ----------------------------------------------------------
    def check_action(self, action: str, parameters: tuple) -> bool | None:
        # PgUp / PgDn (priority bindings) go to the terminal when it has the keyboard.
        if action == "page" and self.focused is not None and self.focused.id == "terminal":
            return False
        return not (self.reading and action in self.DRIVING_ACTIONS)

    def _reread(self) -> None:
        """Read-only: the state comes from the disk, once a second."""
        self._tic += 1
        if self._tic % 4 != 1:
            return
        try:
            vanished = self.jobs.reread()
        except Exception as exc:   # a half-written file: at the next pass
            self.log(f"reread: {exc!r}")
            return
        if vanished:
            self._drop_lines({id(t) for t in vanished})

    def _tearing_down(self) -> bool:
        """The interface is unmounted (closing) while a timer still runs: its widgets can
        no longer be found. #state exists as long as it is in place."""
        return not self.query("#state")

    def _fast(self) -> None:
        try:
            self._fast_unguarded()
        except NoMatches:
            if not self._tearing_down():
                raise

    def _fast_unguarded(self) -> None:
        if self.reading:
            self._reread()
        for t in self.jobs.poll_requests():
            self.notify(_("Command started by Claude: {command}").format(command=t.command),
                        timeout=6)
            self._after_add(t)
        self.jobs.advance_queue()
        self._update_list()
        self._update_state()
        self._update_progress()
        self._update_logs()
        stream = self.query_one("#stream", StreamView)
        stream.choose(self.selection, self.step_seen)
        stream.refresh()

    def _update_list(self) -> None:
        items = self.query_one("#list", JobList)
        known = {e.job.id: e for e in items.query(JobItem)}
        batches = {e.batch: e for e in items.query(BatchItem)}
        for t in self.jobs.items:
            if t.id not in known:
                e = JobItem(t)
                if t.batch_id is None:
                    items.append(e)
                else:
                    self._add_to_batch(batches, e)
            before = self._states.get(t.id)
            if before != t.state:
                self._states[t.id] = t.state
                # A job starts: follow it, unless a running job is already being watched.
                if t.state == RUNNING and (self.selection is None
                                        or self.selection.state != RUNNING):
                    self._select(t)
                elif before == RUNNING:
                    name = t.command if len(t.command) < 60 else t.command[:57] + "…"
                    self.notify(f"{STATES[t.state]} · {duration(t.duration())}\n{name}",
                                severity="error" if t.state == FAILED else "information",
                                timeout=8)
        for e in items.query(JobItem):
            e.update_view(self.jobs.position(e.job))
            if e.expanded:
                self._show_steps(e)
        for e in items.query(StepItem):
            e.update_view()
        for e in items.query(BatchItem):
            e.update_view()
        self._sort()
        self._list_title()
        self._update_headers()

    # --- "table" layout ----------------------------------------------------
    def columns(self) -> list[tuple[str, str, int]]:
        """Column widths of the job table, from the width of the list."""
        try:
            width = self.query_one("#list", JobList).content_size.width - 4   # margin and scrollbar
        except Exception:   # not mounted yet
            width = 0
        width = width if width > 20 else 140
        if getattr(self, "_cols_key", None) != width:
            self._cols_key, self._cols = width, widths(width)
        return self._cols

    def column_width(self, key: str) -> int:
        return next((l for c, _t, l in self.columns() if c == key), 0)

    def _update_headers(self) -> None:
        if self.layout_name != "table":
            return
        cols = self.columns()
        if getattr(self, "_headers_seen", None) is not cols:
            self._headers_seen = cols
            self.query_one("#headers", Static).update(
                table_row({c: Text(t, style="bold") for c, t, _width in cols}, cols))

    # --- sorting the list ------------------------------------------------------------
    def _list_title(self) -> None:
        """Frame title: the sort, and the count that shows the queue emptying."""
        states = [t.state for t in self.jobs.items]
        running, waiting = states.count(RUNNING), states.count(WAITING)
        done_jobs = len(states) - running - waiting
        rest = self._queue_duration() if running or waiting else ""
        count_text = " · ".join(x for x in (
            _("{count} running").format(count=running) if running else "",
            _("{count} to start").format(count=waiting) + (f" ({rest})" if rest else "")
            if waiting else rest,
            _("{count} done").format(count=done_jobs) if done_jobs else "") if x)
        caption = (f"{SORTS[self.sort].capitalize()} · {count_text}" if count_text
                   else _("Commands") + f" · {SORTS[self.sort]}")
        self.query_one("#left").border_title = \
            (_("READ-ONLY") + " · " if self.reading else "") + caption

    def _order_charts(self) -> None:
        """Arrange the charts by theme according to the layout (see CHART_ORDER)."""
        grid = self.query_one("#charts")
        wanted = [self.query_one("#" + identifier) for identifier in CHART_ORDER[self.layout_name]]
        if list(grid.children) == wanted:
            return
        previous = None
        for g in wanted:
            children = list(grid.children)
            if previous is None:
                if children[0] is not g:
                    grid.move_child(g, before=0)
            elif children[children.index(previous) + 1] is not g:
                grid.move_child(g, after=previous)
            previous = g

    def action_layout(self) -> None:
        """Ctrl+B: list on the left ("columns") or jobs as a table over the full width."""
        self.layout_name = "table" if self.layout_name == "columns" else "columns"
        try:
            self.layout_file.write_text(self.layout_name)
        except OSError:
            pass
        term_screen = self.query_one("#screen-grid")
        term_screen.set_class(self.layout_name == "table", "table")
        self._place_terminal()
        self._order_charts()
        self._update_list()

    def action_sort(self) -> None:
        keys = list(SORTS)
        self.sort = keys[(keys.index(self.sort) + 1) % len(keys)]
        try:
            self.sort_file.write_text(self.sort)
        except OSError:
            pass
        self._list_title()
        self._sort()
        items = self.query_one("#list", JobList)
        if items.highlighted_child is not None:
            self.call_after_refresh(items.scroll_to_widget, items.highlighted_child,
                                    animate=False)

    def _block_key(self, jobs: list[Job]) -> tuple:
        """Sort key of a block (a job, or a batch and its commands)."""
        date = min(t.start or t.created for t in jobs)
        if self.sort == "queue":
            state = batch_state(jobs) if len(jobs) > 1 or jobs[0].batch_id else jobs[0].state
            if state == RUNNING:
                return (0, date)
            if state == WAITING:
                # Order of passage: rank in the GPU queue; the rare waiting commands without
                # GPU (batch waiting for the previous one) follow their submission date.
                ranks = [r for r in (self.jobs.position(t) for t in jobs
                                     if t.state == WAITING) if r]
                return (1, min(ranks) if ranks else 10 ** 6, date)
            if state == PAUSED:
                return (2, -date)
            return (3, -max(t.ended or t.start or t.created for t in jobs))
        if self.sort == "newest":
            return (-date,)
        if self.sort == "state":
            state = batch_state(jobs) if len(jobs) > 1 or jobs[0].batch_id else jobs[0].state
            return (STATE_RANK.get(state, 5), -date)
        return (date,)

    def _sort(self) -> None:
        """Arrange the blocks of lines (a job and its steps; a batch, its commands and their
        steps) in the chosen order; moves nothing if they are already there."""
        items = self.query_one("#list", JobList)
        block_list: dict[tuple, list[ListItem]] = {}
        members: dict[tuple, list[Job]] = {}
        for x in items._nodes:
            if isinstance(x, BatchItem):
                key = ("batch", x.batch)
            elif isinstance(x, (JobItem, StepItem)):
                key = ("batch", x.job.batch_id) if x.job.batch_id else ("t", x.job.id)
                if isinstance(x, JobItem):
                    members.setdefault(key, []).append(x.job)
            else:
                continue
            block_list.setdefault(key, []).append(x)
        order = sorted((c for c in block_list if members.get(c)),
                       key=lambda c: self._block_key(members[c]))
        wanted = [x for c in order for x in block_list[c]]
        places = set(map(id, wanted))
        wanted += [x for x in items._nodes if id(x) not in places]   # empty batch: at the end
        if list(items._nodes) == wanted:
            return
        highlighted = items.highlighted_child
        previous = None
        for x in wanted:
            if previous is None:
                if items._nodes[0] is not x:
                    items.move_child(x, before=0)
            elif items._nodes[items._nodes.index(previous) + 1] is not x:
                items.move_child(x, after=previous)
            previous = x
        self._rehighlight(highlighted)

    def _add_to_batch(self, batches: dict[str, "BatchItem"], e: JobItem) -> None:
        """Command of a batch: under the batch node (created at its first command), after
        its other commands; hidden if the batch is collapsed."""
        items = self.query_one("#list", JobList)
        batch = e.job.batch_id
        node = batches.get(batch)
        highlighted = items.highlighted_child
        if node is None:
            node = batches[batch] = BatchItem(batch, lambda: self.jobs.batch_part(batch))
            items.append(node)
        after = self._batch_end(node)
        if isinstance(after, JobItem):
            after.remove_class("last-member")
        e.add_class("member", "last-member")
        self._hide(e, not node.expanded)
        items.mount(e, after=after)
        self._rehighlight(highlighted)

    def _batch_end(self, node: "BatchItem") -> ListItem:
        """Last displayed line of the batch (itself, a command, or a step)."""
        nodes = self.query_one("#list", JobList)._nodes
        last: ListItem = node
        if node not in nodes:
            # List being unmounted (closing: the timer still runs), or node not yet
            # mounted: nothing after it.
            return last
        for x in nodes[nodes.index(node) + 1:]:
            if isinstance(x, (JobItem, StepItem)) and x.job.batch_id == node.batch:
                last = x
            else:
                break
        return last

    @staticmethod
    def _hide(e: ListItem, cache: bool) -> None:
        """Hidden and disabled: the list arrows skip disabled lines."""
        e.display = not cache
        e.disabled = cache

    def _members(self, node: "BatchItem") -> list[JobItem]:
        return [e for e in self.query_one("#list", JobList).query(JobItem)
                if e.job.batch_id == node.batch]

    def _node_of(self, batch: str | None) -> "BatchItem | None":
        if batch is None:
            return None
        return next((n for n in self.query_one("#list", JobList).query(BatchItem)
                     if n.batch == batch), None)

    def _expand_batch(self, node: "BatchItem", open_: bool) -> None:
        items = self.query_one("#list", JobList)
        highlighted = items.highlighted_child
        node.expanded = open_
        node.set_class(open_, "expanded")
        for e in self._members(node):
            if not open_:
                if e.expanded:
                    self._collapse(e)
                if highlighted is e or (isinstance(highlighted, StepItem)
                                      and highlighted.job is e.job):
                    highlighted = node
            self._hide(e, not open_)
        node.update_view()
        self._rehighlight(highlighted)

    def _step_lines(self, e: JobItem) -> list[StepItem]:
        return [x for x in self.query_one("#list", JobList).query(StepItem)
                if x.job is e.job]

    def _show_steps(self, e: JobItem) -> None:
        """Add under the expanded job its steps not yet displayed (they are only ever
        appended), keeping the highlighted line."""
        items = self.query_one("#list", JobList)
        t = e.job
        seen = self._step_lines(e)
        highlighted = items.highlighted_child
        if e.seen_version != t.steps_version or len(seen) > len(t.steps):
            # Step inserted in the middle or removed: lines redone, highlight kept on the
            # same step (or on the job if it disappeared).
            e.seen_version = t.steps_version
            for x in seen:
                x.remove()
            if isinstance(highlighted, StepItem) and highlighted.job is t:
                retain = highlighted.step
                highlighted = e
            else:
                retain = None
            seen = []
        else:
            retain = None
        new_items = [StepItem(t, x) for x in t.steps[len(seen):]]
        if not new_items:
            return
        if seen:
            seen[-1].remove_class("last-step")
        new_items[-1].add_class("last-step")
        items.mount(*new_items, after=seen[-1] if seen else e)
        if retain is not None:
            highlighted = next((x for x in new_items if x.step is retain), e)
        self._rehighlight(highlighted)

    def _rehighlight(self, item: ListItem | None) -> None:
        """Adding or removing lines shifts the ranks: put the list index back on the
        element that was highlighted."""
        items = self.query_one("#list", JobList)

        def realign() -> None:
            if item is not None and item in items._nodes:
                i = items._nodes.index(item)
                if items.index != i:
                    items.index = i
        self.call_after_refresh(realign)

    def action_expand(self, open_: bool) -> None:
        """→ expands the highlighted job, ← collapses it (from one of its steps too)."""
        items = self.query_one("#list", JobList)
        current = items.highlighted_child
        if isinstance(current, BatchItem):
            if open_ != current.expanded:
                self._expand_batch(current, open_)
            return
        e = self._item_of(current.job) if isinstance(current, StepItem) else current
        if not isinstance(e, JobItem):
            return
        if not open_ and current is e and not e.expanded and e.job.batch_id:
            # ← on a collapsed command of a batch: collapse the batch
            node = self._node_of(e.job.batch_id)
            if node is not None:
                self._expand_batch(node, False)
            return
        if open_ and not e.expanded and e.job.steps:
            e.expanded = True
            e.add_class("expanded")
            self._show_steps(e)
        elif not open_ and (e.expanded or current is not e):
            self._collapse(e)
        e.update_view(self.jobs.position(e.job))

    def _collapse(self, e: JobItem) -> None:
        items = self.query_one("#list", JobList)
        lines = self._step_lines(e)
        highlighted = items.highlighted_child
        if highlighted in lines:
            highlighted = e
        e.expanded = False
        e.remove_class("expanded")
        for x in lines:
            x.remove()
        self._rehighlight(highlighted)

    def _item_of(self, t: Job) -> JobItem | None:
        for e in self.query_one("#list", JobList).query(JobItem):
            if e.job is t:
                return e
        return None

    def _select(self, t: Job) -> None:
        """Highlight the job; if it is in a collapsed batch, the batch node."""
        items = self.query_one("#list", JobList)
        target: ListItem | None = self._item_of(t)
        node = self._node_of(t.batch_id)
        if node is not None and not node.expanded:
            target = node
        if target is not None and target in items._nodes:
            items.index = items._nodes.index(target)
        self._choose(t)

    def _choose(self, t: Job | None, step: Step | None = None) -> None:
        if t is self.selection and step is self.step_seen:
            return
        self.selection, self.step_seen = t, step
        self._describe(t)
        log = self.query_one("#log", RichLog)
        log.clear()
        log.auto_scroll = True   # other job: start again from the end
        self._lines_seen = 0
        if t is not None:
            self._ends_written.discard(self._end_key())   # write the end line again
            if t.previous:
                load_log(t)
                load_calls(t)
        if t is not None:
            log.write(Text(f"$ {t.command}", style="bold"))
            if step is not None:
                log.write(Text("  " + _("step: {label}").format(
                                   label="  " * step.level + step.label),
                               style=f"bold {palette(self)['accent']}"))
            if t.log is not None:
                log.write(Text("  " + _("log: {path}  (F8: read and select, F9: copy)")
                               .format(path=t.log), style="dim"))
            if step is not None and step.line is None:
                log.write(Text("  " + (_("step not started yet") if step.planned
                                         else _("step skipped")), style="dim"))
            first_line = step.line if step is not None and step.line is not None else 0
            latest = (step.end_line if step is not None and step.end_line is not None
                        else t.n_lines)
            start = max(first_line, latest - RESUME_LINES, t.truncated_items)
            if start > first_line and (step is None or step.line is not None):
                log.write(Text(_("… {count} lines above: see {path}")
                               .format(count=start - first_line, path=t.log),
                               style="dim"))
            self._lines_seen = start

    @staticmethod
    def _follow_if_at_bottom(log: RichLog) -> None:
        """RichLog scrolls down at each line written: follow the end only if already
        there, so that one can read higher up (PgUp, wheel) while a job writes."""
        log.auto_scroll = log.is_vertical_scroll_end

    def _end_key(self) -> tuple:
        return (self.selection.id if self.selection else None, id(self.step_seen))

    def _update_logs(self) -> None:
        t, step = self.selection, self.step_seen
        if step is not None and step.line is not None and self._step_without_line:
            self.step_seen = None              # the planned step started: log redone
            self._choose(t, step)
        self._step_without_line = step is not None and step.line is None
        if t is not None:
            log = self.query_one("#log", RichLog)
            self._follow_if_at_bottom(log)
            last = t.n_lines
            if step is not None and step.line is None:
                last = self._lines_seen        # planned: nothing (it starts: choose it again)
            elif step is not None and step.end_line is not None:
                last = min(last, step.end_line)
            for n in range(self._lines_seen, last):
                line = self._timestamped_line(t, n)
                if line is not None:
                    log.write(line)
            self._lines_seen = max(self._lines_seen, last)
            p = palette(self)
            color = {DONE: p["ok"], FAILED: p["error"]}
            if step is not None:
                if step.ended is not None and step.start is not None \
                        and self._end_key() not in self._ends_written:
                    self._ends_written.add(self._end_key())
                    log.write(Text(_("── step {state} in {duration}").format(
                                       state=STATES.get(step.state, step.state),
                                       duration=duration(step.duration()))
                                   + (f" · {step.detail}" if step.detail else ""),
                                   style=color.get(step.state, p["attention"])))
            elif t.state in (DONE, FAILED, STOPPED) and t.code is not None \
                    and self._end_key() not in self._ends_written:
                self._ends_written.add(self._end_key())
                log.write(Text(_("── {state} (code {code}) in {duration}").format(
                                   state=STATES[t.state], code=t.code,
                                   duration=duration(t.duration())),
                               style=color.get(t.state, p["attention"])))
        lines = self.llama.lines
        if self._llama_seen > len(lines):    # buffer truncated
            self._llama_seen = 0
        if len(lines) > self._llama_seen:
            log = self.query_one("#log-llama", RichLog)
            self._follow_if_at_bottom(log)
            for line in lines[self._llama_seen:]:
                log.write(Text.from_ansi(line))
            self._llama_seen = len(lines)

    def _timestamped_line(self, t: Job, n: int) -> Text | None:
        """Line n (absolute number) of the log preceded by its time and the time elapsed
        since the previous line (the real duration of the step it announces), when the
        times are known. None: line cut."""
        raw_text = t.line(n)
        if raw_text is None:
            return None
        line = Text.from_ansi(raw_text)
        when = t.time_of_day(n)
        if when is None:
            return line
        before = t.time_of_day(n - 1) if n > 0 else None
        before = before if before is not None else (t.start or when)
        gap = when - before
        p = palette(self)
        head = Text(time.strftime("%H:%M:%S", time.localtime(when)), style="dim")
        head.append(f" {'+' + duration(gap) if gap >= 2 else '':>12} ",
                    style=p["attention"] if gap >= 60 else "dim")
        return head + line

    def _update_state(self) -> None:
        l = self.llama
        p = palette(self)
        colors = {llamaswap.READY: p["ok"], llamaswap.EXTERNAL: p["info"],
                    llamaswap.STARTING: p["attention"], llamaswap.STOPPED: p["error"],
                    llamaswap.CRASHED: f"bold {p['error']}"}
        t = Text()
        t.append("llama-swap ", style="bold")
        t.append(f"● {l.state}", style=colors.get(l.state, ""))
        m = l.loaded_model()
        t.append("   " + _("model") + " ", style="bold")
        if m:
            name, state = m
            t.append(name, style=f"bold {p['accent']}")
            if state != "ready":
                t.append(f" ({state})", style=p["attention"])
        else:
            t.append(_("none"), style="dim")
        # Job count and remaining duration: in the list title, visible in both layouts;
        # this line is too narrow in "table".
        self.query_one("#state", Static).update(t)

    def _queue_duration(self) -> str:
        """Estimated remaining time of the queue (benchlib/estimation.py, median of
        comparable past runs). Recomputed at most once per 30 s, and as soon as the number
        of active jobs changes; an estimation error must never hinder the dashboard."""
        try:
            active_items = [(x.command, x.start if x.state == RUNNING else None)
                      for x in self.jobs.items if x.state in (RUNNING, WAITING)]
            if not active_items:
                return ""
            cache = getattr(self, "_duration_cache", None)
            now = time.time()
            if cache and cache[0] == len(active_items) and now - cache[1] < 30:
                return cache[2]
            from benchlib import estimation
            value = estimation.text(estimation.rest(active_items))
            self._duration_cache = (len(active_items), now, value)
            return value
        except Exception:  # noqa: BLE001
            return ""

    def _update_progress(self) -> None:
        panel = self.query_one("#progress", Static)
        t = self.selection
        if t is None:
            panel.border_title = _("Progress")
            panel.update(Text(_("Type a command at the bottom left, Enter to run it."),
                              style="dim"))
            return
        panel.border_title = _("Progress") + f" · {STATES[t.state]}"
        s = t.tracking
        if s is None or not s.total:
            info = Text(f"{STATES[t.state]}", style="bold")
            if t.duration() is not None:
                info.append(f" · {duration(t.duration())}")
            if t.state == RUNNING:
                info.append(" · " + _("no progress announced by this command"), style="dim")
            panel.update(info)
            return
        width = max(10, panel.content_size.width)
        full = round(width * min(1.0, s.finished / s.total))
        p = palette(self)
        bar = Text("━" * full, style=p["ok"] if s.finished >= s.total else f"bold {p['info']}")
        bar.append("━" * (width - full), style=p["empty"])
        line = Text(s.progress_state(), style="bold")
        line.append("   " + _("elapsed {duration}").format(
            duration=duration(s.elapsed() if t.state == RUNNING else t.duration())))
        if t.state == RUNNING and s.finished < s.total:
            rest = s.remaining()
            line.append("   " + (_("left ~ {duration}").format(duration=duration(rest))
                                  if rest is not None else _("left –")), style=p["info"])
            if s.label:
                line.append(f"   │ {s.label} ({duration(time.monotonic() - s.step_start)})",
                             style="dim")
        panel.update(Text("\n").join([bar, line]))

    def _every_second(self) -> None:
        try:
            self._every_second_unguarded()
        except NoMatches:
            if not self._tearing_down():
                raise

    def _every_second_unguarded(self) -> None:
        state = self.hardware.state
        gpu, mem = state.get("gpu") or {}, state.get("mem") or {}
        g = lambda i: self.query_one(i, Chart)  # noqa: E731
        load, temp, watts = gpu.get("load"), gpu.get("temp"), gpu.get("watts")
        g("#g-gpu").push(load, " · ".join(x for x in (
            f"{load:.0f} %" if load is not None else "–", heat(temp, 80, 87),
            f"{watts:.0f} W" if watts is not None else "") if x))
        vram, vram_tot = gpu.get("vram_mb"), gpu.get("vram_total_mb")
        g("#g-vram").push(vram, f"{_gb(vram)}/{_gb(vram_tot)} GB", vram_tot)
        if mem:
            model = state.get("model_mb") or 0
            total_sum = mem["ram_mb"] + (model if model >= 100 else 0)
            # The model mapped in memory is counted in the total, without detail.
            legend = f"{_gb(total_sum)}/{_gb(mem['ram_total_mb'])} GB"
            if mem["swap_mb"] > 100:
                legend += f" · swap {_gb(mem['swap_mb'])}"
            g("#g-ram").push(total_sum, legend, mem["ram_total_mb"])
        else:
            g("#g-ram").push(None, "–")
        cpu, cpu_watts = state.get("cpu"), state.get("cpu_watts")
        g("#g-cpu").push(cpu, " · ".join(x for x in (
            f"{cpu:.0f} %" if cpu is not None else "–", heat(state.get("cpu_temp"), 80, 90),
            f"{cpu_watts:.0f} W" if cpu_watts is not None else "") if x))
        disks = state.get("disks") or []
        measures = [v for d in disks for v in (d["read"], d["write"]) if v is not None]
        total = sum(measures) if measures else None
        width = max([4] + [len(d["name"]) for d in disks])
        lines = []
        for d in disks:
            line = Text(f"{d['name']:<{width}} ", style="bold")
            line.append(f"R {rate(d['read']):<9}", style=None if d["read"] else "dim")
            line.append(f"W {rate(d['write'])}", style=None if d["write"] else "dim")
            lines.append(line)
        g("#g-disks").push(total, rate(total), lines=lines)
        # Tokens/s: tokens received during the last second, all jobs together.
        total = 0
        for t in self.jobs.items:
            if t.stream.measured is not None:   # text sent whole: its arrival is no speed
                self._n_stream[t.id] = 0
                continue
            n = t.stream.n
            before = self._n_stream.get(t.id, 0)
            total += n - before if n >= before else n      # new call: counter reset to 0
            self._n_stream[t.id] = n
        g("#g-tok").push(float(total), f"{total} tok/s")

    # --- events -----------------------------------------------------------------
    def _after_add(self, t: Job) -> None:
        self._update_list()
        if not self.jobs.running():   # otherwise stay on what is running
            self._select(t)

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if isinstance(event.item, BatchItem):
            self._choose(event.item.representative())
        elif isinstance(event.item, JobItem):
            self._choose(event.item.job)
        elif isinstance(event.item, StepItem):
            self._choose(event.item.job, event.item.step)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Click on a batch or a job: expands or collapses its commands or its steps."""
        if isinstance(event.item, BatchItem):
            self._expand_batch(event.item, not event.item.expanded)
        elif isinstance(event.item, JobItem) and event.item.job.steps:
            self.action_expand(not event.item.expanded)

    def _current_item(self) -> JobItem | None:
        """The highlighted job, or the one of the highlighted step."""
        items = self.query_one("#list", JobList)
        e = items.highlighted_child
        if isinstance(e, StepItem):
            return self._item_of(e.job)
        return e if isinstance(e, JobItem) else None

    # --- actions --------------------------------------------------------------------
    def action_switch_focus(self) -> None:
        """F1: the keyboard passes from the terminal to the job list, and back."""
        terminal = self.query_one("#terminal", Terminal)
        if terminal.has_focus:
            if self.query_one("#screen-grid").has_class("full"):
                self.action_fullscreen()   # the list is hidden: leave fullscreen
            self.query_one("#list", JobList).focus()
        else:
            terminal.focus()

    def action_fullscreen(self) -> None:
        """F10 (or Shift+F1): the terminal fullscreen, and back to the layout."""
        term_screen = self.query_one("#screen-grid")
        full = not term_screen.has_class("full")
        term_screen.set_class(full, "full")
        frame = self.query_one("#terminal-frame")
        frame.border_title = (_("Terminal — fullscreen (F10 to go back)") if full
                              else _("Terminal (F1)"))
        if full:
            self.query_one("#terminal", Terminal).focus()

    def _place_terminal(self) -> None:
        """The terminal in the order of the grid: under the jobs ("columns": at the bottom
        of the left column; "table": as a strip under the list)."""
        term_screen = self.query_one("#screen-grid")
        frame = self.query_one("#terminal-frame")
        if self.layout_name == "table":
            term_screen.move_child(frame, after=self.query_one("#left"))
        else:
            term_screen.move_child(frame, after=self.query_one("#outputs"))

    def on_terminal_finished(self, event: Terminal.Finished) -> None:
        """The shell ended (exit): start another one."""
        self.notify(_("Terminal session ended: new session."), timeout=4)
        self.set_timer(0.5, self.query_one("#terminal", Terminal).connect)

    def action_edit(self) -> None:
        e = self._current_item()
        if e is None:
            return
        # Enter on a job: its command, ready to be submitted again, in the terminal
        # (nothing is run before Enter in the terminal).
        terminal = self.query_one("#terminal", Terminal)
        terminal.type_text("tools/submit.py " + shlex.quote(e.job.command))
        terminal.focus()

    def action_stop(self) -> None:
        items = self.query_one("#list", JobList)
        if isinstance(items.highlighted_child, BatchItem):
            # The whole batch: the running command (the rest cancels itself) and the
            # waiting ones.
            active_items = [t for t in items.highlighted_child.members() if t.active]
            for t in sorted(active_items, key=lambda t: t.state != RUNNING):
                self.jobs.stop(t)
            if active_items:
                self.notify(_("Batch stop requested ({count} command(s)).")
                            .format(count=len(active_items)), timeout=4)
            return
        e = self._current_item()
        if e is None or not e.job.active:
            return
        self.jobs.stop(e.job)
        self.notify(_("Stop requested (Ctrl+C, then firmer if needed).")
                    if e.job.state == RUNNING else _("Removed from the queue."), timeout=4)

    def action_remove(self) -> None:
        items = self.query_one("#list", JobList)
        if isinstance(items.highlighted_child, BatchItem):
            node = items.highlighted_child
            members = node.members()
            if any(t.active for t in members):
                self.notify(_("Batch running: stop it first (x)."), severity="warning",
                            timeout=4)
                return
            self._remove_lines(set(map(id, members)))
            return
        e = self._current_item()
        if e is None:
            return
        if e.job.active:
            self.notify(_("Stop this job first (x)."), severity="warning", timeout=4)
            return
        self._remove_lines({id(e.job)})

    def action_clear(self) -> None:
        """Remove from the list all finished jobs; running or waiting ones stay."""
        removed_items = set(map(id, [t for t in self.jobs.items
                               if not t.active and not to_resume(t)]))
        if not removed_items:
            self.notify(_("No finished job to remove."), timeout=3)
            return
        self._remove_lines(removed_items)
        self.notify(_("{count} finished job(s) removed from the list (logs kept in "
                      ".dashboard/jobs/).").format(count=len(removed_items)), timeout=5)

    def _remove_lines(self, removed_items: set[int]) -> None:
        """Remove these jobs (Python ids) from the list and from the next session, with
        their steps, and the batch nodes left empty."""
        self.jobs.remove([t for t in self.jobs.items if id(t) in removed_items])
        self._drop_lines(removed_items)

    def _drop_lines(self, removed_items: set[int]) -> None:
        """Take the lines of these jobs (Python ids) off the display."""
        items = self.query_one("#list", JobList)
        for e in items.query(ListItem):
            if isinstance(e, (JobItem, StepItem)) and id(e.job) in removed_items:
                e.remove()
            elif isinstance(e, BatchItem) and not e.members():
                e.remove()
        for n in items.query(BatchItem):   # "last-member": the margin under the batch
            remaining = [m for m in self._members(n) if id(m.job) not in removed_items]
            if remaining:
                remaining[-1].add_class("last-member")
        if self.selection is not None and id(self.selection) in removed_items:
            self._choose(None)
            if self.jobs.items:
                self.call_after_refresh(self._select, self.jobs.items[-1])

    def _active_log(self) -> Path | None:
        """The log file shown: llama-swap on its tab, otherwise the job."""
        if self.query_one(TabbedContent).active == "llama":
            path = self.llama.log
        else:
            path = self.selection.log if self.selection else None
        if path is None or not path.exists():
            self.notify(_("No log on disk for this tab (llama-swap started elsewhere, "
                          "or job not started yet)."), severity="warning")
            return None
        return path

    def action_read(self) -> None:
        """The log in less: the terminal becomes normal again, the mouse selects."""
        path = self._active_log()
        if path is None:
            return
        with self.suspend():
            # less prompt (at the bottom): remind how to come back. No ": . ? %" in the
            # text, special characters of less prompts.
            subprocess.run(["less", "-R", "+G",
                            _("-Ps  q to go back to the dashboard   /word to search   "
                              "arrows or wheel to scroll "), str(path)])

    def action_copy(self) -> None:
        """The whole log in the clipboard (xclip, xsel or wl-copy)."""
        path = self._active_log()
        if path is None:
            return
        text = path.read_text(encoding="utf-8", errors="replace")
        for tool in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"],
                      ["wl-copy"]):
            if shutil.which(tool[0]):
                # These tools stay alive to serve the clipboard: do not wait.
                proc = subprocess.Popen(tool, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, start_new_session=True)
                proc.stdin.write(text.encode("utf-8"))
                proc.stdin.close()
                self.notify(_("Log copied ({count} lines).")
                            .format(count=count(len(text.splitlines()))), timeout=4)
                return
        self.notify(_("No clipboard tool: sudo apt install xclip "
                      "(meanwhile, F8 to read and select in less)."),
                    severity="warning", timeout=8)

    def action_theme(self, direction: int) -> None:
        names = sorted(self.available_themes)
        i = names.index(self.theme) if self.theme in names else 0
        self.theme = names[(i + direction) % len(names)]

    def _theme_change(self, theme) -> None:
        if self._theme_initial is not None:
            initial, self._theme_initial = self._theme_initial, None
            if theme.name == initial:
                return
        names = sorted(self.available_themes)
        rank = names.index(theme.name) + 1 if theme.name in names else 0
        self.notify(_("Theme {name} ({rank}/{total}) · F4 next, Shift+F4 previous")
                    .format(name=theme.name, rank=rank, total=len(names)), timeout=3)
        try:
            self.theme_file.write_text(theme.name + "\n")
        except OSError:
            pass

    def _describe(self, t: Job | None) -> None:
        """Fill the Description tab for the chosen job; an error reading the tasks must
        never hinder the dashboard."""
        text = Text()
        if t is None:
            text.append(_("No job selected."), style="dim")
        else:
            text.append(t.command + "\n", style="bold")
            try:
                from benchlib import description
                for section_title, lines in description.describe(t.command):
                    text.append(f"\n{section_title}\n", style=f"bold {palette(self)['accent']}")
                    for line in lines:
                        text.append(line + "\n", style="dim" if line.startswith("  ") else None)
            except Exception as exc:  # noqa: BLE001
                text.append("\n" + _("Description unavailable: {error}").format(error=exc),
                            style="dim")
        try:
            self.query_one("#description-text", Static).update(text)
            self.query_one("#description-scroll", VerticalScroll).scroll_home(animate=False)
        except Exception:  # noqa: BLE001
            pass

    def action_tab(self, name: str) -> None:
        tabs = self.query_one(TabbedContent)
        if name == "model" and tabs.active == "model":
            self.query_one("#stream", StreamView).scroll(None)   # F5 on F5: back to live
        tabs.active = name

    def _targeted_jobs(self) -> list[Job]:
        """The highlighted job; for a batch node, its commands."""
        items = self.query_one("#list", JobList)
        if isinstance(items.highlighted_child, BatchItem):
            return items.highlighted_child.members()
        e = self._current_item()
        return [e.job] if e is not None else []

    def action_pause(self) -> None:
        """p: the tool finishes its current task then stops; r will resume the rest."""
        for t in self._targeted_jobs():
            if t.state == RUNNING:
                if t.pause_requested:
                    self.notify(_("Pause already requested."), timeout=3)
                elif self.jobs.pause(t):
                    self.notify(_("Pause requested: ends after the current task, then r to "
                                  "resume. (bench.py and evaluate.py handle it; another "
                                  "command will run to the end.)"), timeout=7)
                return
        self.notify(_("No running job here."), severity="warning", timeout=3)

    def action_resume(self) -> None:
        for t in self._targeted_jobs():
            if resumable(t):
                r = self.jobs.resume(t)
                if r is not None:
                    self.notify(_("Resuming: {command}").format(command=r.command), timeout=6)
                    self._after_add(r)
                return
        self.notify(_("Nothing to resume here (r resumes a paused job, or a stopped bench "
                      "run)."),
                    severity="warning", timeout=4)

    def action_call(self, direction: int) -> None:
        """[ and ]: previous or next call in "Model output"."""
        self.query_one(TabbedContent).active = "model"
        self.query_one("#stream", StreamView).change_call(direction)

    def action_page(self, direction: int) -> None:
        active = self.query_one(TabbedContent).active
        if active == "model":
            zone = self.query_one("#stream", StreamView)
            zone.scroll(direction * max(1, zone._height() - 2))
        elif active == "description":
            zone = self.query_one("#description-scroll", VerticalScroll)
            (zone.scroll_page_down if direction > 0 else zone.scroll_page_up)(animate=False)
        else:
            log = self.query_one("#log" if active == "job-log" else "#log-llama", RichLog)
            (log.scroll_page_down if direction > 0 else log.scroll_page_up)(animate=False)

    def action_llamaswap(self) -> None:
        if self.llama.state == llamaswap.EXTERNAL:
            self.notify(_("llama-swap was started elsewhere: stop it in its terminal, "
                          "the dashboard will start its own."), severity="warning",
                        timeout=8)
            return
        if any(t.gpu and t.state == RUNNING for t in self.jobs.items):
            self.notify(_("A job uses the GPU: stop it first."), severity="warning")
            return
        self.notify(_("Restarting llama-swap…"), timeout=3)
        self.run_worker(self.llama.restart, thread=True, exclusive=True, group="llama")

    def action_unload(self) -> None:
        if any(t.gpu and t.state == RUNNING for t in self.jobs.items):
            self.notify(_("A job uses the GPU: stop it first."), severity="warning")
            return
        if self.llama.loaded_model() is None:
            self.notify(_("No model loaded."), timeout=3)
            return
        self.run_worker(self.llama.unload, thread=True, group="llama")

    def action_quit_app(self) -> None:
        if self.reading:           # nothing to stop: the jobs belong to the other dashboard
            self.hardware.stop()
            self.exit()
            return
        active_items = [t for t in self.jobs.items if t.active]
        now = time.monotonic()
        if active_items and now - self._quit_before > 5:
            self._quit_before = now
            self.notify(_("{count} job(s) running or waiting: Ctrl+Q once more to stop "
                          "everything and quit (the waiting queue is kept for the next "
                          "session).").format(count=len(active_items)),
                        severity="warning", timeout=5)
            return
        retained = self.jobs.freeze_queue()
        self.notify(_("Stopping the jobs and llama-swap…")
                    + (" " + _("{count} waiting job(s) kept.").format(count=retained)
                       if retained else ""), timeout=30)

        def close() -> None:
            self.jobs.stop_all()
            self.llama.close()
            self.hardware.stop()
            self.call_from_thread(self.exit)

        self.run_worker(close, thread=True, group="quit")

    def clean(self) -> None:
        """After exit, whatever it is (Ctrl+Q, crash, terminal closed): leave nothing
        running behind. The waiting queue is frozen first: it stays in
        .dashboard/queue.json for the next session."""
        if self.reading:           # neither the jobs nor llama-swap belong to this dashboard
            self.hardware.stop()
            return
        self.jobs.freeze_queue()
        for t in self.jobs.items:
            if t.state == RUNNING:
                self.jobs.stop(t)
        self.llama.close()
        self.hardware.stop()
        pid = self.jobs.folder / "dashboard.pid"
        if pid.exists() and pid.read_text().strip() == str(os.getpid()):
            pid.unlink()


def _other_dashboard() -> int | None:
    """Process number of a dashboard already open on this folder, otherwise None.
    Two dashboards would each run the queue on the same graphics card: the second opens
    read-only."""
    try:
        pid = int((FOLDER / "dashboard.pid").read_text().strip())
        line = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
    except (OSError, ValueError):
        return None
    return pid if pid != os.getpid() and "dashboard" in line else None


if __name__ == "__main__":
    # A dashboard already open drives the queue: this one opens read-only.
    app = Dashboard(reading=_other_dashboard() or 0)
    try:
        app.run()
    finally:
        app.clean()
