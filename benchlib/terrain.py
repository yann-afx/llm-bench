"""Private terrains: a frozen copy of one of your own projects, with its tasks.

    ./bench.py terrain new NAME --from ~/code/my-project
    ./bench.py terrain list

`new` creates terrains/NAME/ with the same layout as the bench:

    terrains/NAME/
      fixtures/NAME/fixture.toml   how to check any change (syntax, existing tests...)
      fixtures/NAME/app/           frozen copy of the project (without .git)
      fixtures/NAME/SOURCE.txt     where and when it was copied from
      tasks/NAME/                  one .toml per task (see TASK.toml.example)
      checks/                      one script per task: exit code 0 = the change is right
      solutions/                   the reference answer of each task (selftest)
      understanding/questions-NAME.toml   understanding questions (optional)
      README.md                    next steps

terrains/ is ignored by git: a terrain built from a personal or professional project
never ends up in the public repository. docs/terrain.md explains the method, and
docs/terrain-prompt.md lets an AI coding agent build the tasks with you.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path

from .i18n import _
from .runner import ROOT, TERRAINS, load_tasks

IGNORED = (".git", ".svn", ".hg", ".idea", ".vscode", "__pycache__", ".DS_Store")

FIXTURE = """\
# Terrain {name}: frozen copy of {source} ({date}).
# Every task of this terrain runs these gates after the change, then its own.
root = "app"
setup = "copy made by ./bench.py terrain new; see README.md"

# Examples, to adapt to the project's language (one [[gates]] block per check):
# [[gates]]
# name = "syntax"
# cmd = "php -l {{target}}"          # {{target}}: the file the model changed
#
# [[gates]]
# name = "existing-tests"
# cmd = "vendor/bin/phpunit"         # run in a copy of app/
#
# Placeholders: {{target}}, {{check}} (the task's check script), {{terrain}} (this
# folder: terrains/{name}), {{bench}} (the bench, for its shared helpers in checks/).
"""

TASK = """\
# Copy this file to tasks/{name}/<task-id>.toml (the id must be unique in the bench).
id = "{name}-example"
fixture = "{name}"
mode = "blocks"                # blocks: the model edits the file; whole: it writes it
target = "src/path/to/File.php"
context = []                   # other files shown to the model, read-only
check = "checks/{name}-example.php"
# The instructions, in English, as you would give them to a colleague: what is wrong
# or what is wanted, not how to do it.
prompt = \"\"\"
Describe the defect or the change here.
\"\"\"

[[gates]]
name = "behaviour"
cmd = "php {{check}}"          # or node, python3, bash...: exit code 0 = right
feedback = false               # hidden check: its output is not shown to the model
"""

QUESTIONS = """\
# Understanding questions about {name}: the model gets a map of the project and must
# name the files that answer each question.
#   expected: files a good answer must cite (recall is measured on them);
#   accepted: relevant files, neither required nor counted as wrong.
# Run: ./understanding/evaluate.py --project terrains/{name}/fixtures/{name}/app \\
#        --questions terrains/{name}/understanding/questions-{name}.toml --model NAME

# [[question]]
# id = "where-login"
# type = "location"
# question = "Where is a user's password checked at login?"
# expected = ["src/Security/LoginAuthenticator.php"]
# accepted = ["src/Entity/User.php"]
"""

README = """\
# Terrain {name}

Frozen copy of `{source}`, made on {date}{commit}. Private: terrains/ is not published.

Next steps (docs/terrain.md explains each one; docs/terrain-prompt.md lets an AI coding
agent do them with you):

1. Make `fixtures/{name}/app` run on its own: dependencies, a throw-away database with
   fake data, no secrets and no personal data.
2. Fill in the gates of `fixtures/{name}/fixture.toml` (syntax, existing tests).
3. Write the tasks, from real defects and changes of the project's history:
   `tasks/{name}/*.toml`, `checks/`, `solutions/` (start from `TASK.toml.example`).
4. Check them without a model: `./bench.py selftest --family {name}`.
5. Optionally, understanding questions in `understanding/questions-{name}.toml`.
"""


def _commit(source: Path) -> str:
    try:
        out = subprocess.run(["git", "-C", str(source), "log", "-1", "--format=%h %cs"],
                             capture_output=True, text=True, timeout=10)
        return f", commit {out.stdout.strip()}" if out.returncode == 0 and out.stdout else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def new(name: str, source: Path, ignore: list[str]) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise ValueError(_("terrain name: lower-case letters, digits and dashes"))
    source = source.expanduser().resolve()
    if not source.is_dir():
        raise ValueError(_("{path} is not a folder").format(path=source))
    dest = TERRAINS / name
    if dest.exists():
        raise ValueError(_("{path} already exists").format(path=dest))
    if any(t.family == name for t in load_tasks()):
        raise ValueError(_("a task family is already called {name!r}").format(name=name))
    date = time.strftime("%Y-%m-%d")
    fx = dest / "fixtures" / name
    shutil.copytree(source, fx / "app", symlinks=True,
                    ignore=shutil.ignore_patterns(*IGNORED, *ignore))
    values = {"name": name, "source": source, "date": date, "commit": _commit(source)}
    (fx / "fixture.toml").write_text(FIXTURE.format(**values))
    (fx / "SOURCE.txt").write_text(f"{source}\ncopied on {date}{values['commit']}\n")
    for d in ("tasks/" + name, "checks", "solutions", "understanding"):
        (dest / d).mkdir(parents=True, exist_ok=True)
    (dest / "tasks" / name / "TASK.toml.example").write_text(TASK.format(**values))
    (dest / "understanding" / f"questions-{name}.toml").write_text(QUESTIONS.format(**values))
    (dest / "README.md").write_text(README.format(**values))
    return dest


def terrains() -> list[tuple[str, int, Path]]:
    """(name, number of tasks, folder) of each private terrain."""
    if not TERRAINS.is_dir():
        return []
    by_base: dict[Path, int] = {}
    for t in load_tasks():
        by_base[t.base] = by_base.get(t.base, 0) + 1
    return [(d.name, by_base.get(d, 0), d) for d in sorted(TERRAINS.iterdir()) if d.is_dir()]
