# Framing a test and choosing models for your hardware

*Version française : [framing.fr.md](framing.fr.md). To be guided step by step by an AI
assistant instead, paste [framing-prompt.md](framing-prompt.md) into it.*

A test answers **one question**: "which of these models should I use for PHP work?", "is
quantization Q4 good enough compared to Q8?", "does engine X really go faster than engine Y
without losing quality?". Write the question down first. Everything else follows from it.

## 1. What the bench measures

Each task gives a model a real file and asks for a change, or asks it to write a file.
The answer is then **checked by running code** (PHP and Node scripts, linters, tests), not
judged by another model. A failed check is sent back to the model, which may correct
itself (`retries`, 2 by default).

For each task and each pass, the results record:

| Figure | Meaning |
|---|---|
| passed | the checks pass in the end |
| first pass | they pass at the first answer, with no correction |
| attempts | answers needed |
| failure | why it failed: `format` (unusable answer), `truncated` (cut at `max_tokens`), `server` (HTTP error), or the check that failed |
| speeds | prompt processing and generation, in tokens/s |

Public task families: `php-edit` (change existing PHP), `php-create` (write a Symfony
class), `front` (JavaScript, jQuery, Vue). `./bench.py list` shows them all.

## 2. The frame of a test

| Choice | What to decide | Advice |
|---|---|---|
| **Tasks** | `families` or `tasks` | All of them to rank models; one family when only that language matters to you. |
| **Passes** | `runs` | 1 for a first idea, 3 for figures worth comparing. Seeds 1, 2, 3 are used, so two models get the same draws. |
| **Sampling** | `sampling` | `neutral` sends the same neutral settings to every model, which makes a fair comparison. Leave it out to use each server's own settings. |
| **Answer length** | `max_tokens` | 8192. A model that "thinks" before answering needs more, or its reasoning must be turned off on the server (see §6). |
| **Corrections** | `retries` | 2 by default; keep the same value for every model compared. |
| **Context** | on the server (`-c` for llama.cpp) | 16k is enough for the public tasks (prompts under 2k tokens plus the answer and the corrections). |

Change **one thing at a time**. To compare two quantizations, keep the engine, the context,
the sampling and the tasks identical. Otherwise the results cannot say what made the
difference.

## 3. Writing it as a profile

Copy `profiles.example.toml` to `profiles.toml`. A profile is the frame, written once:

```toml
[defaults]
base_url = "http://localhost:8080/v1"
max_tokens = 8192
sampling = "neutral"

[profile.php]
description = "PHP tasks, three passes"
families = ["php-edit", "php-create"]
runs = 3

[batch.php-quants]
description = "Q4 against Q8 on PHP"
steps = [
  { profile = "php", model = "mymodel-q4" },
  { profile = "php", model = "mymodel-q8" },
]
```

```sh
./bench.py profiles                       # what is defined
./bench.py profiles --show php            # the full command it expands to
./bench.py run --profile php --model mymodel-q4
./bench.py run --profile php --model mymodel-q4 --runs 1   # typed options win
./bench.py batch php-quants               # queues every step in the dashboard (dashboard.py)
./bench.py report                         # the comparison table
```

The profile name and the options it gave are stored with every result, so a result can be
re-read later even if `profiles.toml` has changed.

## 4. Choosing models for your hardware

### The memory budget

A model must hold in memory together with its context (the KV cache):

- **Dense models** (every weight is used for every token): the whole file should fit in
  **VRAM**, with 1–2 GB left over for a 16k–32k context. When part of it has to sit in
  system RAM, speed drops by a factor of 3 to 10.
- **Mixture-of-experts models** (MoE, e.g. "35B-A3B": 35 billion weights, 3 billion active
  per token): the experts can stay in **system RAM** and only the rest goes to the GPU
  (llama.cpp: `--n-cpu-moe N`, or `--fit on`). What has to fit is **VRAM + RAM ≥ file size
  + context + 3–4 GB for the system**. Speed then depends on RAM bandwidth, and stays usable
  because few weights are read per token.
- **Do not let the system swap.** A model that spills into swap becomes 10–30 times slower
  and its speed figures mean nothing. With llama.cpp, add `--cache-ram 0`: its prompt cache
  (8 GB by default) can push the model's weights out of RAM on long runs.

### Quantization

