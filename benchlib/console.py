"""Progress of long scripts: bar, time left, hardware, live model output.

    with ProgressReporter(total=36, unit="tasks", model="qwen35-9b") as prog:
        if not prog.load(base_url, model):         # step "loading the model"
            return 1
        for ...:
            prog.step("[1/3] front-js-format")     # what is running right now
            client.chat(..., received_text=prog.receiver)  # model output into the stream area
            prog.write("result line")              # shown above, and stays
            prog.advance()

With `rich` and a terminal, from top to bottom: the scrolling results, the stream area
(end of the current answer, reasoning in grey, tokens/s), the bar, the hardware state
(sampled every second; yellow above 85 % usage, red above 95 %).
Otherwise (output to a pipe or a file, `rich` missing, or BENCH_DISPLAY=simple): the
result lines alone, with no stream (single-block call), and a summary.

Started by the dashboard (dashboard.py), the script receives BENCH_EVENTS=<file
descriptor number>: progress and model output go there as JSON lines (see `Events`),
standard output remaining that of the result lines.

Time left = average duration of the finished steps x remaining steps, minus the time
already spent on the current step. Loading the model is not part of the average.
"""
from __future__ import annotations

import json
import os
import sys
import time

from benchlib import client
from benchlib.display import duration, count, pct
from benchlib.i18n import _
from benchlib.metrics import Hardware

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.progress import BarColumn, Progress, ProgressColumn
    from rich.text import Text
except ImportError:  # rich is optional
    Progress = None

STREAM_LINES = 8          # height of the model output area
MIN_SPEED_S = 0.2         # shorter than this, the text came in one go: no speed to measure
STREAM_KEEP = 4000        # characters kept for the area (the end of the answer)


def interactive() -> bool:
    return (Progress is not None and sys.stdout.isatty()
            and os.environ.get("TERM") != "dumb"
            and os.environ.get("BENCH_DISPLAY") != "simple")


class Stream:
    """What the model is writing right now, for the display area."""

    def __init__(self, keep_chars: int = STREAM_KEEP):
        self.keep_chars = keep_chars   # characters kept: only the end, or the whole call (dashboard)
        self.caption = ""
        self.chunks: list[tuple[str, str]] = []   # (kind, text), consecutive kinds merged
        self.n = 0
        self.start = self.first = self.last = None
        # Text sent whole after the call: the tool's own figures replace what is counted on
        # arrival (tokens; seconds, or None). tokens 0: not a model's text, no figure shown.
        self.measured: tuple[int, float | None] | None = None
        self.visible = False
        # Dashboard: the call is kept with the others once finished.
        self.done = False
        self.time_of_day: float | None = None      # start of the call (time.time)
        self.step = None                     # dashboard step open at its start

    def new_call(self, caption: str, measured: tuple[int, float | None] | None = None) -> None:
        self.caption, self.chunks, self.n, self.measured = caption, [], 0, measured
        self.start, self.first, self.last = time.monotonic(), None, None
        self.visible = True

    def add(self, kind: str, text: str) -> None:
        text = text.replace("\r", "")   # a carriage return would break the area
        now = time.monotonic()
        self.first = self.first or now
        self.last = now
        self.n += 1   # llama-server sends one token per chunk
        chunks = list(self.chunks)
        if chunks and chunks[-1][0] == kind:
            chunks[-1] = (kind, chunks[-1][1] + text)
        else:
            chunks.append((kind, text))
        surplus = sum(len(m) for _kind, m in chunks) - self.keep_chars
        while surplus > 0 and chunks:
            g, m = chunks[0]
            if len(m) <= surplus:
                chunks.pop(0)
                surplus -= len(m)
            else:
                chunks[0] = (g, m[surplus:])
                surplus = 0
        self.chunks = chunks   # replaced as a whole: safe to read from the display

    def speed(self) -> float | None:
        if self.measured:
            tokens, seconds = self.measured
            return tokens / seconds if tokens and seconds else None
        if self.n < 2 or self.first is None or self.last - self.first < MIN_SPEED_S:
            return None
        return (self.n - 1) / (self.last - self.first)

    def header(self) -> str:
        pieces = [self.caption] if self.caption else []
        if self.first is None and self.start is not None and not self.done:
            pieces.append(_("reading the prompt… {duration}").format(duration=duration(time.monotonic() - self.start)))
        elif self.measured is None or self.measured[0]:
            n = self.measured[0] if self.measured else self.n
            pieces.append(_("{count} tokens").format(count=count(n)))
            v = self.speed()
            if v:
                pieces.append(_("{speed} tok/s").format(speed=count(v)))
        return " · ".join(pieces)


