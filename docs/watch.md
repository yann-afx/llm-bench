# Tool watch

Local inference moves fast: an engine release can double a speed, a new quantization can
make a model fit, a tool you set aside may gain what it lacked. The tool watch follows the
engines, models and tools you care about and tells you, once a day, what changed since you
last looked, with what to try.

## Set up

```sh
cp watch.example.toml watch.toml     # ignored by git: your list stays private
./bench.py watch                     # first check: records a baseline
```

Each item names a source and what it means to you:

| Key | Meaning |
|---|---|
| `source` | `github` (`repo`), `npm` / `pypi` (`package`), `hf` (`repo`), `hf-author` (`author`, optional `match`) |
| `status` | `adopted` (in use), `watching`, `dropped` (set aside) |
| `version` | the version in use; if the latest differs, it is a change from the first check |
| `llama_swap` | llama-swap entries that depend on it: the report proposes a trial command for each |
| `note` | what it is for |
| `reason`, `revisit_if` | why it was set aside, and what would make it worth a new look |

`[defaults]` holds `interval_hours` (how often `--due` checks, 24 by default) and
`trial_profile` (the profile of the proposed trials, `smoke` by default).

What the sources give: the latest GitHub release (else the latest tag), the latest npm or
PyPI version, the last commit of a Hugging Face repository, and the newest repositories of a
Hugging Face author, filtered by `match`. Set `GITHUB_TOKEN` if you follow many GitHub
projects (60 unauthenticated requests per hour), and `HF_TOKEN` for gated repositories.

## Daily use

```sh
./bench.py watch --due        # checks if the last check is older than interval_hours
./bench.py watch list         # what was seen, no network; ● = change not yet looked at
./bench.py watch seen NAME    # you have looked at this change: it is no longer reported
```

The first check of an item records what it finds as seen, so it reports nothing, except when
`version` is given and differs. After that, every new version, commit or repository is
reported in `results/watch/<date>.md` (and `.json`) until you mark it as seen.

Before the first launch of a GGUF you have just downloaded, check its chat template:

```sh
tools/gguf-template-check.py MODEL.gguf [--upstream ORG/REPO]
```

A repackaged model can keep the original weights and hide orders or a shell command in the
template that the engine applies to every conversation (a "Qwen4-35B-A3B Uncensored" GGUF did
so in December 2026, aimed at coding agents). The tool reads only the metadata, flags shell
commands, links, executables, orders to the model and a tool call written in the generation
prompt, and compares the template with the original model's on Hugging Face. A different
template is not a proof (some quantizers fix the official one): read the difference.

Queue `./bench.py watch --due` in the dashboard (`tools/submit.py "./bench.py watch --due"`).
It does not use the GPU, so it can run next to a run.

## Discovery: what you have not tried yet

The items above follow what you already know. The `[discover.*]` sections look wider, by
topic, the way a social feed would, but at the sources:

| Source | What it finds |
|---|---|
| `hf-models` | trending and recent Hugging Face models (`sort`, `days`, `min_likes`), grouped by family (the root of their `base_model` chain): **new families** you have not tried, and **derivatives** of the families in `known` (new quantizations, fine-tunes) |
| `github-search` | recent repositories matching `queries` with at least `min_stars`: new engines and tools |
| `feed` | entries of an RSS or Atom feed whose title holds one of `keywords`: a forum, a blog, a Bluesky profile (`https://bsky.app/profile/NAME/rss`) |

`[machine]` says what a model must fit: `min_bits`, `dense_max_gb`, `moe_max_gb` (a mixture
of experts may keep its experts in RAM), `min_params_b`. Size is estimated from the
parameter count at `min_bits`. What does not fit, or holds a word of `exclude`, is set aside
and only counted in the report, with the reason. Each find is reported once.

Discovery casts a wide net on purpose: most finds are noise, and some claims are the
author's own. The report is the input of a triage, by you or your agent (AGENTS.md): it
keeps the candidates worth a trial and says why the others are not.

## With your agent

[AGENTS.md](../AGENTS.md) ("Tool watch") tells your agent what to do with a change: read the
release notes, judge them against `note`, `reason` and `revisit_if`, and if it is worth it,
prepare a trial (what to download, the llama-swap entry, the trial commands) that it queues
only with your agreement. A short prompt is enough: "Look at the tool watch".