The file size is roughly *billions of parameters × bits per weight ÷ 8* GB.

| Quantization | Bits / weight | Use |
|---|---|---|
| Q8_0 | 8.5 | small models (≤ 14B) when they fit |
| Q6_K, Q5_K_M | 6.6, 5.7 | good compromise |
| Q4_K_M, IQ4_XS, MXFP4 | 4.3–4.8 | the usual choice for large models |
| below 4 bits (IQ3, Q3, Q2) | 2.5–3.5 | only when nothing else fits; quality drops, check it |

A bigger model in Q4 generally beats a smaller one in Q8 at the same file size, but the bench
is the place to check it for your tasks.

### Speed and time

Without reasoning, a public task takes about **15 seconds at 35 tokens/s**: a full pass
(12 tasks) takes 3–5 minutes, three passes 10–15 minutes. A model that reasons first can
take ten times longer.

Below about **10 tokens/s**, a full bench takes hours. Run the `smoke` profile to see whether
the model answers properly, then decide.

### Reference measurements

RTX 3060 12 GB, 16 GB of RAM, i3 processor, December 2026, median generation speed
measured by the bench (32k context, no reasoning):

| Model | Type | File | Engine | Speed |
|---|---|---|---|---|
| gpt-oss-20b MXFP4 | MoE 21B-A3.6B | 12 GB | llama.cpp | 54 t/s |
| Qwen3.6-35B-A3B UD-Q4_K_XL | MoE 35B-A3B | 23 GB | llama.cpp, experts in RAM | 32 t/s |
| Qwen3.5-9B Q8_0 | dense 9B | 9.5 GB | llama.cpp | 34 t/s |
| GLM-4.7-Flash UD-Q5_K_XL | MoE 30B-A3B | 22 GB | llama.cpp, experts in RAM | 22 t/s |
| Gemma-4-12B Q6_K | dense 12B | 9.8 GB | llama.cpp | 16 t/s |

On this machine, MoE models with about 3 billion active weights in 4 or 5 bits give the
best balance between quality and speed; dense models must stay under ~10 GB.

## 5. Plugging in an engine

The bench talks to any server with an **OpenAI-compatible API** (`/v1/chat/completions`).
Give its address as `base_url`:

| Server | `base_url` |
|---|---|
| llama-swap (recommended) | `http://localhost:8080/v1` |
| llama.cpp `llama-server` alone | `http://localhost:8080/v1` |
| Ollama | `http://localhost:11434/v1` |
| LM Studio | `http://localhost:1234/v1` |
| vLLM | `http://localhost:8000/v1` |

**llama-swap** is the recommended way, because it starts any engine on demand from a
command line written in its `config.yaml`, and switches between models by name. Any program
that serves the OpenAI API can be an entry (llama.cpp, a fork of it, vLLM, a custom engine):

```yaml
models:
  "mymodel-q4":
    cmd: >
      llama-server --port ${PORT} --cache-ram 0
      -m /models/MyModel-Q4_K_M.gguf -c 16384 -fa on
  "mymodel-custom-engine":
    cmd: /opt/engine/serve --port ${PORT} --model /models/mymodel
    checkEndpoint: /v1/models
```

With llama-swap, the bench also records the exact command of the engine with each result.
The speeds are exact with llama.cpp and its forks (they report their own timings); with
other servers they are estimated from the total time, prompt included.

Never edit the llama-swap configuration while a run is going: llama-swap reloads it and
restarts the model. `tools/llama-swap-entry.py` edits it safely, between two runs (see
[setup.md](setup.md#3-llama-swap)); `llama-swap.example.yaml` is a starting point.

## 6. Checks before trusting a result

Run the `smoke` profile on every new model or engine and read the answers (in `results/`):

- **Many `truncated` failures**: the model spends its whole budget reasoning. Turn reasoning
  off on the server (llama.cpp: `--reasoning-budget 0`; some models need a template option
  instead) or raise `max_tokens`. Check that the switch really works: some engines ignore it.
- **`server` failures (HTTP 400)**: the prompt does not fit the context. Raise `-c`.
- **Wrong file names, letters missing in words copied from the prompt**: the engine may be
  feeding the model a damaged prompt. Compare with the same model on llama.cpp before
  blaming the model.
- **Speeds that fall during a run**: the system is swapping. See §4.