class ProgressState:
    """Progress state and estimates; shared by ProgressReporter and the dashboard."""

    def __init__(self, total: int, unit: str = "steps", model: str = ""):
        self.total, self.unit, self.model = total, unit, model
        self.finished = 0
        self.label = ""
        self.start = self.measure_start = self.step_start = self.last_end = time.monotonic()

    def mark_step(self, label: str) -> None:
        self.label = label
        self.step_start = time.monotonic()

    def mark_progress(self, finished: int) -> None:
        self.finished = finished
        self.last_end = self.step_start = time.monotonic()

    def start_measure(self) -> None:
        """After the model is loaded: the average over steps starts again from now."""
        self.label = ""
        self.measure_start = self.step_start = self.last_end = time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self.start

    def remaining(self) -> float | None:
        if not self.finished:
            return None
        average = (self.last_end - self.measure_start) / self.finished
        running = time.monotonic() - self.step_start
        return max(0.0, average * (self.total - self.finished) - running)

    def progress_state(self) -> str:
        return f"{pct(self.finished, self.total)} ({count(self.finished)}/{count(self.total)} {_(self.unit)})"


class Events:
    """Channel to the dashboard: one JSON line per event, on the descriptor given by
    BENCH_EVENTS. Events (key "t"): start (total, unit, model), step (label, level),
    step_end (state, detail, level), advance (done), measure (after loading), call
    (title), stream (kind, text), end. One write() per line: atomic below 4 KB (pipe).

    planned_steps (list of {label, level}) announces the steps to come.
    Steps (the dashboard's substeps): "step" opens a step at the given level (0 by
    default) and closes, as successful, the open steps of the same or a lower level;
    "step_end" closes the innermost open step (or the one at the given level) with its
    state, done or failed, and a short detail ("3/4 checks"). When the job ends, the
    steps still open take its state."""

    def __init__(self):
        value = os.environ.get("BENCH_EVENTS", "")
        self.fd = int(value) if value.isdigit() else None
        # BENCH_LEVEL: offset of the step levels, for a tool started by a script that
        # announces its own steps (tools/step.py): the tool's steps go below them.
        base = os.environ.get("BENCH_LEVEL", "")
        self.base = int(base) if base.isdigit() else 0

    @property
    def active(self) -> bool:
        return self.fd is not None

    def send(self, t: str, **fields) -> None:
        if self.fd is None:
            return
        # step_end without a level closes the innermost step: nothing to offset.
        if t == "step" or (t == "step_end" and "level" in fields):
            fields["level"] = self.base + int(fields.get("level") or 0)
        line = json.dumps({"t": t, **fields}, ensure_ascii=False) + "\n"
        try:
            os.write(self.fd, line.encode())
        except OSError:   # dashboard closed: carry on without it
            self.fd = None


def pause_requested() -> bool:
    """The dashboard asks to stop cleanly after the current task (key p): it creates the
    file named by BENCH_STOP. The tool stops when it can and announces its resume
    command (ProgressReporter.pause)."""
    path = os.environ.get("BENCH_STOP")
    return bool(path) and os.path.exists(path)


