# Prompt: run a comparison and analyse it with your AI agent

Open your AI coding agent in the llm-bench folder, with the dashboard (`./dashboard.py`) open
in another terminal, and give it everything below the line.

---

Read `AGENTS.md` first, then my notebook (`notebook/`) if there is one. I want to compare
**<the models, quantizations or engines>** on **<the profile or the families to use>**, to
decide **<the question>**. Answer in my language.

1. **Check before spending hours.** Show me the profiles (`./bench.py profiles`) and the
   models known to the server. For each model not yet tried, queue the `smoke` profile with
   `tools/submit.py`, read the job logs in `.dashboard/jobs/` and the answers in
   `results/`, and tell me whether the model answers properly (see the "Rules learned the hard
   way" in `AGENTS.md`). Propose fixes to the server configuration if needed, and wait for my
   go-ahead before changing it, between runs only.
2. **Queue the comparison**: one run per model with the chosen profile (`runs = 3`), as a
   batch in `profiles.toml` if there are several, and tell me how long it should take (about
   15 s per task at 35 tokens/s without reasoning, plus the loading of each model).
3. **Watch it.** While it runs, read the job logs from time to time and warn me of anything
   abnormal: speeds that fall, many `truncated` or `server` failures, a model that loads
   endlessly. Pause or stop only the jobs you queued.
4. **Analyse.** When it is done, run `tools/batch-summary.py --batch <id of a job of the batch>`
   (or `--since <date>`) and `./bench.py report`, and tell me, per model: tasks passed
   out of the total, passed at the first answer, generation speed, and the reasons for the
   failures (read the failed answers: format, cut-off, wrong behaviour). Say which differences
   are real and which are within noise (one task of difference on three passes is noise).
5. **Conclude** on my question in a few lines, with the figures, and say what you could not
   check.
6. **Record it.** Propose the update of `notebook/HANDOFF.md` (results, next steps) and the
   decisions to add to `notebook/decisions.md`; write them once I agree.
