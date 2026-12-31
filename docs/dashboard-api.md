# The dashboard API

The dashboard (`./dashboard.py`) runs the bench's jobs: a queue where jobs that use the GPU go
one at a time, live output of the model, logs. Everything it knows is in files under
`.dashboard/`, and other programs (you, a script, an AI agent) talk to it through files too.

This page documents all of it:

- how to drive the dashboard from outside, which is what `tools/submit.py` and
  `tools/status.py` do and what an agent needs to run the bench for a user;
- how to write a tool that reports to it (progress, steps, live model output, clean pause);
- how to extend the dashboard itself.

Names of files, fields, events and states are part of the API: keep them as they are.

## Contents

1. [Overview](#overview)
2. [The running dashboard](#the-running-dashboard)
3. [Life of a job](#life-of-a-job)
4. [Queueing commands](#queueing-commands)
5. [Cancelling and pausing](#cancelling-and-pausing)
6. [Resuming](#resuming)
7. [Reading the state](#reading-the-state)
8. [Files of a job](#files-of-a-job)
9. [Files of the queue](#files-of-the-queue)
10. [Writing a tool for the dashboard](#writing-a-tool-for-the-dashboard)
11. [Extending the dashboard](#extending-the-dashboard)
12. [Keys](#keys)
13. [Good practice for agents](#good-practice-for-agents)

## Overview

| To... | Use | Files |
|---|---|---|
| queue commands | `tools/submit.py` | `requests/*.cmd` |
| cancel or pause a job | `tools/submit.py --cancel / --pause` | `requests/*.cancel`, `requests/*.pause` |
| see the state | `tools/status.py [--json]` | `queue.json`, `jobs/*` |
| read a job's output | the log | `jobs/<id>.log` |
| report progress from a tool | `benchlib.console.ProgressReporter`, `tools/step.py` | events pipe (`BENCH_EVENTS`) |
| stop cleanly on request | `pause_requested()` | `jobs/<id>.stop` (`BENCH_STOP`) |

The dashboard is the only program that changes the queue: the others **submit requests**,
which it reads four times a second. Paths on this page are relative to `.dashboard/` unless
they start with `./` or `tools/`.

## The running dashboard

- **One driver.** At start-up the dashboard writes its process id to `dashboard.pid` and its
  capabilities to `capabilities.json`. A second dashboard opened on the same folder sees a
  living `dashboard.pid` and opens **read-only**: it starts, stops and writes nothing, and
  rebuilds what it shows from the files every second (title prefixed `READ-ONLY`).
- **llama-swap.** The dashboard starts llama-swap if it is not already running, and stops
  the one it started when it quits (`F2` restarts it, `F3` unloads the model). Its output
  goes to `llama-swap.log`. A llama-swap started elsewhere is used as is. GPU jobs only
  start while llama-swap answers.
- **Closing** (`Ctrl+Q`, twice if jobs are active). The waiting queue is written one last
  time to `queue.json` and frozen; running jobs are stopped (Ctrl+C, then harder, see
  [Cancelling](#cancelling-and-pausing)); llama-swap is stopped. On the next start, the
  waiting jobs come back with their ids and batches; **the job that was running is not
  restarted**: its log shows it stopped. A job of a batch whose previous job did not finish
  successfully is cancelled at that point (the batch rule).
- **Terminal.** Under the job list, a terminal runs a shell kept by a separate daemon:
  see [The terminal](#the-terminal).
- **History.** The list shows again the 50 most recent jobs of earlier sessions (except
  those removed with `Del` / `Ctrl+L`, listed in `masks.txt`), so that their logs, steps
  and model output can be read again.

### The terminal

Under the job list (layout "columns": the lower half of the left column; layout "table":
a band under the list), a terminal emulated with pyte shows a shell that is **not** a child
of the dashboard: `benchlib/terminal_session.py` keeps it on a pseudo-terminal behind the
socket `terminal.sock` (process id in `terminal.pid`). `F10` shows it alone, full screen
(the other panes are hidden with `display: none`, class `full` on `#screen-grid`); the program in
it gets the new size, but lines already printed keep their old width. So:

- closing the dashboard does not close the shell, nor what runs in it (an AI agent's
  session): the next dashboard connects again, replays the last 1 MiB of output and resizes
  the terminal, which makes the running program redraw;
- a second, read-only dashboard shows and types into the same session;
- when the shell ends (`exit`), the dashboard starts a new one.

The shell starts at the root of the bench, with `TERM=xterm-256color`, `COLORTERM=truecolor`
and `BENCH_TERMINAL=1` (a program can tell it runs in the dashboard's terminal), without the
dashboard's job variables. **A command run in the terminal is not a dashboard job**: it does
not wait for the GPU queue and has no log in `jobs/`. Queue work with
`tools/submit.py`, from the terminal like from anywhere else.

To stop the session itself: `exit` in it, or `kill $(cat .dashboard/terminal.pid)`.

`BENCH_DASHBOARD=<folder>` makes the dashboard's library and tools (`tools/status.py`,
`tools/submit.py`) use another folder than `.dashboard/`; `tools/readme-captures.py` uses it
for its demo terminal, which reads the mirror, never your queue.

### Capabilities

`capabilities.json`:

```json
{"pid": 12345, "capabilities": ["position", "gpu", "orders"]}
```

A submission that uses a capability must check that `pid` matches `dashboard.pid` and that the
capability is listed: an older dashboard would misread it (an old dashboard passes a
trailing `gpu` field to bash as an argument, and leaves order files in the folder until it
is restarted). `tools/submit.py` does the check and exits with 4 when it fails.

| Capability | Meaning |
|---|---|
| `position` | requests named `<name>.posN.cmd` go to rank N of the queue |
| `gpu` | a request line may end with `\tgpu` |
| `orders` | `.cancel` and `.pause` requests are read |

A dashboard without `capabilities.json`, or whose `pid` does not match, still reads plain
`.cmd` requests.

## Life of a job

```
            submit / Enter
                  │
              waiting ──── cancel ────────────────────────────► stopped
                  │  (its turn; GPU free and llama-swap ready)
                  ▼
                running ── cancel (x, --cancel) ────────────────► stopped
                  │
                  ├── exit 0 ─────────────────────────────────► done
                  ├── exit 0 after a `resume` event ──────────► paused ──r──► new job
                  └── exit ≠ 0 ───────────────────────────────► failed
```

| State | Meaning |
|---|---|
| `waiting` |  its turn has not come, the GPU is busy, or the previous job of its batch has not finished |
| `running` | running |
| `done` | exit code 0 |
| `failed` | exit code other than 0 |
| `stopped` | cancelled while waiting, stopped while running, or cancelled by the batch rule |
| `paused` | the tool stopped on a pause request and announced how to resume (exit code 0) |

A stop requested by the dashboard always gives `stopped`, whatever the exit code. A tool that
announces a resume command but exits with an error code gives `failed`.

**Batches.** Each job of a batch waits for the previous one to be `done`. If the previous
one ends `failed` or `stopped`, the job is cancelled (`stopped`, with the line "cancelled: the
previous command of the batch did not succeed") and so is the rest of the batch. If it ends
`paused`, the rest waits, and follows the resumed job once it is launched.

**Scheduling.** The queue is scanned in order, four times a second. A job that does not use
the GPU starts as soon as its batch allows it, even if GPU jobs are running. A GPU job starts
when no other GPU job is running and llama-swap is ready. "Rank" in the queue counts the GPU
jobs that could start now (rank 1 = next).

## Queueing commands

```sh
tools/submit.py "./bench.py run --profile full --model qwen35-9b"
tools/submit.py "cmd 1" "cmd 2"            # a batch: cmd 2 starts after cmd 1 succeeded
tools/submit.py --separate "cmd 1" "cmd 2"  # independent jobs
tools/submit.py --position 1 "cmd"         # first in the queue
tools/submit.py --gpu "./bench.py selftest"   # GPU queue without --model in the command
tools/submit.py --wait "cmd"           # returns when it is done, with its exit code
```

It prints the path of each job's log (`.dashboard/jobs/<id>.log`).

| Exit code | Meaning |
|---|---|
| 0 | submitted (with `--wait`: every job ended `done`) |
| 3 | the dashboard is closed (nothing is submitted), or it closed during `--wait` |
| 4 | the dashboard is too old for the options used (nothing is submitted) |
| other | with `--wait`: exit code of the first job that did not end `done` (1 if it was 0, e.g. `stopped`) |

`--separate` and `--wait` do not go together; `--wait` polls the logs every 5 s.

**File format.** A submission is a file `requests/<name>.cmd`, written under another name then
renamed, so that it is never read half-written (only names ending in `.cmd` are read). One
job per line; lines without a tab are ignored:

```
<id><TAB><shell command>[<TAB>gpu]
```

- `<id>` becomes the job's id and the name of its files: use `YYYYMMDD-HHMMSS-<suffix>`, with
  characters safe in a file name, and unique. Requests made by `submit.py` end with
  `-c<number>`: the dashboard shows them as "launched by Claude" (origin `claude`). Jobs
  resumed with `r` get `YYYYMMDD-HHMMSS-<n>`.
- Several lines in one file form a **batch**.
- `<name>.posN.cmd`: the jobs are inserted from rank N of the waiting jobs (1 = next), in
  order; a rank past the end appends.
- Files are read in natural order (`…-c9` before `…-c10`), and deleted once read.

**Which jobs use the GPU.** A command goes to the GPU queue when its line ends with `gpu`, or
when it matches (`USES_GPU` in `benchlib/jobs.py`):

- the options `--model` or `--profile`;
- `strata tune|bench|serve|launch|timeskip|update`;
- a pattern added by your local extensions (see [Extending the dashboard](#extending-the-dashboard)).

Other commands start at once. Use `--gpu` for anything that loads a model, uses the GPU
heavily, or must not run during a measurement (a selftest, a build, an edit of the llama-swap
configuration).

**How it runs.** `bash -c "<command>"`, from the root of the bench, stdin closed
(`/dev/null`), stdout and stderr together into the log, in a new process group. The
environment is the dashboard's plus `PYTHONUNBUFFERED=1`, `BENCH_EVENTS` and
`BENCH_STOP` (see [Writing a tool](#writing-a-tool-for-the-dashboard)).

## Cancelling and pausing

```sh
tools/submit.py --cancel <id> [<id>…]
tools/submit.py --pause <id> [<id>…]
```

Format: `requests/<name>.cancel` or `requests/<name>.pause`, job ids separated by spaces or
lines. Unknown ids are ignored. Needs the `orders` capability.

- **cancel** (key `x`), on a waiting job: it becomes `stopped` (its log is never created),
  and the rest of its batch is cancelled with it. On a running job: SIGINT (Ctrl+C) to its
  process group, SIGTERM 10 s later if it is still running, SIGKILL 10 s after that. On a
  finished job: nothing.
- **pause** (key `p`), on a running job: the dashboard creates `jobs/<id>.stop`. Tools
  that support it stop after the current unit of work, keep what is done and announce a
  resume command; the job becomes `paused`. Tools that do not support it ignore the file
  and run to the end. The file is removed when the job ends.

| Tool | Stops after | Resume |
|---|---|---|
| `bench.py run` | the current task | same command with `--resume <results file>` |
| `understanding/evaluate.py` | the current question | same command with `--resume <results file>` |

## Resuming

`r` in the dashboard, or submitting the command yourself, resumes:

- a `paused` job: the command the tool announced (`infos.json` → `resume`);
- a `bench.py run` that ended `stopped` or `failed`: the same command plus
  `--resume <file>`, the results file read from the first 20 lines of its log
  (`results in <file>.jsonl` or `resuming <file>.jsonl`), if that file has results;
- a job one of your local extensions knows how to resume (`RESUMES`, tried first).

The resume is a new job, queued with the same origin and batch; the jobs of the batch that
waited for the old one now wait for it. `infos.json` of the old job gets
`resumed_by: <new id>`, so that it is not resumed twice. `tools/status.py` lists the
resume command of a `paused` job in `resume`.

## Reading the state

```sh
tools/status.py                # readable
tools/status.py --json         # for a program
tools/status.py --done 10      # how many finished jobs to list (5 by default)
```

It works with the dashboard closed (the queue then shows what will come back at its next
start). JSON fields:

| Field | Content |
|---|---|
| `dashboard_open` | whether a dashboard is running |
| `running[]` | `id`, `command`, `start` (epoch), `duration_s`, `total`, `done`, `unit`, `model`, `failures`, `step` (the open step), `last_line`, `pause_requested`, `log` |
| `waiting[]` | `rank`, `id`, `command`, `gpu`, `after` (id of the job it waits for), `batch` |
| `done[]` | the most recent: `id`, `command`, `state`, `code`, `duration_s`, `end`, `resume` (resume command of a paused job), `log` |

To read the files directly, as `status.py` does: a job is running when its log has no final
line and a process with its command line is alive; bash may have replaced itself with the
command, whose arguments then have `~/` expanded and no trailing `# comment`
(`still_running()` in `benchlib/jobs.py` handles both).

## Files of a job

Each job has files named after its id in `jobs/`. They are created when the job starts:
a job cancelled while waiting has none.

| File | Content |
|---|---|
| `<id>.log` | first line `$ <command>`, then everything the command printed. Last line once it is over: `# exit code <code>, <state>, duration <seconds> s`. Without a last line, the job is running, or was cut off with a dashboard that closed |
| `<id>.times` | the time (epoch, 0.1 s) each line of the log was received, one per line |
| `<id>.infos.json` | what the tool announced: `model`, `total`, `unit`, `done`; `resume` (resume command) for a paused job, `resumed_by` once resumed |
| `<id>.steps.jsonl` | one line per step, rewritten at each change: `label`, `level` (0 = top level), `start`, `end` (epoch), `line`, `end_line` (lines of the log it covers), `state`, `detail`. `bench.py` makes one step per task, named `[pass/passes] <task>` |
| `<id>.calls.jsonl` | one line per model call, written when the call ends: `title`, `time`, `n` (tokens), `prompt_s`, `generation_s`, `step_start`, `tokens` and `seconds` when the tool gave them, `chunks` (list of `[kind, text]`, kind `reasoning` or `answer`; up to 200 000 characters per call) |
| `<id>.stop` | present while a pause is requested |

Step states: `waiting` (announced, not started), `running`, `done`, `failed`, `stopped`,
`paused` (open when the job ended, they take its state) and `skipped` (announced but did not
happen).

The dashboard keeps the last 20 000 lines of a running job in memory; the log on disk is
complete. A job without `calls.jsonl` shows the model calls your local extensions give for it
(`CALLS`), if any.

## Files of the queue

| File | Content |
|---|---|
| `requests/` | submissions and orders waiting to be read |
| `queue.json` | the waiting jobs, in order: `id`, `command`, `origin`, `after`, `created`, `batch`, `gpu`. Written by the dashboard at every change; kept between sessions |
| `batches.jsonl` | `{"job": id, "batch": id of the batch's first job}`, one line per job of a batch (appended; a resumed job adds its line) |
| `masks.txt` | ids removed from the list (`Del`, `Ctrl+L`): not shown again; their logs stay |
| `terminal.sock`, `terminal.pid` | the terminal's session (see [The terminal](#the-terminal)) |
| `history.txt` | commands typed in the dashboard's former input line (no longer written) |
| `dashboard.pid`, `capabilities.json` | the running dashboard and what it can do |
| `llama-swap.log` | output of the llama-swap the dashboard started |
| `layout.txt`, `sort.txt`, `theme.txt` | display preferences |

Only the dashboard writes these files (except `requests/`). Do not edit `queue.json` while it
runs: it rewrites it at the next change. Cancel and submit again instead.

## Writing a tool for the dashboard

Any command works in the dashboard: its output goes to the log. A tool that wants more (a
progress bar, steps, live model output, a clean pause) talks to the dashboard through three
environment variables, all absent outside the dashboard: the tool must work without them.

| Variable | Use |
|---|---|
| `BENCH_EVENTS` | number of a file descriptor (the write end of a pipe) where the tool writes events |
| `BENCH_STOP` | path of the job's `.stop` file: when it exists, stop cleanly after the current unit of work |
| `BENCH_LEVEL` | not set by the dashboard: a script that announces its own steps sets it for the tools it starts, so that their steps go under its own (`BENCH_LEVEL=1 ./bench.py run …`) |

### Events

One JSON object per line, with a `t` key. Write each line with a single `write()` of less
than 4 KiB, so that it reaches the pipe in one piece. If the write fails (the dashboard
closed), stop sending and carry on. Lines that are not JSON are ignored, and so are unknown
events.

| `t` | Fields | Effect |
|---|---|---|
| `start` | `total` (int), `unit` (e.g. `tasks`), `model` | starts the job's progress bar and resets `done` to 0; saved to `infos.json` |
| `planned_steps` | `list` of `{label, level}` | steps shown as waiting, after the current position |
| `step` | `label`, `level` (default 0) | opens a step; at level 0 it is also the label of the progress bar |
| `step_end` | `state` (`done`, `failed` or `stopped`; default `done`), `detail` (short, e.g. `3/4 checks`), `level` (optional) | closes a step |
| `advance` | `done` (int, the total done, not an increment) | progress |
| `measure` | | the model is loaded: time estimates start from here, so the loading time does not count in the average |
| `call` | `title`, `tokens` and `seconds` (optional) | a model call starts: a new page in the "model output" tab. A tool that sends the text whole, once the call is over, gives the `tokens` generated and the `seconds` it took: these are shown instead of what is counted on arrival, and the "Generation" chart ignores the page. `tokens` 0: a page that is not a model's text, shown without figures |
| `stream` | `kind` (`reasoning` or `answer`), `text` | a piece of the model's output, shown live |
| `resume` | `command` | the tool stops on a pause request; this shell command resumes it (saved to `infos.json`) |
| `end` | | end of the progress (informative) |

Rules:

- `advance` and `measure` are ignored before `start`; the other events work without it.
- **Steps.** `step` closes, as `done`, every open step of the same or a deeper level, then
  opens the new one. If an announced step with the same label and level comes later under
  the same parent, it starts in its place and the announced steps before it become `skipped`.
  `step_end` without `level` closes the deepest open step; with `level`, the step of that
  level, deeper ones closing as `done`. When the job ends, steps still open take its state;
  announced steps that never started disappear if the job succeeded, and become `skipped`
  otherwise.
- **Levels.** The dashboard does not apply `BENCH_LEVEL`: a tool that honours it adds it to
  the `level` of `step`, `planned_steps`, and `step_end` when it gives one (the Python
  API does).
- **Pause.** When the `BENCH_STOP` file exists: finish the current unit of work, save what
  is done, send `resume` with a command that continues from there, print that command too
  (for the log and for runs outside the dashboard), and exit with code 0. The job becomes
  `paused`. A tool with nothing to save can simply ignore the file.
- **Stop.** On a stop (`x`, `--cancel`), the process group receives SIGINT: let Python's
  `KeyboardInterrupt` end the tool, or handle SIGINT to save state and exit within 10 s.

### From Python

```python
from benchlib.console import ProgressReporter

with ProgressReporter(total=len(items), unit="items", model=model) as prog:  # sends start
    if not prog.load(base_url, model):        # loading step, then measure
        return 1
    prog.plan_steps([(f"item {i}", 0) for i in items])
    for i in items:
        if prog.pause_requested():
            prog.pause(f"./my-tool.py --model {model} --resume {state_file}")
            return 0
        prog.step(f"item {i}")
        answer = client.chat(base_url, model, messages, received_text=prog.receiver)  # live output
        prog.finish_step(ok, "2/3 checks")
        prog.write(f"item {i}: {'ok' if ok else 'failed'}")   # a result line in the log
        prog.advance()
```

| Method | Effect |
|---|---|
| `ProgressReporter(total, unit, model=, hardware=True)` | context manager: sends `start` on entry and `end` on exit. In a terminal, draws a progress bar with hardware use (with `rich`; `BENCH_DISPLAY=simple` turns it off) |
| `step(label, level=0)` | `step` |
| `plan_steps([(label, level), …])` | `planned_steps` |
| `finish_step(successful=True, detail="", level=None)` | `step_end` |
| `advance(n=1)` | `advance` |
| `load(base_url, model)` | a loading step: has llama-swap load the model, then sends `measure`; False if it failed |
| `receiver` | pass it to `client.chat(received_text=…)`: sends `call` and `stream` (None when nobody watches, and the call is then made in one block) |
| `write(text, error=False)` | prints a result line without breaking the progress bar |
| `pause_requested()` | whether the `.stop` file exists |
| `pause(resume_cmd)` | prints the resume command and sends `resume` |

For events only, without the progress bar: `benchlib.console.Events().send(t, **fields)`
(it applies `BENCH_LEVEL`). `client.chat` streams by default; `BENCH_STREAM=0` turns
streaming off for a server that misbehaves.

### From a shell script

```sh
tools/step.py "qwen35-9b, 6 tasks"          # opens a step (level 0)
tools/step.py --level 1 "pass 2"           # nested step
tools/step.py --end "9/16"                  # closes the level-0 step, success
tools/step.py --end --failed "code 1"       # ... failure
BENCH_LEVEL=1 ./bench.py run …              # the run's steps go under the script's
```

`--end` closes a level (0 by default), not the deepest step: the steps a tool opened
below are closed with it. Without a dashboard, `tools/step.py` does nothing.

### From any language

Write the JSON lines to the descriptor, and check the file:

```sh
[ -n "$BENCH_EVENTS" ] && printf '%s\n' '{"t":"step","label":"build","level":0}' >&"$BENCH_EVENTS"
[ -n "$BENCH_STOP" ] && [ -e "$BENCH_STOP" ] && { echo "paused"; exit 0; }
```

```js
const fd = Number(process.env.BENCH_EVENTS);
const send = (t, f = {}) => { if (fd) try { require("fs").writeSync(fd, JSON.stringify({t, ...f}) + "\n"); } catch {} };
```

### Making a tool use the GPU queue

Give it a `--model` option (the bench's convention), or submit it with `--gpu`. To have the
dashboard recognise a new tool by name, add a pattern to `GPU` in your local extensions
(next section).

## Extending the dashboard

For changes to the dashboard itself. Its logic has no user interface and is tested on its own:

| Part | Where |
|---|---|
| queue, batches, processes, requests and orders, events, steps, resume | `benchlib/jobs.py` (no Textual) |
| user interface: list, tabs, keys, curves | `dashboard.py` |
| the terminal: widget (pyte) and its session daemon | `benchlib/terminal.py`, `benchlib/terminal_session.py` |
| progress, events and pause on the tool side | `benchlib/console.py` |
| the "Description" tab | `benchlib/description.py`: `describe(command)` returns `(title, lines)` sections; `bench.py run` is described (tasks, checks, models, usual duration), so are the commands your local extensions describe; other commands are shown as they are |
| llama-swap: start, stop, readiness, loaded model | `benchlib/llamaswap.py` |
| your own tools (GPU patterns, resume, older calls, descriptions) | `local_extensions.py` (yours, ignored by git), loaded by `benchlib/extensions.py` |
| outside tools | `tools/submit.py`, `tools/status.py`, `tools/step.py` |
| tests | `tests/test_jobs.py` (queue, batches, requests, orders, resume), `tests/test_evaluate.py` (pause and resume of a tool) |

How to add:

- **A new kind of request or order** (a new field, a new suffix in `requests/`): read it in
  `Jobs.poll_requests()` or `_collect_orders()`; add a name to `CAPABILITIES` in
  `benchlib/jobs.py`; make the writer (`tools/submit.py`) check that name in
  `capabilities.json` and exit with 4 otherwise; document it on this page; test it in
  `tests/test_jobs.py`. Without the capability check, a dashboard started before the change
  would silently misread the request.
- **A new event:** handle it in `apply()` in `benchlib/jobs.py` (unknown events are
  already ignored, so old dashboards stay safe); if it must survive the session, save it in
  `infos.json` (`save_infos`), which is read back with the jobs of earlier sessions; add a method to
  `ProgressReporter` in `benchlib/console.py`; document it in the events table.
- **Your own tools, without touching the bench** (they stay private): write
  `local_extensions.py` at the root (ignored by git) with a function `register(ext)`; it
  receives `benchlib/extensions.py` and adds to its lists `GPU` (patterns of GPU jobs),
  `RESUMES` (`f(job) -> resume command`), `CALLS` (`f(job) -> model calls` of older jobs)
  `DESCRIPTIONS` (`f(words, opt) -> sections` of the Description tab) and `RUN_DONE`
  (`f(args, summary, results_path)`, called at the end of each `bench.py run`: to attach
  results to your own ticket tool, with `--ticket ID` passed in `args.ticket`). For example:

  ```python
  def register(ext):
      ext.GPU.append(r"(^|/)mytool\.py\b")
  ```
- **A tool of the bench recognised as a GPU job:** extend `USES_GPU` in `benchlib/jobs.py`.
- **Automatic resume of a stopped tool** (the way `bench.py run` resumes from its results
  file): add a rule to `resume_command()`. Prefer the `resume` event when the tool can
  announce its resume command itself.
- **A description:** add a branch to `describe()` in `benchlib/description.py`; it must read
  files only (no network) and never raise into the interface.
- **A key:** a `Binding` and an `action_…` method in `dashboard.py`; add actions that start,
  stop or write to `DRIVING_ACTIONS`, so that a read-only dashboard refuses them.

Keep the file formats backward compatible (new fields optional, old ones kept), since jobs
of earlier sessions are read again, and run `python3 -m unittest discover -s tests -t .`
(queued with `--gpu` if a run is going).

## Keys

`F1` passes the keyboard from the terminal to the job list and back. While the terminal has
it, every key goes to the terminal except the function keys and `Ctrl+Q`, which stay the
dashboard's.

| Key | Where | Effect |
|---|---|---|
| `F1` | | terminal ↔ job list (leaves full screen, since the list is hidden there) |
| `F10`, `Shift+F1` | | terminal full screen ↔ the layout (`Shift+F1` for a terminal emulator that keeps `F10` for its menu) |
| any key, mouse wheel | terminal | to the shell; the wheel scrolls back (5 000 lines), or goes to the program with the clicks when it asked for the mouse (Claude Code does) |
| `Enter` | list | write `tools/submit.py '<the job's command>'` at the terminal's prompt, without running it |
| `x` | list | cancel or stop the job (on a batch: the whole batch) |
| `p` / `r` | list | pause / resume |
| `Del` | list | remove a finished job from the list (its files stay) |
| `→` / `←` | list | show / hide a job's steps |
| `[` / `]` | | previous / next model call |
| `F5`, `F6`, `F7`, `F12` | | tabs: model output, job log, llama-swap log, description |
| `PgUp` / `PgDn` | | scroll the current tab |
| `F8` / `F9` | | open the log in `less` / copy it (xclip) |
| `Ctrl+L` | | remove every finished job from the list |
| `Ctrl+T`, `Ctrl+B` | | sort, layout (list or table) |
| `F2` / `F3` | | restart llama-swap / unload the model (refused while a GPU job runs) |
| `F4` / `Shift+F4` | | next / previous theme |
| `Ctrl+Q` | | quit: stops the jobs and llama-swap, keeps the queue |

## Good practice for agents

- Submit, don't run: GPU jobs must go through the queue, one model at a time.
- Never change the engine configuration (llama-swap) while a GPU job runs: submit the
  change as a job with `--gpu`, so it happens between two runs
  (`tools/llama-swap-entry.py` does the edit safely).
- To summarise what ran: `tools/batch-summary.py --batch <id>` or `--since <date>`, `--json`.
- Read logs and `tools/status.py --json` instead of asking the user to paste output.
- Cancel or pause only the jobs you submitted, unless the user asks.
- After `--pause`, wait for the job to become `paused` and report its resume command.
- Exit code 4 from `submit.py` means the user must restart the dashboard: ask them to do
  it between two jobs (`Ctrl+Q` stops the running job).