class ProgressReporter(ProgressState):
    def __init__(self, total: int, unit: str = "steps", *, model: str = "",
                 hardware: bool = True):
        super().__init__(total, unit, model)
        self.with_hardware = hardware
        self._hardware: Hardware | None = None
        self.stream = Stream()
        self._rich: Progress | None = None
        self._events = Events()
        self._opened: list[int] = []   # levels of the open steps (for load())

    # --- API ---------------------------------------------------------------------
    def step(self, label: str, level: int = 0) -> None:
        """New step (substep in the dashboard); the progress shows those of level 0."""
        if level == 0:
            self.mark_step(label)
        self._opened = [n for n in self._opened if n < level] + [level]
        self._events.send("step", label=label, level=level)

    @staticmethod
    def pause_requested() -> bool:
        return pause_requested()

    def pause(self, resume_cmd: str) -> None:
        """Stop cleanly: `resume_cmd` is the (shell) command that resumes the rest; the
        dashboard marks the job "paused" and restarts it with r."""
        self.write(f"paused at the dashboard's request; to resume: {resume_cmd}")
        self._events.send("resume", command=resume_cmd)

    def plan_steps(self, steps: list[tuple[str, int]]) -> None:
        """Steps to come (label, level), shown as waiting in the dashboard; a step started
        later with the same label and level takes their place."""
        self._events.send("planned_steps", list=[
            {"label": l, "level": self._events.base + n} for l, n in steps])

    def finish_step(self, successful: bool = True, detail: str = "",
                    level: int | None = None) -> None:
        """Result of the innermost open step (or of the one at the given level)."""
        fields = {"state": "done" if successful else "failed", "detail": detail}
        if level is not None:
            fields["level"] = level
            self._opened = [n for n in self._opened if n < level]
        else:
            self._opened = self._opened[:-1]
        self._events.send("step_end", **fields)

    def advance(self, n: int = 1) -> None:
        self.mark_progress(self.finished + n)
        self._events.send("advance", done=self.finished)
        if self._rich is not None:
            self._rich.update(self._task, completed=self.finished)

    def write(self, text: str = "", *, error: bool = False) -> None:
        if self._rich is not None:
            # Writing next to the bar (print, stderr) would break it: go through rich.
            self._rich.console.print(text, style="red" if error else None,
                                     markup=False, highlight=False)
        else:
            print(text, file=sys.stderr if error else sys.stdout, flush=True)

    @property
    def receiver(self):
        """To pass to client.chat(received_text=...); None if nobody is watching (single-block call)."""
        return self.receive if self._rich is not None or self._events.active else None

    def receive(self, kind: str, text: str) -> None:
        """kind "call": a new call begins (text = its title);
        "reasoning" / "answer": a chunk of the model output."""
        if kind == "call":
            self.stream.new_call(text)
            self._events.send("call", title=text)
        else:
            self.stream.add(kind, text)
            self._events.send("stream", kind=kind, text=text)

    def load(self, base_url: str, model: str) -> bool:
        """A step of its own, before the first task: has llama-swap load the model, outside
        the measure of the first task and of the time-left estimate."""
        # Substep of the open step (a tool with several phases: "plan 1" -> loading, then
        # the reads); at level 0 if there is none (bench.py, before the tasks).
        level = self._opened[-1] + 1 if self._opened else 0
        loading = _("loading {model}").format(model=model)
        self.step(loading, level)
        if level:   # the progress only follows level 0: the label anyway
            self.mark_step(loading)
        timing, already, error = client.load(base_url, model)
        if error:
            self.write(_("cannot load {model}: {error}").format(model=model, error=error),
                       error=True)
            self.finish_step(False, _("impossible"))
            return False
        self.write(_("{model} already loaded").format(model=model) if already
                   else "{} loaded in {}".format(model, duration(timing)))
        self.finish_step(True, _("already loaded") if already
                         else _("loaded in {duration}").format(duration=duration(timing)))
        self.start_measure()
        self._events.send("measure")
        return True

    def __enter__(self) -> "ProgressReporter":
        self._events.send("start", total=self.total, unit=self.unit, model=self.model)
        if interactive():
            if self.with_hardware:
                self._hardware = Hardware().begin()
            self._rich = _Bar(BarColumn(bar_width=30), _Column(self), prog=self,
                                console=Console(), refresh_per_second=4)
            self._task = self._rich.add_task("", total=self.total)
            self._rich.start()
        return self

    def __exit__(self, *exc) -> None:
        self._events.send("end")
        if self._rich is not None:
            self.stream.visible = False   # do not leave the last answer on screen
            self._rich.refresh()
            self._rich.stop()           # the final bar stays displayed
            self._rich = None
            if self._hardware is not None:
                self._hardware.stop()
        else:
            print(f"{'interrupted' if exc[0] else 'finished'}: {self.progress_state()} "
                  f"in {duration(self.elapsed())}", flush=True)


# --- rendering (rich) ----------------------------------------------------------------

