# llm-bench

DISCLAIMER: fully VibeClauded.

*English · [Français](README.fr.md)*

A bench that compares local language models on real web-development work, on a machine with
12 GB of VRAM (tested on an RTX 3060 12 GB). It answers one question: **which model fits which
role**, with measurements. It can also serve as a before/after measure for fine-tuning.

Python 3.11+, no dependency. The bench talks to any OpenAI-compatible API (llama-server,
llama-swap, Ollama, LM Studio, vLLM).

![The dashboard during a run: queue, terminal, machine curves, progress and the model's live output](docs/images/dashboard-run.png)

*The dashboard during a run of the public tasks (gpt-oss-20b, RTX 3060). On the left, the
queue and, under it, the terminal, where your AI coding agent can run beside the queue (here
`tools/status.py`); on the right, the machine curves, the progress and what the model is
writing, live.*

## With your AI agent

The bench is made to be driven by an AI coding agent (Claude Code, Codex, Aider, Cursor...)
opened in this folder, for example in the dashboard's terminal, where you watch it work next
to the queue: [AGENTS.md](AGENTS.md) explains the bench and its rules to it. Then give it the
prompt of the mission:

| Mission | Guide | Prompt for the agent |
|---|---|---|
| Frame a test and choose models that fit your hardware | [framing.md](docs/framing.md) | [framing-prompt.md](docs/framing-prompt.md) |
| Build a private terrain from one of your projects | [terrain.md](docs/terrain.md) | [terrain-prompt.md](docs/terrain-prompt.md) |
| Run a comparison and analyse the results | - | [campaign-prompt.md](docs/campaign-prompt.md) |
| Follow your engines, models and tools, and try what changes | [watch.md](docs/watch.md) | [AGENTS.md](AGENTS.md), "Tool watch" |

The agent drives the dashboard through files: [docs/dashboard-api.md](docs/dashboard-api.md)
(submit, cancel, pause, read the state and the logs, report progress). It analyses runs with
`tools/batch-summary.py` and `tools/runs-history.py`, and changes the engine configuration
between two runs with `tools/llama-swap-entry.py`.

From one session to the next, you and your agent keep a notebook: `./bench.py notebook`
creates `notebook/HANDOFF.md` (where we are, next steps) and `notebook/decisions.md`
(decisions and rules, with their reason) from the templates in
[docs/notebook/](docs/notebook/README.md). The folder is not published; the agent reads it at
the start of a session and proposes an update at the end.

## What is measured

Each task asks the model to write or change **one file**, like one step of a plan. The bench
applies the answer to a throw-away copy of the terrain, runs the checks, and on failure sends
the errors back to the model (two corrections by default).

| Family | Terrain | Mode | Tasks |
|---|---|---|---|
| `php-edit` | fake legacy project, home-made framework | search/replace blocks | 4 |
| `php-create` | fresh Symfony 7.4 | whole file | 3 |
| `front` | plain JS, jQuery, Vue 3, Gutenberg, Twig + Bootstrap 5 | both | 5 |

Per model and per family, the report gives: pass at the first answer, final pass, number of
attempts, share of blocks applied unchanged, generation and prompt-reading speeds, VRAM and
RAM peaks, average time.

Each task has a **hidden check** that tests the real behaviour. When it fails, the model
gets what a developer would get in real life: what still does not work (the `FAIL:` lines of
the check, as a user would report them) and the PHP errors of the project's code. It never
sees the check itself.

## Installation

Prepare the machine first (NVIDIA driver, CUDA, llama.cpp, llama-swap, models, and optionally
gpu-unlock): [docs/setup.md](docs/setup.md) ([Français](docs/setup.fr.md)). Then the terrains
of the tasks:

```bash
# Front terrain
(cd fixtures/front && npm install)

# Symfony terrain (Composer required)
fixtures/symfony-skel/setup.sh

# The legacy terrain only needs PHP and pdo_sqlite.
# Global PHPStan is optional: if it is in the PATH, it becomes a gate of the legacy terrain
# (configured by fixtures/legacy-maison/phpstan.neon, the project having no autoload).
composer global require phpstan/phpstan

./bench.py selftest
```

`selftest` validates the bench itself, without a model: every untouched terrain must fail the
checks, every reference solution must pass them. **Run it after any change to a task.**

## Usage

```bash
./bench.py list
./bench.py run --model executor-7b                    # the whole bench
./bench.py run --model executor-7b --family php-edit  # one family
./bench.py run --model executor-7b --runs 3           # 3 passes, seeds 1 to 3
./bench.py report                                     # results/report.md
```

`--model` is the model name as llama-swap exposes it; `--base-url` defaults to
`http://localhost:8080/v1`. Twelve tasks in one pass is little: a difference of one task
between two models means nothing. Use `--runs 3` at least before concluding, knowing that at
the default temperature (0.15) the passes repeat almost identically: they confirm stability,
they do not enlarge the sample.

Each `run` writes a file in `results/<model>/`, and `report` reads every file of `results/`.
An interrupted run leaves a partial file: resume it with
`./bench.py run … --resume results/<model>/<file>.jsonl` (same options; tasks already recorded
are skipped), or delete it before running again, otherwise its tasks count twice. In the
dashboard, `p` pauses a run after the current task and `r` resumes it. Each attempt records
the model's answer (`answer`), its reasoning (`reasoning`; empty for a model run without
reasoning) and the output of the failed gates (`gate_output`), to analyse failures.

