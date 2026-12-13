# Prompt: build a private terrain from your project with your AI agent

Open your AI coding agent (Claude Code, Codex, Aider, Cursor...) in the llm-bench folder and
give it everything below the line, with the path of your project. The method behind it is
[terrain.md](terrain.md).

---

Read `AGENTS.md` and `docs/terrain.md` in this repository first. Then help me build a private
terrain for llm-bench from my project at **<path of the project>**. Answer in my language;
everything you write into the terrain (instructions given to models, comments) is in English.

Work in these steps, and stop for my answer where it says so.

## 1. Interview (stop and wait)

Ask me, in one message:

1. What the project is, its language and framework, and how it runs (web server, database,
   command line).
2. Which kinds of work I want to measure: bug fixing, security, refactoring, small features,
   compatibility with another language version, understanding the code. Suggest the ones that
   suit this project.
3. Whether the project has tests, and whether its history (git log, tickets) can be read to
   find real defects and changes.
4. What must never leave my machine or appear in the terrain: customer data, keys, personal
   names. Remind me that `terrains/` is ignored by git, and that nothing from it may be
   sent to an outside service.

## 2. Copy and isolation

1. Run `./bench.py terrain new <name> --from <path>` (with `--ignore` for heavy generated
   folders such as `node_modules` or `vendor`, if they can be reinstalled).
2. Make `terrains/<name>/fixtures/<name>/app` run on its own: dependencies, a throw-away
   database with **fake** data created by the checks, secrets and personal data replaced.
   Show me every replacement you make.
3. Fill in the terrain's gates in `fixture.toml`: syntax of the changed file, the project's
   tests. If there are no tests, write characterisation tests (what the main pages or
   functions return today) and show me what they cover.

## 3. Candidate tasks (stop and wait)

Read the history and the code, and propose **8 to 15 candidate tasks** in a table: id,
domain, target file and its size, what the defect or change is, where it comes from (commit,
ticket, or found while reading), and how a check could test the behaviour. Mix short and
long tasks; prefer real defects from the history. Wait for me to choose.

## 4. Tasks

For each task I keep:

1. put the code back as it was before the fix, in the frozen copy only;
2. write `tasks/<name>/<id>.toml` with instructions in English, as to a colleague: what is
   wrong or wanted, never how to do it, and never a hint that only the check would explain;
3. write the check script: it tests **behaviour**, accepts any correct solution, and is
   hidden from the model (`feedback = false`);
4. write the reference solution in `solutions/<id>.txt`, from the real fix;
5. run `./bench.py selftest --task <id>`: the untouched code must fail, the solution must
   pass. Fix the task, not the result, until it does. If the dashboard is open and a run is
   going, queue the selftest with `tools/submit.py` instead of running it.

Then run `./bench.py selftest --family <name>` and show me the result.

## 5. Understanding questions (if I asked for them)

Write 6 to 12 questions in `understanding/questions-<name>.toml`: where is X done, which files
must change to do Y. For each, the files a good answer must cite (`expected`) and the
relevant but optional ones (`accepted`), established by reading the code. Show me the list.

## 6. Hand-over

Add a profile for the terrain to `profiles.toml`, then tell me: the tasks and what each one
measures, the commands to run (`smoke` first on a model, then the terrain's profile), and
anything you could not check. If I keep a notebook (`notebook/`), propose a line for
`notebook/HANDOFF.md` about the new terrain.