def _level(part: float | None, total: float | None) -> str | None:
    if not part or not total:
        return None
    return "bold red" if part / total >= 0.95 else "yellow" if part / total >= 0.85 else None


def _go(mb: float) -> str:
    return count(mb / 1024, 1)


def hardware_line(state: dict) -> Text | None:
    """"GPU 97 %  VRAM 5.8/8.0 GB  62 °C  120 W   CPU 12 %   RAM 2.0 + model 10.5 = 12.5/15.5 GB"."""
    if not state:
        return None
    t = Text(style="dim")
    gpu = state.get("gpu")
    if gpu:
        if gpu["load"] is not None:
            t.append(f"GPU {gpu['charge']:.0f} %  ")
        if gpu["vram_mb"] is not None:
            t.append(f"VRAM {_go(gpu['vram_mb'])}/{_go(gpu['vram_total_mb'])} GB",
                     style=_level(gpu["vram_mb"], gpu["vram_total_mb"]))
        if gpu["temp"] is not None:
            t.append(f"  {gpu['temp']:.0f} °C",
                     style="bold red" if gpu["temp"] >= 87 else "yellow" if gpu["temp"] >= 80 else None)
        if gpu["watts"] is not None:
            t.append(f"  {gpu['watts']:.0f} W")
        t.append("   ")
    if state.get("cpu") is not None:
        t.append(f"CPU {state['cpu']:.0f} %   ")
    mem = state.get("mem")
    if mem:
        # The model mapped into memory (mmap) is counted by the kernel as cache: absent
        # from the "used" RAM, so it is added separately.
        model = state.get("model_mb") or 0
        if model >= 100:
            total_sum = mem["ram_mb"] + model
            t.append(f"RAM {_go(mem['ram_mb'])} + model {_go(model)} = "
                     f"{_go(total_sum)}/{_go(mem['ram_total_mb'])} GB",
                     style=_level(total_sum, mem["ram_total_mb"]))
        else:
            t.append(f"RAM {_go(mem['ram_mb'])}/{_go(mem['ram_total_mb'])} GB",
                     style=_level(mem["ram_mb"], mem["ram_total_mb"]))
        if mem["swap_mb"] > 100:
            t.append(f"  swap {_go(mem['swap_mb'])} GB", style="yellow")
    return t


if Progress is not None:
    class _Column(ProgressColumn):
        """\"54 % (105/194 tasks)  elapsed 12 min 03 s  left ~ 8 min  | current (32 s)\"."""

        def __init__(self, prog: ProgressReporter):
            super().__init__()
            self.prog = prog

        def render(self, task) -> Text:
            p = self.prog
            t = Text(p.progress_state(), style="bold")
            t.append(_("   elapsed {duration}").format(duration=duration(p.elapsed())))
            if p.finished >= p.total:
                return t.append(_("   finished"), style="green")
            rest = p.remaining()
            t.append(_("   left ~ {duration}").format(duration=duration(rest)) if rest is not None
                     else _("   left –"),
                     style="cyan")
            if p.label:
                t.append(f"   │ {p.label} ", style="dim")
                t.append(f"({duration(time.monotonic() - p.step_start)})", style="dim")
            return t

    class _Bar(Progress):
        """The rich bar, with the stream area above and the hardware below."""

        def __init__(self, *columns, prog: ProgressReporter, **kw):
            # Before super(): rich renders once as soon as it is built.
            self.prog = prog
            super().__init__(*columns, **kw)

        def _stream_view(self) -> Panel:
            f = self.prog.stream
            text = Text()
            for kind, chunk in f.chunks:
                text.append(chunk, style="dim italic" if kind == "reasoning" else None)
            lines = list(text.wrap(self.console, max(20, self.console.width - 4)))
            body = Text("\n").join(lines[-STREAM_LINES:]) if lines else Text("")
            caption = " · ".join(x for x in (self.prog.model, f.header()) if x)
            return Panel(body, title=caption, title_align="left", height=STREAM_LINES + 2,
                         border_style="dim")

        def get_renderables(self):
            if self.prog.stream.visible:
                yield self._stream_view()
            yield self.make_tasks_table(self.tasks)
            if self.prog._hardware is not None:
                line = hardware_line(self.prog._hardware.state)
                if line is not None:
                    yield line
