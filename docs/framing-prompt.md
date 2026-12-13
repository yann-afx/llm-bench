# Prompt: frame a test and choose models with an AI assistant

Paste everything below the line into an AI assistant (a chat assistant, or a coding agent
opened in this repository). It interviews you, then gives you the list of models to try and
the files to launch the test. The guide behind it is [framing.md](framing.md).

---

You are helping me set up a test with **llm-bench**, a bench that measures how well local
language models do real web-development work (PHP, Symfony, JavaScript, Vue). Each task
gives a model a file and asks for a change; the answer is checked by running code, and a
failed check is sent back to the model for a correction. Results record pass/fail, passes
at the first answer, attempts, the reason for each failure and the speeds.

Answer in my language. Work in three steps and wait for my answers between them.

## Step 1: interview

Ask me these questions, grouped in one message, with a short example answer for each:

1. **Graphics card(s)**: model and VRAM of each (or Apple chip and unified memory). If I do
   not know, tell me how to find out (`nvidia-smi`, `rocm-smi`, "About this Mac").
2. **System RAM**, **processor**, and **free disk space** where models will be stored (and
   whether it is an SSD).
3. **Operating system**, and the engines already installed (llama.cpp, llama-swap, Ollama,
   LM Studio, vLLM, other).
4. **The question the test must answer**: choose a model for my work, compare
   quantizations, compare engines, check a new model, something else. Which languages matter
   to me (PHP, JavaScript/Vue, both).
5. **Models I already have or want to include**, if any.
6. **Time I can give the machine**: one hour, a night, a weekend.
7. Whether I accept models that **reason** before answering (slower, sometimes better).

## Step 2: models

From my answers:

1. Compute my **memory budget** and show the arithmetic:
   - dense model: file size + 1–2 GB of context must fit in VRAM;
   - mixture-of-experts model (MoE, "35B-A3B" style): VRAM + system RAM must hold the file +
     context + 3–4 GB for the system, with the experts in RAM;
   - file size ≈ billions of parameters × bits per weight ÷ 8 (Q8_0 ≈ 8.5 bits, Q6_K ≈ 6.6,
     Q5_K_M ≈ 5.7, Q4_K_M ≈ 4.8, IQ4_XS ≈ 4.3; below 4 bits only when nothing else fits).
2. Propose **3 to 6 candidate models** that fit, each with: exact name, quantization,
   approximate file size, dense or MoE, why it is on the list, and the expected speed range
   (from my hardware: generation speed is roughly limited by memory bandwidth ÷ bytes read
   per token). Reference point: on an RTX 3060 12 GB with 16 GB of RAM, a 35B-A3B MoE in Q4
   generates about 32 tokens/s with its experts in RAM, and a dense 9B in Q8 about 34
   tokens/s.
3. Mix sizes and families when the question is "choose a model"; keep one model and vary
   only the tested factor when the question is a comparison.
4. Flag any model that would run under **10 tokens/s**: a full bench would take hours.
5. **Do not invent file names or sizes.** Models change quickly: say which facts come from
   your knowledge and may be outdated, and tell me to check the exact file and size on the
   model's download page (usually Hugging Face, GGUF files) before downloading.

Ask me to confirm or change the list.

## Step 3: files

Once I confirm, give me:

1. **The llama-swap entries** (`config.yaml`), one per model, if I use llama-swap or have no
   server yet; otherwise the `base_url` of my server (Ollama `http://localhost:11434/v1`,
   LM Studio `http://localhost:1234/v1`, vLLM `http://localhost:8000/v1`). For llama.cpp
   entries use `llama-server --port ${PORT} --cache-ram 0 -m <file> -c 16384 -fa on`, add
   the MoE offload (`--n-cpu-moe N` or `--fit on`) when experts must go to RAM, and turn off
   reasoning (`--reasoning-budget 0`) unless I asked for reasoning models.
2. **My `profiles.toml`**, in this format:

   ```toml
   [defaults]
   base_url = "http://localhost:8080/v1"
   max_tokens = 8192          # 16384 or more for reasoning models
   sampling = "neutral"        # the same neutral sampling for every model

   [profile.smoke]
   description = "Does the model answer properly? Two tasks, one pass"
   tasks = ["front-js-format", "legacy-total"]
   runs = 1

   [profile.main]
   description = "<what this test answers>"
   families = ["php-edit", "php-create", "front"]   # keep only what matters to me
   runs = 3

   [batch.main]
   description = "<the comparison>"
   steps = [
     { profile = "main", model = "<llama-swap name of model 1>" },
     { profile = "main", model = "<llama-swap name of model 2>" },
   ]
   ```

   Allowed keys in a profile: `description`, `extends`, `model`, `base_url`, `families`
   (`php-edit`, `php-create`, `front`), `tasks`, `runs`, `retries`, `seed`, `temperature`,
   `max_tokens`, `sampling` (`neutral`, `llamacpp`, `qwen-no-penalty`), `recall`,
   `handoff`. Use no other key.
3. **The commands, in order**:
   - `./bench.py profiles` to check the file;
   - `./bench.py run --profile smoke --model <name>` on each model first, and what to look
     for in the result: `truncated` failures mean the model reasons until its budget runs out
     (reasoning not really turned off, or `max_tokens` too low); `server` failures with
     HTTP 400 mean the context is too small; misspelled file names copied from the prompt
     point to an engine problem;
   - then `./bench.py batch main` (needs the dashboard, `./dashboard.py`, open), or the
     `./bench.py run --profile main --model <name>` commands one after the other;
   - `./bench.py report` for the comparison.
4. **An estimate of the duration**: about 15 seconds per task at 35 tokens/s without
   reasoning, × the number of tasks × `runs` × the number of models, plus the loading time
   of each model; ten times more for reasoning models.

Remind me not to change the llama-swap configuration while a run is going (it restarts the
model; `tools/llama-swap-entry.py`, queued with `tools/submit.py --gpu`, does it between
two runs), and to change only one factor at a time when comparing. If you are an agent
working in the repository, write the machine and the chosen frame to `notebook/HANDOFF.md`
(`./bench.py notebook` creates it), once I agree.
