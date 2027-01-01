"""Jobs launched from the dashboard: queue, processes, logs, progress tracking.

A command is a shell line (bash -c), run from the root of the bench.
- A command that contains `--model` uses the GPU: only one at a time, the others wait
  their turn (one model loaded at a time on the card), and only when llama-swap answers.
- The others (report, selftest, ls...) start at once.
- Several commands pasted at once form a batch: each waits for the previous one to
  succeed; at the first failure (or stop), the rest of the batch is cancelled.

The queue is kept from one session to the next: the jobs not yet started are written to
.dashboard/queue.json at every change, and taken up again at the next launch with their
id (so their log) and their batch links. A job that is running when the dashboard closes
is not resumed: its log shows it stopped, and it has to be restarted by hand.

Each job has its log (standard output and errors), copied to .dashboard/jobs/<id>.log,
and an event channel (BENCH_EVENTS, see console.Events) that feeds its progress and the
live model output.

Pause: the p key creates .dashboard/jobs/<id>.stop (path given to the tool by BENCH_STOP);
the tool stops when it can (bench.py between two tasks, evaluate.py between two
questions) and announces its resume command (event "resume"); the job becomes "paused",
and r starts the resumption.

Batches: the commands of a batch carry the same `batch` (batch id: that of its first
command), written to .dashboard/batches.jsonl (one line per command) so that jobs read
back from earlier sessions are grouped too.

Model outputs: each call (event "call", then its chunks "stream") is kept in Job.calls
with the step that was open when it began, and written once finished to
.dashboard/jobs/<id>.calls.jsonl, read back for jobs of earlier sessions (failing that,
what the local extensions give: extensions.py).

Substeps: the events "step" (label, level) and "step_end" (state, detail) split the job
into steps, possibly nested. Each keeps the log line where it begins and where it ends:
its log is that slice of the job's log. The steps are written to
.dashboard/jobs/<id>.steps.jsonl, read back for jobs of earlier sessions.
Nothing here depends on Textual: the interface reads the state at its own pace.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from benchlib import extensions
from benchlib.i18n import _
from benchlib.console import ProgressState, Stream

ROOT_DIR = Path(__file__).resolve().parent.parent
FOLDER = Path(os.environ["BENCH_DASHBOARD"]) if os.environ.get("BENCH_DASHBOARD") \
    else ROOT_DIR / ".dashboard"
# GPU: the bench's model options, or the Strata commands that load a model (tune, bench,
# serve, launch...); local extensions add more (extensions.GPU).
USES_GPU = re.compile(r"(^|\s)--(model|profile)(\s|=)"
                         r"|(^|[\s/])strata\s+(tune|bench|serve|launch|timeskip|update)\b")


def uses_gpu(command: str) -> bool:
    extensions.load()
    return bool(USES_GPU.search(command)) or any(re.search(m, command)
                                                      for m in extensions.GPU)


# Jobs submitted by an agent (tools/submit.py): id ending in "-c<n>".
ID_CLAUDE = re.compile(r"-c\d+$")
MAX_LINES = 20_000            # log lines kept in memory per job
CALL_KEEP = 200_000          # characters kept per call (8192 tokens ≈ 35,000)

WAITING, RUNNING, DONE, FAILED, STOPPED = "waiting", "running", "done", "failed", "stopped"
SKIPPED = "skipped"              # planned step that did not happen
# Job stopped cleanly at the dashboard's request (p key), its resume command kept in
# info["resume"]; the following commands of its batch wait for it.
PAUSED = "paused"


@dataclass
class Step:
    """A substep of a job. line, end_line: absolute numbers of the log lines (0 = the
    first after the "$" header), end excluded. A planned step (planned_steps) is waiting,
    with no start or line, until it begins; skipped if the job moved on without it."""
    label: str
    level: int = 0
    start: float | None = field(default_factory=time.time)
    line: int | None = 0
    ended: float | None = None
    end_line: int | None = None
    state: str = RUNNING
    detail: str = ""

    @property
    def opened(self) -> bool:
        return self.state == RUNNING

    @property
    def planned(self) -> bool:
        return self.state == WAITING

    def duration(self) -> float | None:
        if self.start is None:
            return None
        return (self.ended or time.time()) - self.start

    def begin(self, n_lines: int) -> None:
        self.start, self.line, self.state = time.time(), n_lines, RUNNING

    def close(self, state: str, n_lines: int, detail: str = "") -> None:
        if self.opened:
            self.ended, self.end_line, self.state = time.time(), n_lines, state
            if detail:
                self.detail = detail

    def mapping(self) -> dict:
        return {"label": self.label, "level": self.level, "start": self.start,
                "line": self.line, "end": self.ended, "end_line": self.end_line,
                "state": self.state, "detail": self.detail}


@dataclass
class Job:
    id: str
    command: str
    gpu: bool
    state: str = WAITING
    code: int | None = None
    created: float = field(default_factory=time.time)
    start: float | None = None          # time.time()
    ended: float | None = None
    lines: list[str] = field(default_factory=list)
    timestamps: list[float] = field(default_factory=list)   # reception time of each line (time.time)
    n_lines: int = 0                   # lines received in all; the first ones are cut
    truncated_items: int = 0                    # lines removed from the start of `lines` (MAX_LINES)
    steps: list[Step] = field(default_factory=list)
    steps_version: int = 0             # +1 at each insertion or removal (not at state changes)
    tracking: ProgressState | None = None     # progress announced by the script
    # The whole current call (8192 tokens ≈ 35,000 characters), so one can scroll back.
    stream: Stream = field(default_factory=lambda: Stream(keep_chars=CALL_KEEP))   # the last call
    calls: list[Stream] = field(default_factory=list)   # all of them, the last included
    loaded_calls: bool = False        # old job: calls read back from disk
    log: Path | None = None
    stop_requested: bool = False
    pause_requested: bool = False        # p key: clean end after the current task
    after: "Job | None" = field(default=None, repr=False)   # batch: the command before
    previous: bool = False                # read back from an earlier session (log on disk)
    origin: str = ""                   # "claude": submitted by tools/submit.py
    batch_id: str | None = None              # batch id (that of its first command)
    # Announced by the script (event "start") and kept in <id>.infos.json for later
    # sessions: model, total, unit, done.
    info: dict = field(default_factory=dict)
    _proc: subprocess.Popen | None = field(default=None, repr=False)
    _events: threading.Thread | None = field(default=None, repr=False)

    def duration(self) -> float | None:
        if self.start is None:
            return None
        return (self.ended or time.time()) - self.start

    @property
    def active(self) -> bool:
        return self.state in (WAITING, RUNNING)

    def line(self, n: int) -> str | None:
        """Line with absolute number n, None if it was cut or not yet received."""
        i = n - self.truncated_items
        return self.lines[i] if 0 <= i < len(self.lines) else None

    def time_of_day(self, n: int) -> float | None:
        i = n - self.truncated_items
        return self.timestamps[i] if 0 <= i < len(self.timestamps) else None


class Jobs:
    def __init__(self, folder: Path = FOLDER, *, gpu_ready: Callable[[], bool] = lambda: True,
                 history: int = 0, reading: bool = False):
        # reading: a second dashboard open on the same folder. It starts, stops and writes
        # nothing; it reads back the state the first one keeps on disk (reread()).
        self.reading = reading
        self._seen: dict[str, tuple] = {}    # reading: (size, date) of the files read back
        self.folder = folder
        (folder / "jobs").mkdir(parents=True, exist_ok=True)
        self.gpu_ready = gpu_ready
        self.items: list[Job] = previous_items(folder, history) if history else []
        batches = read_batches(folder)
        for t in self.items:
            t.batch_id = batches.get(t.id)
        self._lock = threading.Lock()
        self._n = 0
        self._closed = False                 # closing: queue frozen
        if reading:
            self.resumed = 0
            self.reread()
        else:
            self.resumed = self._resume_queue()
            # What this dashboard can do, for tools/submit.py: an older dashboard, still
            # open, must not receive a submission it would misunderstand.
            try:
                (folder / "capabilities.json").write_text(json.dumps(
                    {"pid": os.getpid(), "capabilities": list(CAPABILITIES)}))
            except OSError:
                pass

    # --- removal from the list (kept between sessions) ---------------------------------
    def remove(self, jobs: list[Job]) -> None:
        """Remove finished jobs from the list; they will not be read back at launch."""
        with self._lock:
            for t in jobs:
                if t in self.items:
                    self.items.remove(t)
        with (self.folder / "masks.txt").open("a") as f:
            f.writelines(t.id + "\n" for t in jobs)

    def pause(self, t: Job) -> bool:
        """p key: ask the tool to stop cleanly after its current task."""
        if t.state != RUNNING or t.log is None:
            return False
        t.pause_requested = True
        try:
            t.log.with_suffix(".stop").touch()
        except OSError:
            return False
        return True

    def resume(self, t: Job) -> Job | None:
        """r key: start the resume command of a paused job; the commands of its batch
        that were waiting for it now wait for the resumption."""
        command = resume_command(t)
        if command is None:
            return None
        r = self.add(command, origin=t.origin)
        with self._lock:
            for x in self.items:
                if x.after is t:
                    x.after = r
            if t.batch_id:
                r.batch_id = t.batch_id
        if t.batch_id:
            try:
                with (self.folder / "batches.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"job": r.id, "batch": r.batch_id}) + "\n")
            except OSError:
                pass
        t.info["resumed_by"] = r.id
        save_infos(t)
        self.save_queue()
        return r

    def clear(self) -> list[Job]:
        """Remove all finished jobs (done, failed, stopped); keep the running and waiting
        ones. Returns the removed jobs."""
        done_jobs = [t for t in self.items if not t.active]
        self.remove(done_jobs)
        return done_jobs

    # --- queue kept between sessions -------------------------------------------------
    @property
    def queue_file(self) -> Path:
        return self.folder / "queue.json"

    def save_queue(self) -> None:
        """Write the waiting jobs (order, batches); nothing while closing."""
        if self._closed or self.reading:
            return
        waiting = [{"id": t.id, "command": t.command, "origin": t.origin,
                    "after": t.after.id if t.after is not None else None,
                    "created": t.created, "batch": t.batch_id, "gpu": t.gpu}
                   for t in list(self.items) if t.state == WAITING]
        tmp = self.queue_file.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(waiting, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.queue_file)
        except OSError:
            pass

    def freeze_queue(self) -> int:
        """On closing, before stopping the jobs: the queue is written one last time, then
        nothing starts or rewrites it. Returns the number kept."""
        self.save_queue()
        self._closed = True
        return sum(1 for t in self.items if t.state == WAITING)

    def _resume_queue(self) -> int:
        try:
            entries = json.loads(self.queue_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        resumed: dict[str, Job] = {}
        for e in entries:
            t = Job(e["id"], e["command"], gpu=_is_gpu(e),
                        created=e.get("created") or time.time(), origin=e.get("origin", ""),
                        batch_id=e.get("batch"))
            before = e.get("after")
            old_by_id = {x.id: x for x in self.items}
            if before in resumed:
                t.after = resumed[before]
            elif before in old_by_id and old_by_id[before].state == PAUSED:
                t.after = old_by_id[before]   # waits for the resumed job
            elif before is not None and _log_state(self.folder, before) != DONE:
                # The previous command of the batch did not run to completion (stopped
                # with the session, or failed): the batch rule cancels what follows.
                t.state, t.ended = STOPPED, time.time()
                t.lines.append(_("cancelled: the previous command of the batch did not succeed "
                                 "(previous session)"))
            resumed[t.id] = t
            self.items.append(t)
        self.save_queue()
        return sum(1 for t in resumed.values() if t.state == WAITING)

    # --- read-only: the state comes from disk --------------------------------------
    def reread(self) -> list[Job]:
        """Update the list from disk, writing nothing: queue.json (waiting jobs), logs
        (started, finished), steps, infos and calls of the running job. The Job objects
        are kept from one pass to the next. Returns the vanished jobs (removed by the
        main dashboard), already taken out of the list."""
        by_id = {t.id: t for t in self.items}
        masks, batches = read_masks(self.folder), read_batches(self.folder)
        try:
            entries = json.loads(self.queue_file.read_text(encoding="utf-8"))
            if not isinstance(entries, list):
                raise ValueError
        except (OSError, ValueError):
            entries = None                   # unreadable at this moment: keep the state
        folder = self.folder / "jobs"
        alive = None
        new_items = sorted((f for f in folder.glob("*.log")
                           if f.stem not in by_id and f.stem not in masks),
                          key=_log_key)[-50:] if by_id else []
        for f in new_items:
            t = _reloaded_job(f)
            if t is not None:
                by_id[t.id] = t
                self.items.append(t)
        for e in entries or []:
            if e["id"] not in by_id and not (folder / f"{e['id']}.log").exists():
                t = Job(e["id"], e["command"], gpu=_is_gpu(e),
                            created=e.get("created") or time.time(), origin=e.get("origin", ""),
                            batch_id=e.get("batch"), previous=True)
                t.after = by_id.get(e.get("after"))
                by_id[t.id] = t
                self.items.append(t)
        queued = {e["id"] for e in entries} if entries is not None else None
        vanished = []
        for t in list(self.items):
            log = folder / f"{t.id}.log"
            if t.id in masks:
                vanished.append(t)
                continue
            t.batch_id = t.batch_id or batches.get(t.id)
            if t.state == WAITING:
                if not log.exists():
                    # Neither in the queue nor started: removed (a delay covers the
                    # moment between leaving the queue and the creation of the log).
                    if queued is not None and t.id not in queued:
                        since = self._seen.setdefault(("absent", t.id), (time.time(),))[0]
                        if time.time() - since > 5:
                            vanished.append(t)
                    continue
                t.log = log
            elif t.state != RUNNING and not (t.state == STOPPED and t.code is None
                                          and self._seen.get(("alive", t.id), (True,))[0]):
                continue                     # really finished: nothing more to read
            try:
                file_state = (log.stat().st_size, log.stat().st_mtime)
                ended = LOG_END.match(_last_line(log))
            except OSError:
                continue
            if ended is None:
                if alive is None:
                    alive = _live_commands()
                running = still_running(t.command, alive)
                t.state, t.code, t.ended = (RUNNING, None, None) if running else \
                    (STOPPED, None, t.ended or file_state[1])
                self._seen[("alive", t.id)] = (running,)
            else:
                t.state = ended.group(2) if ended.group(2) in (DONE, FAILED, STOPPED, PAUSED) \
                    else STOPPED
                t.code = int(ended.group(1))
                self._seen.pop(("alive", t.id), None)
            if t.start is None:
                t.start = _real_start(log, file_state[1])
            if ended is not None:
                t.ended = (t.start + float(ended.group(3)) if ended.group(3) else file_state[1])
            self._reread_files(t, file_state)
        for t in vanished:
            self.items.remove(t)
        return vanished

    def _reread_files(self, t: Job, log_state: tuple) -> None:
        """Lines, steps, infos and calls of a job followed read-only: read back only
        when their file has changed."""
        def change(f: Path, state: tuple | None = None) -> bool:
            try:
                state = state or (f.stat().st_size, f.stat().st_mtime)
            except OSError:
                return False
            if self._seen.get((f.name,)) == state:
                return False
            self._seen[(f.name,)] = state
            return True

        if change(t.log, log_state):
            t.lines = []
            load_log(t)
        if change(steps_of(t.log)):
            before = [(e.label, e.level) for e in t.steps]
            read_back = Job(t.id, t.command, t.gpu, state=t.state, ended=t.ended, log=t.log)
            load_steps(read_back)
            if t.state == RUNNING:              # load_steps closes the open steps
                for e in read_back.steps:
                    if e.state == RUNNING or (e.ended is None and e.start is not None):
                        e.ended, e.state = None, RUNNING
            after = [(e.label, e.level) for e in read_back.steps]
            if after[:len(before)] == before:  # same steps, maybe more: in place
                for e, n in zip(t.steps, read_back.steps):
                    e.__dict__.update(n.__dict__)
                t.steps.extend(read_back.steps[len(before):])
            else:
                t.steps = read_back.steps
                t.steps_version += 1
        f = t.log.with_suffix(".infos.json")
        if change(f):
            try:
                t.info = json.loads(f.read_text())
            except (OSError, json.JSONDecodeError):
                pass
        if change(calls_of(t.log)):
            t.loaded_calls = False
            load_calls(t)

    # --- waiting queue ------------------------------------------------------------
    def add(self, command: str, after: Job | None = None, tid: str | None = None,
                origin: str = "", position: int | None = None,
                gpu: bool = False) -> Job:
        """position: wanted rank among the waiting jobs (1 = the next to start); None,
        or a rank beyond the queue, appends it at the end.
        gpu: GPU queue even without --model in the command (submission "gpu")."""
        command = command.strip()
        self._n += 1
        tid = tid or f"{time.strftime('%Y%m%d-%H%M%S')}-{self._n}"
        t = Job(tid, command, gpu=gpu or uses_gpu(command), after=after,
                    origin=origin)
        with self._lock:
            waiting = [i for i, x in enumerate(self.items) if x.state == WAITING]
            if position is not None and 1 <= position <= len(waiting):
                self.items.insert(waiting[position - 1], t)
            else:
                self.items.append(t)
        self.advance_queue()
        return t

    def add_batch(self, commands: list[str]) -> list[Job]:
        """Commands run one after the other, the batch stops at the first failure."""
        batch: list[Job] = []
        for c in commands:
            batch.append(self.add(c, after=batch[-1] if batch else None))
        self._mark_batch(batch)
        return batch

    def _mark_batch(self, batch: list[Job]) -> None:
        if len(batch) < 2:
            return
        for t in batch:
            t.batch_id = batch[0].id
        try:
            with (self.folder / "batches.jsonl").open("a", encoding="utf-8") as f:
                f.writelines(json.dumps({"job": t.id, "batch": t.batch_id}) + "\n" for t in batch)
        except OSError:
            pass
        self.save_queue()

    def batch_part(self, batch: str) -> list[Job]:
        return [t for t in self.items if t.batch_id == batch]

    def poll_requests(self) -> list[Job]:
        """Commands submitted in .dashboard/requests/*.cmd (tools/submit.py), one per line
        "id<TAB>command"; several lines = a batch. A name like "<id>.posN.cmd" puts the
        submission at rank N of the waiting queue (submit.py --position). Returns the
        first job of each submission."""
        inbox = self.folder / "requests"
        first_items = []
        if self.reading:
            return first_items
        # Natural sort: "...-c10" after "...-c9" (alphabetical sort put commands 10 to 23
        # of a submission before 4 to 9).
        key = lambda f: [int(s) if s.isdigit() else s for s in re.split(r"(\d+)", f.name)]  # noqa: E731
        self._collect_orders(inbox)
        for f in sorted(inbox.glob("*.cmd"), key=key) if inbox.is_dir() else []:
            try:
                lines = [l.split("\t") for l in f.read_text().splitlines() if "\t" in l]
                f.unlink()
            except OSError:
                continue
            m = re.search(r"\.pos(\d+)\.cmd$", f.name)
            position = int(m.group(1)) if m else None
            batch: list[Job] = []
            # Line: "id<TAB>command", plus "<TAB>gpu" for the GPU queue.
            for k, (tid, command, *options) in enumerate(lines):
                batch.append(self.add(command, after=batch[-1] if batch else None,
                                        tid=tid.strip(), origin="claude",
                                        position=None if position is None else position + k,
                                        gpu="gpu" in (o.strip() for o in options)))
            if batch:
                self._mark_batch(batch)
                first_items.append(batch[0])
        return first_items

    def _collect_orders(self, inbox: Path) -> None:
        """Orders submitted for existing jobs (tools/submit.py): <name>.cancel and
        <name>.pause, one job id per line. cancel removes a waiting job (the rest of its
        batch is cancelled with it) and interrupts a running job, like the x key; pause
        does what the p key does."""
        if not inbox.is_dir():
            return
        by_id = {t.id: t for t in self.items}
        for f in sorted([*inbox.glob("*.cancel"), *inbox.glob("*.pause")]):
            try:
                ids = f.read_text().split()
                f.unlink()
            except OSError:
                continue
            for tid in ids:
                t = by_id.get(tid)
                if t is None:
                    continue
                if f.suffix == ".cancel":
                    if t.state == WAITING:
                        t.lines.append(_("cancelled by a submitted order (tools/submit.py --cancel)"))
                    self.stop(t)
                else:
                    self.pause(t)

    def advance_queue(self) -> None:
        """Start what can be started. Called on adding and regularly by the interface."""
        if self._closed or self.reading:
            return
        with self._lock:
            gpu_busy = any(t.gpu and t.state == RUNNING for t in self.items)
            to_launch = []
            for t in self.items:   # in order: the cancellation of a batch propagates at once
                if t.state != WAITING:
                    continue
                if t.after is not None:
                    if t.after.state in (FAILED, STOPPED):
                        t.state, t.ended = STOPPED, time.time()
                        t.lines.append(_("cancelled: the previous command of the batch did not succeed"))
                        continue
                    if t.after.state != DONE:
                        continue
                if not t.gpu:
                    to_launch.append(t)
                elif not gpu_busy and self.gpu_ready():
                    to_launch.append(t)
                    gpu_busy = True
            for t in to_launch:
                self._start(t)
        self.save_queue()

    def running(self) -> list[Job]:
        return [t for t in self.items if t.state == RUNNING]

    def position(self, t: Job) -> int | None:
        """Rank in the GPU queue (1 = the next), None if the job is not waiting."""
        if t.state != WAITING or not t.gpu or (t.after is not None and t.after.state != DONE):
            return None
        waiting = [x for x in self.items if x.state == WAITING and x.gpu
                   and (x.after is None or x.after.state == DONE)]
        # A job just removed still has its line on screen for a moment.
        return waiting.index(t) + 1 if t in waiting else None

    # --- processes ----------------------------------------------------------------
    def _start(self, t: Job) -> None:
        reading, writing = os.pipe()
        t.log = self.folder / "jobs" / f"{t.id}.log"
        env = dict(os.environ, PYTHONUNBUFFERED="1", BENCH_EVENTS=str(writing),
                   BENCH_STOP=str(t.log.with_suffix(".stop")))
        try:
            t._proc = subprocess.Popen(
                ["bash", "-c", t.command], cwd=ROOT_DIR, env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                pass_fds=(writing,), start_new_session=True)
        except OSError as exc:
            os.close(reading)
            os.close(writing)
            t.state, t.ended = FAILED, time.time()
            t.lines.append(_("cannot start: {error}").format(error=exc))
            return
        os.close(writing)   # the process keeps its own: end of the pipe = end of the job
        t.state, t.start = RUNNING, time.time()
        t._events = threading.Thread(target=self._read_events, args=(t, reading),
                                         daemon=True)
        t._events.start()
        threading.Thread(target=self._read_output, args=(t,), daemon=True).start()

    def _read_output(self, t: Job) -> None:
        # Reception times next to the log (<id>.times, one per output line): the .log
        # keeps its format, which tools/submit.py and tools/batch-summary.py read.
        with t.log.open("w", encoding="utf-8") as log, \
                timestamps_of(t.log).open("w", encoding="utf-8") as timestamps_file:
            log.write(f"$ {t.command}\n")
            for raw in t._proc.stdout:
                line = raw.decode("utf-8", errors="replace").rstrip("\n")
                when = time.time()
                t.lines.append(line)
                t.timestamps.append(when)
                t.n_lines += 1
                if len(t.lines) > MAX_LINES:
                    excess = len(t.lines) - MAX_LINES
                    del t.timestamps[:excess]
                    t.truncated_items += excess      # before the cut: t.line(n) stays right or None
                    del t.lines[:excess]
                log.write(line + "\n")
                log.flush()
                timestamps_file.write(f"{when:.1f}\n")
                timestamps_file.flush()
            code = t._proc.wait()
            if t._events is not None:   # last events (steps) before concluding
                t._events.join(timeout=2)
            t.code, t.ended = code, time.time()
            t.state = STOPPED if t.stop_requested else (DONE if code == 0 else FAILED)
            if t.state == DONE and t.info.get("resume"):
                t.state = PAUSED   # the tool stopped cleanly and said how to resume
            try:
                t.log.with_suffix(".stop").unlink(missing_ok=True)
            except OSError:
                pass
            close_steps(t)
            finish_call(t)
            if t.tracking is not None and t.info:
                t.info["done"] = t.tracking.finished
                save_infos(t)
            log.write(f"# exit code {code}, {t.state}, duration {t.ended - t.start:.1f} s\n")
        self.advance_queue()

    def _read_events(self, t: Job, fd: int) -> None:
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as pipe_:
            for line in pipe_:
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                apply(t, e)

    def stop(self, t: Job) -> None:
        """Remove a waiting job; interrupt a running job (Ctrl+C, then SIGTERM after 10 s,
        SIGKILL after 20 s), on its whole group."""
        with self._lock:
            if t.state == WAITING:
                t.state, t.ended = STOPPED, time.time()
                removed = True
            else:
                removed = False
        if removed:
            self.save_queue()
            return
        if t.state != RUNNING or t._proc is None:
            return
        t.stop_requested = True
        threading.Thread(target=self._escalate, args=(t,), daemon=True).start()

    def _escalate(self, t: Job) -> None:
        for sig, delay in ((signal.SIGINT, 10), (signal.SIGTERM, 10), (signal.SIGKILL, 0)):
            try:
                os.killpg(t._proc.pid, sig)
            except ProcessLookupError:
                return
            try:
                t._proc.wait(timeout=delay or None)
                return
            except subprocess.TimeoutExpired:
                continue

    def stop_all(self, delay: float = 15) -> None:
        for t in list(self.items):
            if t.active:
                self.stop(t)
        ended = time.monotonic() + delay
        while any(t.state == RUNNING for t in self.items) and time.monotonic() < ended:
            time.sleep(0.1)


def still_running(command: str, alive: list[str]) -> bool:
    """Does the command of a log match a live process? bash often replaces its process
    by that of the command (exec), whose arguments have "~/" expanded, and without the
    trailing comment."""
    custom = str(Path.home())
    expected_value = re.sub(r"(^|\s)~/", lambda m: m.group(1) + custom + "/", command)
    expected_value = re.sub(r"\s+#.*$", "", expected_value).strip()
    return any(command in c or expected_value in c for c in alive)


def _is_gpu(entry: dict) -> bool:
    """Job of the GPU queue: flag of the submission, or --model (and co) in the command."""
    return bool(entry.get("gpu")) or uses_gpu(entry["command"])


# Capabilities announced in .dashboard/capabilities.json: position (.posN.cmd), gpu (3rd
# field "gpu" of a submission line), orders (.cancel, .pause).
CAPABILITIES = ("position", "gpu", "orders")

LOG_END = re.compile(r"^# exit code (-?\d+), (\w+)(?:, duration ([\d.]+) s)?$")


def previous_items(folder: Path, n: int) -> list[Job]:
    """The last n jobs of earlier sessions, read back from their logs
    (.dashboard/jobs/<YYYYMMDD-HHMMSS-k>.log: "$ command" as first line, "# exit code N,
    state" as last). Without a last line: the session stopped during the job, it is marked
    stopped. The content is read later (load_log), only if someone looks at it."""
    masks = read_masks(folder)
    files = sorted((f for f in (folder / "jobs").glob("*.log") if f.stem not in masks),
                      key=_log_key)[-n:]
    return [t for t in map(_reloaded_job, files) if t is not None]


def _log_key(f: Path) -> tuple:
    date, time_of_day, k = (f.stem.split("-") + ["0", "0"])[:3]
    k = k.removeprefix("c")   # jobs submitted by an agent: "-c<n>"
    return date, time_of_day, int(k) if k.isdigit() else 0


def _reloaded_job(f: Path) -> Job | None:
    """The job of a log, None if it is unreadable."""
    try:
        with f.open(encoding="utf-8", errors="replace") as fh:
            first_line = fh.readline().rstrip("\n")
        latest = _last_line(f)
        ended = f.stat().st_mtime
        start = _real_start(f, ended)
    except OSError:
        return None
    if not first_line.startswith("$ "):
        return None
    m = LOG_END.match(latest)
    state = m.group(2) if m and m.group(2) in (DONE, FAILED, STOPPED, PAUSED) else STOPPED
    if m and m.group(3):   # duration written in the log
        ended = start + float(m.group(3))
    # otherwise: modification date of the file (wrong if it was copied or restored)
    t = Job(f.stem, first_line[2:], gpu=uses_gpu(first_line),
                state=state, code=int(m.group(1)) if m else None, created=start,
                start=start, ended=max(ended, start), log=f, previous=True,
                origin="claude" if ID_CLAUDE.search(f.stem) else "")
    load_steps(t)
    try:
        t.info = json.loads(f.with_suffix(".infos.json").read_text())
    except (OSError, json.JSONDecodeError):
        pass
    return t


def _real_start(log: Path, default: float) -> float:
    """Start time of a job: that of its first line (<id>.times), otherwise that of its
    id, which dates from the submission, so too early for a job that stayed in the
    queue."""
    try:
        with timestamps_of(log).open() as fh:
            return float(fh.readline())
    except (OSError, ValueError):
        pass
    try:
        return time.mktime(time.strptime("-".join(log.stem.split("-")[:2]),
                                         "%Y%m%d-%H%M%S"))
    except ValueError:
        return default


def _live_commands() -> list[str]:
    """Command lines of the running processes (read-only: to know whether the job of a
    log without an end line is still running)."""
    lines = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit() and int(d.name) != os.getpid():
            try:
                lines.append((d / "cmdline").read_bytes().replace(b"\0", b" ")
                              .decode(errors="replace"))
            except OSError:
                pass
    return lines


def resume_command(t: Job) -> str | None:
    """What resumes the rest of a job: the command announced by the tool (pause), else,
    for a `bench.py run` stopped (x) or failed, the same command on its results file
    (--resume), read from the log; the local extensions (extensions.RESUMES) come first.
    None: nothing to resume."""
    if t.info.get("resumed_by"):
        return None
    if t.state == PAUSED:
        return t.info.get("resume") or None
    if t.state not in (STOPPED, FAILED):
        return None
    if t.previous:
        load_log(t)
    extensions.load()
    if (r := extensions.attempt(extensions.RESUMES, t)) is not None:
        return r or None
    if not re.search(r"(^|\s)\./bench\.py run\b", t.command):
        return None
    file = next((m.group(1) for l in t.lines[:20]
                    if (m := re.match(r"(?:results in|resuming) (\S+\.jsonl)", l))), None)
    if file is None or not Path(file).exists() or not Path(file).read_text().strip():
        return None
    base = re.sub(r"\s--resume(=|\s+)\S+", "", t.command)
    return f"{base} --resume {shlex.quote(file)}"


def read_batches(folder: Path) -> dict[str, str]:
    """Job id → id of its batch, from .dashboard/batches.jsonl."""
    batches = {}
    try:
        for l in (folder / "batches.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(l)
                batches[d["job"]] = d["batch"]
            except (json.JSONDecodeError, KeyError, TypeError):
                continue
    except OSError:
        pass
    return batches


def read_masks(folder: Path) -> set[str]:
    """Ids of the jobs removed from the list (Del, Ctrl+L): no longer read at launch,
    their logs stay on disk."""
    try:
        return set((folder / "masks.txt").read_text().split())
    except OSError:
        return set()


def _log_state(folder: Path, tid: str) -> str | None:
    """State written at the end of a job's log, None if there is none."""
    f = folder / "jobs" / f"{tid}.log"
    try:
        m = LOG_END.match(_last_line(f))
    except OSError:
        return None
    return m.group(2) if m else None


def _last_line(f: Path) -> str:
    with f.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - 4096))
        lines = fh.read().decode("utf-8", errors="replace").splitlines()
    return lines[-1] if lines else ""


def timestamps_of(log: Path) -> Path:
    return log.with_suffix(".times")


def load_log(t: Job) -> None:
    """Fill t.lines from its log (without the "$" header or the end line), and
    t.timestamps from <id>.times if it exists (older logs have no times)."""
    if t.lines or t.log is None:
        return
    try:
        lines = t.log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    if lines and lines[0].startswith("$ "):
        lines = lines[1:]
    if lines and LOG_END.match(lines[-1]):
        lines = lines[:-1]
    try:
        timestamps = [float(h) for h in timestamps_of(t.log).read_text().split()]
    except (OSError, ValueError):
        timestamps = []
    t.lines = lines[-MAX_LINES:]
    t.timestamps = timestamps[-MAX_LINES:] if len(timestamps) == len(lines) else []
    t.n_lines, t.truncated_items = len(lines), len(lines) - len(t.lines)


# --- model calls ---------------------------------------------------------------------

def calls_of(log: Path) -> Path:
    return log.with_suffix(".calls.jsonl")


def measured_of(d: dict) -> tuple[int, float | None] | None:
    """Optional "tokens" and "seconds" of a call whose text is sent whole; None without them."""
    try:
        if d.get("tokens") is None:
            return None
        return max(0, int(d["tokens"])), float(d["seconds"]) if d.get("seconds") else None
    except (TypeError, ValueError):
        return None


def new_call(t: Job, caption: str, measured: tuple[int, float | None] | None = None) -> None:
    """A call begins: the previous one is written, a new one takes its place."""
    finish_call(t)
    f = Stream(keep_chars=CALL_KEEP)
    f.new_call(caption, measured)
    f.time_of_day = time.time()
    opened = [e for e in t.steps if e.opened]
    f.step = max(opened, key=lambda e: (e.level, e.start or 0)) if opened else None
    t.calls.append(f)
    t.stream = f


def finish_call(t: Job) -> None:
    """The last call is finished (another begins, or the job stops): write it."""
    f = t.stream
    if f.start is None or f.done:
        return
    f.done = True
    if t.log is None:
        return
    rec = {"title": f.caption, "time": f.time_of_day, "n": f.n,
           "prompt_s": (f.first - f.start) if f.first is not None else None,
           "generation_s": (f.last - f.first) if f.first is not None else None,
           "step_start": f.step.start if f.step is not None else None,
           "chunks": [list(m) for m in f.chunks]}
    if f.measured:
        rec["tokens"], rec["seconds"] = f.measured
    try:
        with calls_of(t.log).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _reloaded_stream(caption: str, chunks: list, n: int, reading: float | None,
               generation: float | None, time_of_day: float | None) -> Stream:
    f = Stream(keep_chars=CALL_KEEP)
    f.caption, f.n, f.time_of_day, f.done, f.visible = caption, n, time_of_day, True, True
    f.chunks = [(g, m) for g, m in chunks if m]
    # Durations put on a fictitious clock: speed() and header() use them.
    f.start = 0.0
    if reading is not None:
        f.first = reading
        f.last = reading + (generation or 0.0)
    return f


def load_calls(t: Job) -> None:
    """Calls of a job of an earlier session: its .calls.jsonl, failing that what the
    local extensions give (extensions.CALLS)."""
    if t.loaded_calls or t.log is None:
        return
    t.loaded_calls = True
    by_start = {e.start: e for e in t.steps if e.start is not None}
    calls = []
    try:
        lines = calls_of(t.log).read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for l in lines:
        try:
            d = json.loads(l)
            f = _reloaded_stream(d.get("title", ""), d.get("chunks") or [], int(d.get("n") or 0),
                           d.get("prompt_s"), d.get("generation_s"), d.get("time"))
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        f.measured = measured_of(d)
        f.step = by_start.get(d.get("step_start"))
        calls.append(f)
    if not calls:
        extensions.load()
        calls = extensions.attempt(extensions.CALLS, t) or []
    if calls:
        t.calls, t.stream = calls, calls[-1]


def save_infos(t: Job) -> None:
    if t.log is None:
        return
    try:
        t.log.with_suffix(".infos.json").write_text(json.dumps(t.info, ensure_ascii=False))
    except OSError:
        pass


def steps_of(log: Path) -> Path:
    return log.with_suffix(".steps.jsonl")


def save_steps(t: Job) -> None:
    if t.log is None or not t.steps:
        return
    try:
        steps_of(t.log).write_text(
            "".join(json.dumps(e.mapping(), ensure_ascii=False) + "\n" for e in list(t.steps)),
            encoding="utf-8")
    except OSError:
        pass


def load_steps(t: Job) -> None:
    """Steps of a job of an earlier session. A step left open (dashboard closed during
    the job) takes the state of the job."""
    if t.log is None:
        return
    try:
        lines = steps_of(t.log).read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    steps = []
    for l in lines:
        try:
            d = json.loads(l)
            d = {("ended" if k == "end" else k): v for k, v in d.items()}
            steps.append(Step(**{k: d[k] for k in Step.__dataclass_fields__ if k in d}))
        except (json.JSONDecodeError, TypeError, KeyError):
            continue
    for e in steps:
        if e.opened:
            e.ended, e.state = t.ended, t.state
        elif e.planned:
            e.state = SKIPPED
    t.steps = steps


def _last_started(t: Job) -> int:
    """Rank of the most recently started step, -1 if there is none."""
    ranks = [i for i, e in enumerate(t.steps) if e.start is not None]
    return max(ranks, key=lambda i: t.steps[i].start, default=-1)


def _insertion_rank(t: Job, level: int) -> int:
    """Where to place a step of this level: after the last started step and the more
    nested steps that follow it (its substeps, or those of its parent)."""
    j = _last_started(t) + 1
    while j < len(t.steps) and t.steps[j].level > level:
        j += 1
    return j


def plan_steps(t: Job, planned_steps: list[tuple[str, int]]) -> None:
    """Steps announced in advance, waiting, placed after the current position."""
    if not planned_steps:
        return
    j = _insertion_rank(t, min(n for _, n in planned_steps))
    t.steps[j:j] = [Step(l, n, start=None, line=None, state=WAITING) for l, n in planned_steps]
    t.steps_version += 1


def open_step(t: Job, label: str, level: int = 0) -> None:
    """New step: closes (as done) the open steps of the same or a lower level. If it was
    planned (same label, same level, further on under the same parent), it starts in its
    place and the planned ones before it are skipped; otherwise it is inserted at the
    current position."""
    for e in t.steps:
        if e.opened and e.level >= level:
            e.close(DONE, t.n_lines)
    i = _last_started(t)
    found = None
    for k in range(i + 1, len(t.steps)):
        e = t.steps[k]
        if e.level < level:        # leaving the current parent
            break
        if e.planned and e.level == level and e.label == label:
            found = k
            break
    if found is None:
        t.steps.insert(_insertion_rank(t, level), Step(label, level, line=t.n_lines))
        t.steps_version += 1
        return
    for e in t.steps[i + 1:found]:
        if e.planned and e.level >= level:
            e.state = SKIPPED
    t.steps[found].begin(t.n_lines)


def finish_step(t: Job, state: str = DONE, detail: str = "",
                level: int | None = None) -> None:
    """Close the most nested open step (or that of the given level, and its own)."""
    opened = [e for e in t.steps if e.opened]
    if not opened:
        return
    target = max(e.level for e in opened) if level is None else level
    for e in opened:
        if e.level > target:
            e.close(DONE, t.n_lines)
    for e in opened:
        if e.level == target:
            e.close(state if state in (DONE, FAILED, STOPPED) else DONE, t.n_lines, detail)


def close_steps(t: Job) -> None:
    """End of the job: the steps still open take its state (the most nested carries the
    failure or the stop, its parents too). The remaining planned ones disappear if the
    job succeeded (a revision that became useless), otherwise they are skipped."""
    for e in t.steps:
        e.close(t.state, t.n_lines)
    if any(e.planned for e in t.steps):
        if t.state == DONE:
            t.steps = [e for e in t.steps if not e.planned]
            t.steps_version += 1
        else:
            for e in t.steps:
                if e.planned:
                    e.state = SKIPPED
    save_steps(t)


def apply(t: Job, e: dict) -> None:
    """An event from the script (console.Events) on the state of the job."""
    kind = e.get("t")
    if kind == "step":   # substep, even without announced progress
        try:
            level = max(0, int(e.get("level") or 0))
        except (TypeError, ValueError):
            level = 0
        open_step(t, str(e.get("label", "")), level)
        save_steps(t)
        if level:   # progress only follows the level-0 steps
            return
    elif kind == "resume":
        t.info["resume"] = str(e.get("command") or "")
        save_infos(t)
        return
    elif kind == "planned_steps":
        planned_steps = []
        for x in e.get("list") or []:
            if isinstance(x, dict) and x.get("label"):
                try:
                    planned_steps.append((str(x["label"]), max(0, int(x.get("level") or 0))))
                except (TypeError, ValueError):
                    continue
        plan_steps(t, planned_steps)
        save_steps(t)
        return
    elif kind == "step_end":
        level = e.get("level")
        finish_step(t, str(e.get("state") or DONE), str(e.get("detail") or ""),
                    int(level) if isinstance(level, int) else None)
        save_steps(t)
        return
    if kind == "start":
        t.tracking = ProgressState(int(e.get("total") or 0), e.get("unit") or "steps",
                             e.get("model") or "")
        t.info.update(model=t.tracking.model, total=t.tracking.total, unit=t.tracking.unit,
                       done=0)
        save_infos(t)
    elif t.tracking is None:
        if kind in ("call", "stream"):
            pass   # stream without announced progress: accepted all the same
        else:
            return
    if kind == "step":
        t.tracking.mark_step(e.get("label", ""))
    elif kind == "advance":
        t.tracking.mark_progress(int(e.get("done") or 0))
        t.info["done"] = t.tracking.finished     # readable by tools/status.py while the job runs
        save_infos(t)
    elif kind == "measure":
        t.tracking.start_measure()
    elif kind == "call":
        new_call(t, str(e.get("title", "")), measured_of(e))
    elif kind == "stream":
        t.stream.add(e.get("kind", "answer"), e.get("text", ""))


# --- history of the typed commands ------------------------------------------------

class History:
    """Commands already typed, the most recent last, without duplicates (100 at most)."""

    def __init__(self, path: Path = FOLDER / "history.txt", size: int = 100):
        self.path, self.size = path, size
        try:
            self.lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        except OSError:
            self.lines = []

    def add(self, command: str) -> None:
        command = command.strip()
        if not command:
            return
        self.lines = [l for l in self.lines if l != command] + [command]
        self.lines = self.lines[-self.size:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")