The "Failure causes" table gives the path of each failure, attempt by attempt
(`behaviour → format → format`): the retained reason is the one of the last attempt, and a
"format" failure often hides an earlier block on a check (flagged under the table).

Two options change the protocol. Their results appear as a separate configuration
(`qwen35-9b +recall +handoff`), never mixed with the others:

- `--recall`: each retry of a block-mode task gives the original file again, and quotes the
  beginning of the SEARCH parts that were not found;
- `--handoff`: a stuck model writes a `BLOCKED` block (goal, attempts, error, hypothesis,
  what is missing, question) meant for the planner. It may do so on its own; the bench also
  asks for it, in place of the last retry, when the same check fails twice in a row, when the
  format is missed twice in a row, or when the answer is truncated. Same number of calls as a
  normal run. `./bench.py handoffs` reads the blocks back, and `report` adds a calibration
  table (flagged, spontaneous, silent failures, complete blocks).

### Model server

`llama-swap.yaml` describes the bench's models. The dashboard (below) starts and stops it by
itself. Without the dashboard, start it in a separate terminal during runs (127.0.0.1: not
reachable from the local network):

```bash
llama-swap --config ~/llm-bench/llama-swap.yaml --listen 127.0.0.1:8080
```

Reasoning models are tuned in that file: `--reasoning-budget 0` turns off the reasoning of
Qwen models, `--chat-template-kwargs '{"reasoning_effort": "low"}'` reduces that of gpt-oss
(which cannot turn it off). A model that reasons consumes its answer tokens: use
`--max-tokens 8192` with `run`.

For a MoE model, `--n-cpu-moe` sets the number of expert layers kept in RAM; recent
llama-server builds can choose it themselves with `--fit on`.

For clean VRAM measurements, shut the desktop down during a run:
`sudo systemctl isolate multi-user.target`.

### Dashboard

```bash
sudo apt install python3-textual python3-pyte   # once
./dashboard.py
```

On the left, the job list and, under it, a terminal: a real shell, where you can start a
Claude Code session (or another agent) that drives the bench before your eyes. The session
survives closing the dashboard: you find it again when reopening. F1 passes the keyboard
from the terminal to the list and back; F10 (or Shift+F1) shows the terminal full screen and
puts it back; the F keys remain the dashboard's.
Submit jobs from the terminal with `tools/submit.py "<command>"` (e.g.
`tools/submit.py "./bench.py run --profile full --model qwen35-9b"`): a command run directly
in the terminal does not go through the queue. Commands that contain `--model` go through a
GPU queue (one at a time); the others start at once. On the right: llama-swap and the loaded
model, GPU / VRAM / RAM / CPU / tokens/s / temperature curves, the progress of the selected
job, and in tabs the model's live output (F5), the job's log (F6) and llama-swap's log (F7).
Several commands given to one `tools/submit.py` form a batch: they run in order, each after
the success of the previous one (the rest is cancelled at the first failure).
F4 / Shift+F4 change the theme (remembered; "lavender", "paper" and "mist" are soft light
themes specific to the bench), F8 opens the log in `less` (mouse selection, q to come back),
F9 copies it (xclip). In the list: x stops, p pauses, r resumes, Del removes, Enter writes
the job's command in the terminal, ready to be submitted again; F2 restarts llama-swap, F3
unloads the model, Ctrl+B changes the layout, Ctrl+T the sort, Ctrl+Q quits (stops the jobs
and llama-swap). The list shows again the last 50 jobs of earlier sessions, to read their
logs. State and logs: `.dashboard/`.

![The "table" layout (Ctrl+B): one row per job, with start, duration, progress, model and result](docs/images/dashboard-list.png)

*The "table" layout (Ctrl+B): one row per job, with its progress and result, the terminal as
a band under the list (F10: full screen), and the description of the current run (F12).*

## Adding a task

1. `tasks/<family>/<id>.toml`: terrain, mode (`whole`, `blocks`, or `files` for a blind task: see docs/terrain.md), target file, context
   files, instructions, gates. In `whole` mode, the current content of the target is not
   shown to the model: to rewrite an existing file, add it to `context` too.
2. `checks/<id>.php` or `.mjs`: the hidden check, run with the sandbox as the working
   directory. Exit code 0 = pass.
3. `solutions/<id>.txt`: a correct answer, in the format expected from the model.
4. `./bench.py selftest --task <id>`.

A gate can carry `requires = ["binary"]` (ignored if the tool is missing) and
`feedback = false` (the model only gets its `FAIL: ...` lines and the PHP errors of the project's code).

A task can declare `prerequisites = ["other-task"]`: the reference solution of those tasks is
applied to the sandbox before starting. Useful when one fix assumes another, in another file.

To plug in a real project as a terrain: a folder in `fixtures/` with a `fixture.toml`
(`root`, `link`, `ready`, default gates), modelled on the three existing ones. To keep it
private, see [docs/terrain.md](docs/terrain.md).

## Rules to follow

- **No task or solution of the bench in a training set.** Otherwise the before/after
  fine-tuning measure is worthless.
- Do not touch a task after starting to compare models on it: add a new one.

## Known limits

- The bench measures the **executor** role (one step, one file). The planner role is not
  covered yet: the schema of the plan comes first.
- Bootstrap has no automatic check worthy of the name: the Twig task only looks for leftovers
  of version 4.
- Times include the loading of the model by llama-swap on the first task of a run.

## License

MIT (see [LICENSE](LICENSE)). The models, engines and tools mentioned keep their own licenses.
