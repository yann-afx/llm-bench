# Working on llm-bench: instructions for AI coding agents

This file is for an AI coding agent (Claude Code, Codex, Aider, Cursor...) that a user has
opened in this repository to run the bench for them. Read it before acting. The user's
instructions always come first.

## What the bench is

llm-bench measures how well **local** language models do real web-development work. A task
gives a model a file of a real project and asks for a change; the answer is applied to a
throw-away copy (the sandbox) and **checked by running code**: syntax, the project's own
tests, and a check script written for the task. A failed check is sent back to the model,
which may correct itself. Results are JSON lines in `results/<model>/<date>.jsonl`.

| Thing | Where |
|---|---|
| Tasks shipped with the bench | `tasks/<family>/*.toml`, `checks/`, `solutions/`, `fixtures/<terrain>/` |
| Private terrains (the user's own projects) | `terrains/<name>/`, same layout, ignored by git |
| Named test frames | `profiles.toml` (copy of `profiles.example.toml`) |
| Engines and models | the llama-swap configuration (any OpenAI-compatible server works) |
| Dashboard and its queue | `./dashboard.py`; queue and job logs in `.dashboard/` |
| Guides | `docs/setup.md`, `docs/framing.md`, `docs/terrain.md` |
| The user's notebook: state, next steps, decisions | `notebook/` (created by `./bench.py notebook`, ignored by git) |
| Tool watch: engines, models and tools followed | `watch.toml` (copy of `watch.example.toml`), reports in `results/watch/` |

## At the start and at the end of a session

1. Read `notebook/HANDOFF.md` and `notebook/decisions.md` if they exist (otherwise suggest
   `./bench.py notebook` to the user), then `tools/status.py`: what is running and queued.
   If `watch.toml` exists, run `./bench.py watch list`: a `●` marks a change not yet looked
   at (see "Tool watch" below).
2. Follow the decisions recorded there; if one seems wrong, say so, but do not reverse it.
3. Before you stop, propose an update of `notebook/HANDOFF.md` (state, results worth knowing,
   next steps, what waits for the user) and add the decisions taken to `notebook/decisions.md`,
   with why and who decided. Write them once the user agrees.

Tickets are optional. If the user tracks work in a ticket tool, follow their instructions
for it; otherwise the notebook is the reference, and nothing in the bench needs tickets.

## Commands

```sh
./bench.py list                                  # tasks and whether their terrain is ready
./bench.py selftest [--family F] [--task T]      # validates tasks without a model
./bench.py profiles [--show NAME]                # named test frames
./bench.py run --profile NAME --model MODEL      # a run (typed options win over the profile's)
./bench.py batch NAME                            # queue a batch in the dashboard
./bench.py report                                # comparison table (results/report.md)
./bench.py terrain new NAME --from DIR           # private terrain from one of the user's projects
./bench.py terrain list
./bench.py notebook                              # creates notebook/ from docs/notebook/
./bench.py watch [--due] | watch list | watch seen NAME   # tool watch (docs/watch.md)
./understanding/evaluate.py --profile NAME --model MODEL   # understanding questions
python3 -m unittest discover -s tests -t .       # the bench's own tests
```

To launch work, **queue it in the dashboard** when it is open, rather than running it
yourself. The dashboard's file API is described in `docs/dashboard-api.md`; the two tools
you need:

```sh
tools/status.py [--json]                   # running job and its progress, queue, last jobs
tools/submit.py "<command>"                 # queue a job (--position 1: first; --gpu: GPU
                                             # queue without --model, e.g. a selftest)
tools/submit.py --pause <id>                 # clean pause after the current task
tools/submit.py --cancel <id>                # cancel a waiting job, or stop a running one
```

To analyse what ran, and to change the engine configuration:

```sh
tools/batch-summary.py --since 2026-12-12      # per job: state, score, failure kinds, speeds
tools/batch-summary.py --batch <id> [--json]  # the jobs of one batch
tools/runs-history.py import             # SQLite base of every run (connaissances/runs.db)
tools/runs-history.py sql "SELECT …"     # then query it (schema: … schema)
tools/llama-swap-entry.py list             # entries of llama-swap.yaml
tools/submit.py --gpu "tools/llama-swap-entry.py add NAME --cmd '…'"
                                             # add / edit / remove an entry, between runs
tools/gguf-template-check.py MODEL.gguf [--upstream ORG/REPO]   # chat template of a new GGUF
```

You may be running in the dashboard's own terminal (`BENCH_TERMINAL=1`): the user then
watches the queue beside you. A command you run there directly is **not** a dashboard job;
queue work with `tools/submit.py` all the same.

Jobs that use a model (`--model` or `--profile` in the command, or `--gpu`) run one at a
time; the dashboard shows the model's output live. Each job writes
`.dashboard/jobs/<id>.log`: read it there instead of asking the user to paste output. A job
ends with `# exit code N, <state>, duration S s`.

## Rules learned the hard way

1. **Never edit the llama-swap configuration while a run is going**: llama-swap reloads it and
   restarts the model, and the run fails. Queue the change as a dashboard job, so that it
   happens between two runs: `tools/submit.py --gpu "tools/llama-swap-entry.py …"`
   (try it first with `--dry-run`, which writes nothing). The tool refuses to write while
   the dashboard is open, unless the dashboard runs it.
2. **Do not run CPU-heavy commands during a run** (selftest, the full test suite, builds): they
   distort its speed figures. Queue them too; `BENCH_FAST_TESTS=1` skips the slow test.
3. **Check a new model or engine with the `smoke` profile before a long run**, and read the
   answers, not only the score:
   - many `truncated` failures: the model reasons until `max_tokens` runs out; turn reasoning off
     on the server, and check that the switch really works (some engines ignore it);
   - `server` failures with HTTP 400: the prompt does not fit the context;
   - file names or words copied wrong from the prompt: the engine damages the input; compare
     with llama.cpp before blaming the model;
   - speeds that fall during a run: the machine is swapping (with llama.cpp, `--cache-ram 0`).
4. **Change one factor at a time** when comparing, keep `sampling = "neutral"` for every model,
   and use 3 passes (`runs = 3`) before concluding: one task of difference on one pass means
   nothing.
5. **A failed check is information, not something to fix in the check.** Never weaken a check
   or a task to make a model pass. If a check is wrong, say so and fix it with `selftest`.
6. **Pause and stop only what you started.** The dashboard pauses a job with the file
   `.dashboard/jobs/<id>.stop` (`bench.py` stops after the current task and prints a resume
   command). Ask the user before cancelling their jobs.
7. **Private terrains stay private.** Never copy anything from `terrains/` into the tracked
   tree, a commit, an issue or a message to an outside service.
8. Report what you did, what you checked and what you did not, including your own mistakes.

## Tool watch

`./bench.py watch` checks the engines, models and tools of `watch.toml` (GitHub releases,
npm, PyPI, Hugging Face repositories and authors) and writes `results/watch/<date>.md`. For
each change it reports, until the user marks it with `./bench.py watch seen NAME`:

1. Read the release notes or the new repositories (the link is in the report).
2. Judge the change against the item: what it is used for (`note`, `llama_swap`), or why it
   was set aside (`reason`) and what would make it worth a new look (`revisit_if`). Say
   plainly when nothing relevant changed.
3. If it is worth it, prepare a trial and show it to the user, without running anything:
   what to install or download (versions, sizes), the llama-swap entry to add or change
   (`tools/llama-swap-entry.py … --dry-run`), and the trial commands of the report (the
   `smoke` profile, or the user's `trial_profile`). Before the first launch of a downloaded
   GGUF, run `tools/gguf-template-check.py` on it: a repackaged model can hide orders or a
   shell command in its chat template (December 2026). Queue them only once the user agrees,
   and the llama-swap change as a `--gpu` job, between two runs (rule 1).
4. Once the user has decided, mark the item as seen, and update `version`, `status` or
   `revisit_if` in `watch.toml` if the decision changes them.

The report may end with a **Discovery** part (`[discover.*]` of `watch.toml`): models and
engines the user has not tried, found by topic. Triage it: keep the few candidates that fit
`[machine]` and the user's work (an engine for their GPU, a family new to them, a
quantization of a family they use that changes size or quality), say in one line why each
one is worth a trial, and drop the rest without listing it. Claims measured only by their
author stay claims: say so. Each find appears in one report only, so triage it then.

The check only reads public pages; it sends GITHUB_TOKEN and HF_TOKEN when they are set.

## Typical missions

The user may hand you one of these prompts; each one describes the mission step by step:

- `docs/framing-prompt.md`: frame a test and choose the models for the user's hardware;
- `docs/terrain-prompt.md`: build a private terrain from one of the user's projects;
- `docs/campaign-prompt.md`: run a comparison and analyse the results.
