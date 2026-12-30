# Building a terrain from your own project

*Version française : [terrain.fr.md](terrain.fr.md). To have an AI coding agent do it with
you, give it [terrain-prompt.md](terrain-prompt.md).*

The tasks shipped with the bench are short and generic. The models that matter to you are
the ones that work well **on your code**: its size, its conventions, its history. A private
terrain is a frozen copy of one of your projects, with tasks taken from what really happened
in it. It stays on your machine: `terrains/` is ignored by git.

## 0. Choose what to explore

List the kinds of work you want to measure, for example:

| Domain | Typical task |
|---|---|
| Bug fixing | a real bug of the project, put back in the code |
| Security | a missing permission check, an injection |
| Refactoring | remove dead code, extract a function, without changing behaviour |
| Feature | a small addition the project really received |
| Compatibility | code that must run on an older or newer version of the language |
| Understanding | where in the code is X done? (questions, no change) |

Aim for 5 to 15 tasks, mixing short ones (one function) and long ones (a large file, several
files to read). Long tasks are the ones that separate the models.

Instead of a project of your own, you can start from the terrains shipped with the bench
(`fixtures/legacy-maison`, `fixtures/symfony-skel`, `fixtures/front`) and add tasks to them.

## 1. Freeze a copy

```sh
./bench.py terrain new myproject --from ~/code/myproject --ignore node_modules --ignore vendor
```

This copies the project into `terrains/myproject/fixtures/myproject/app` (without `.git`),
notes where and when it came from, and creates the folders of the terrain with commented
examples. The copy is frozen: the tasks keep working when the real project moves on.

## 2. Make it run on its own

Every task works on a throw-away copy of `app/`, so the project must run there without your
real environment:

- dependencies installed in `app/` (or a `setup.sh` that installs them);
- a throw-away database: a schema and **fake** data, created by the checks (SQLite, or a
  database created and dropped by the check);
- **no secrets and no personal data**: replace keys, passwords, e-mails, customer data.

## 3. Gates of the terrain

In `fixtures/myproject/fixture.toml`, list the checks every change must pass: syntax
(`php -l {target}`, `node --check {target}`, `python3 -m py_compile {target}`), and the
project's own tests if it has some. When it has none, write **characterisation tests**: a
script that records what the main pages or functions return today, and fails when that
changes. This is what catches a model that fixes the bug and breaks something else.

## 4. Tasks

The best tasks come from the project's history: a bug that was fixed, a refactoring that was
done. Put the code back as it was before, and the real fix becomes the reference solution.

For each task:

1. `tasks/myproject/<id>.toml` (start from `TASK.toml.example`): the target file, the files
   given as context, and the **instructions in English**, written as to a colleague: what is
   wrong or what is wanted, not how to do it.
2. `checks/<id>.<ext>`: a script that exits with 0 when the change is right. It tests the
   **behaviour** (call the function, load the page, query the database), not the text of the
   code, so that any correct solution passes. Mark it `feedback = false` so that the model
   does not see the test: it must not be able to tune its answer to it. It only gets the
   `FAIL: ...` lines and the PHP errors of the project's code, so write each `FAIL:` label as
   a user would report the problem ("FAIL: the administrator can open the version").
3. `solutions/<id>.txt`: the reference answer, in the format the model must use (the whole
   file in a code block for `mode = "whole"`, SEARCH/REPLACE blocks for `mode = "blocks"`).
4. `./bench.py selftest --task <id>`: the untouched code must **fail** the checks, and the
   reference solution must **pass** them. Otherwise the task measures nothing.

Placeholders in the gate commands: `{target}`, `{check}`, `{terrain}` (the terrain's folder,
for its own scripts), `{bench}` (the bench, for its shared helpers in `checks/`).

**Blind tasks** (`mode = "files"`): the model is not told which file to change. The
instructions describe the problem as a bug report would (the URL, what the user sees, the
constraints), without file or function names; `target` is still the file the check is
about, but it is not shown. The model answers with a path line before each group of
SEARCH/REPLACE blocks, or before a whole file in a code block, and may change several files;
the reference solution uses the same format. What the model sees of the project is a run
option, `--project-view`:

- `tree`: the list of the project's files, without their content (the floor);
- `full`: every file in full, before the instructions (needs a long context);
- `tools`: nothing, but search tools (list_files, search_code, read_file, find_symbol,
  callers; `benchlib/projecttools.py`), at most 12 calls per task. With
  `--project-base FILE.json`, the model also gets the project's knowledge base (section 5):
  the architecture card and one sentence per file, and a `read_card` tool for the others.
  With `--retry-help`, each correction has at least 4 calls, even when the first attempt used
  them all, and the model is told when it sends the same changes again. With `--retry-facts`,
  it also gets the code around a PHP error, the file of a missing class and who loads it, the
  real methods of a class, and the cards of the files involved. With `--native-tools`, the
  tools are declared to the server (`tools` of the OpenAI API) and each model calls them in
  the form it was trained on: use it to compare models, since some never write the bench's
  text form.

Two more options bring corrections closer to a developer's work: `--analysis` asks for a few
sentences (what is wrong, what will change) before the changes, and `--cumulative` keeps the
changes of a failed attempt, so that the next one builds on them.

The files shown are chosen in `fixture.toml`, above its `[[gates]]` tables:
`project_ext = [".php", ".js"]` and `project_exclude = [".min.", "jquery"]`. The results
record the files changed and `found_target`; with tools, also the calls and `read_target`.

## 5. Understanding questions (optional)

`understanding/questions-myproject.toml`: questions such as "where is a user's password checked
at login?", with the files a good answer must cite. The model gets a map of the project and
may ask to read a few files before answering:

```sh
./understanding/evaluate.py --project terrains/myproject/fixtures/myproject/app \
  --questions terrains/myproject/understanding/questions-myproject.toml --model NAME
```

With a very long context, `--maps whole` gives the project's code itself instead of a map
(PHP, templates, scripts and SQL, without the usual libraries); `--preview` shows its size
first, and `--request-timeout 3600` leaves time to read it. Only PHP files are scored, unless the questions file starts with
`score_all_files = true`.

`understanding/project_base.py` stores an analysis of the project, written once by a model: one
card per file (`build files`, any context size), then five cross-cutting cards (`build topics`:
architecture, data, back end, front end, journeys), which need a context that holds the whole
project. `status` lists the cards whose sources changed, and `build` rewrites only those. A
model then answers from the cards with `evaluate.py --maps base --base FILE.json`. The cards of
a private project are private too: keep them in its terrain.

After a change of the code, `update` brings the cards up to date without a long context: it
rewrites the cards of the changed files, then gives the model each cross-cutting card and what
changed, and applies only the lines it asks to replace, delete or add. A change of comments or
spaces asks the model nothing. An answer is refused when it names something the code does not
contain, leaves a name the change removed, or drops what a line says of code the change does
not touch. The model gets a second try: a line it would still lose is then left as it was, and
any other fault leaves the card marked out of date. These checks do not judge the
meaning of a sentence: read the changed lines from time to time (`FILE.history.jsonl` keeps
them with the old ones), and `undo` takes back the last update. The code the cards describe is
kept in `FILE.code.gz`, as private as the project.

## 6. Use it

The terrain's tasks form a family named after it:

```toml
[profile.myproject]
families = ["myproject"]
runs = 3
```

Never put the questions or the solutions of a terrain into data used to train or fine-tune
a model: the terrain would stop measuring anything for that model.
