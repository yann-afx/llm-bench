"""Task loading, sandbox, generate -> check -> correct loop."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import client, edits, facts, gates, handoff, metrics, projecttools
from .i18n import _

ROOT = Path(__file__).resolve().parent.parent
TERRAINS = ROOT / "terrains"


def bases() -> list[Path]:
    """Where to look for tasks: the bench itself, then each private terrain of terrains/.

    A private terrain has the same layout as the bench (fixtures/, tasks/<family>/,
    checks/, solutions/, understanding/): the relative paths between its checks and its
    code stay valid. terrains/ is ignored by git: a terrain made from a personal project
    never reaches the public repository."""
    return [ROOT] + (sorted(d for d in TERRAINS.iterdir() if (d / "tasks").is_dir())
                     if TERRAINS.is_dir() else [])

# Texts sent to the models.
SYSTEM_WHOLE = (
    "You are an experienced web developer. You write exactly one file.\n"
    "Answer only with the complete content of the requested file, in a single code "
    "block, with no explanation before or after."
)
SYSTEM_BLOCKS = (
    "You are an experienced web developer. You change exactly one existing file.\n"
    "Answer only with one or more edit blocks, in this exact format:\n\n"
    "<<<<<<< SEARCH\n"
    "existing lines, copied exactly from the file\n"
    "=======\n"
    "replacement lines\n"
    ">>>>>>> REPLACE\n\n"
    "Rules: the SEARCH part must reproduce the file character for character, "
    "indentation included, and be long enough to appear only once. "
    "Change only what the instructions ask for. No explanations."
)
SYSTEM_FILES = (
    "You are an experienced web developer working on an existing project. Nobody tells "
    "you which files to change: find them yourself.\n"
    "Answer only with your changes. For each file, write its path (relative to the "
    "project root) on a line of its own, then one or more edit blocks, in this exact "
    "format:\n\n"
    "path/to/file.php\n"
    "<<<<<<< SEARCH\n"
    "existing lines, copied exactly from the file\n"
    "=======\n"
    "replacement lines\n"
    ">>>>>>> REPLACE\n\n"
    "To rewrite a whole file instead, write its path on a line of its own, then its "
    "complete new content in a single code block.\n"
    "Rules: the SEARCH part must reproduce the file character for character, "
    "indentation included, and be long enough to appear only once. "
    "Change only what the instructions ask for. No explanations."
)
# What a blind task shows of the project (run option --project-view): the list of its
# files, every file in full, or nothing but search tools (benchlib/projecttools.py).
PROJECT_VIEWS = ("tree", "full", "tools")
MAX_TOOL_CALLS = 12          # per task, every attempt included
RETRY_CALLS = 4              # calls guaranteed to each correction with --retry-help
TOOL_CONTEXT = 50000         # characters of the conversation above which old outputs are
                             # shortened: about 14k tokens, so that answers fit in 32k
TOOL_OUTPUTS_KEPT = 4        # the last outputs always stay whole
TOOL_OUTPUT_OLD = 1500       # characters kept of an older output
TOOL_TURN_KEPT = 2000        # characters kept of a turn that calls a tool: a model that loops
                             # on its calls until max_tokens would fill the context by itself
SYSTEM_TOOLS = (
    "\n\nBefore answering, explore the project with tools: at most {calls} calls for "
    "the whole task.\n{help}\n\n"
    "When you have seen enough, answer with your changes only, in the format above, "
    "without any tool block."
)

# With --native-tools, llama.cpp answers with this error when it cannot read what the model
# wrote. An agent would send the request again: so does the bench, with another seed.
UNREADABLE = "does not match the expected"
MAX_RESENT = 2               # per task

# With --native-tools the server describes the tools to the model.
SYSTEM_NATIVE_TOOLS = (
    "\n\nBefore answering, explore the project with the tools you are given: at most {calls} "
    "calls for the whole task.\n\n"
    "When you have seen enough, answer with your changes only, in the format above, "
    "without calling a tool."
)

# With --analysis, a blind task asks for a few sentences before the changes: a model that runs
# without reasoning has no other place to think.
ANALYSIS = (
    ("Answer only with your changes. For each file,",
     "Answer with a short analysis, then your changes. The analysis: 2 to 5 sentences, without "
     "code, on what is wrong and what you will change. The changes: for each file,"),
    ("Change only what the instructions ask for. No explanations.",
     "Change only what the instructions ask for. No other explanations."),
    ("answer with your changes only, in the format above,",
     "answer with your analysis, then your changes, in the format above,"),
)
ANALYSIS_RETRY = ("Start with a short analysis, without code: why this attempt failed, and what you "
                  "will change.")

# Knowledge base (--project-base): what the prompt always gives; the model reads the rest
# with read_card. The whole base would not leave room for the tools in 32k.
BASE_TOPICS = ("architecture",)
SYSTEM_BASE = (
    "\n\nYou are given a knowledge base of the project, written earlier from its code: use "
    "it to go straight to the right files. The code is the reference: read the lines you "
    "change, above all when a card is marked OUT OF DATE."
)


@dataclass
class Fixture:
    name: str
    path: Path
    link: list[str] = field(default_factory=list)
    gates: list[dict] = field(default_factory=list)
    ready: str | None = None
    setup: str = ""
    base: Path = ROOT      # the bench, or the folder of a private terrain
    # Files shown to a blind task (mode "files"): extensions kept, and name fragments
    # left out (libraries, minified files). Empty extensions: every file.
    project_ext: list[str] = field(default_factory=list)
    project_exclude: list[str] = field(default_factory=list)

    def is_ready(self) -> bool:
        return self.path.is_dir() and (self.ready is None or (self.path / self.ready).exists())


@dataclass
class Task:
    id: str
    family: str
    fixture: Fixture
    mode: str              # whole | blocks | files (blind: the model finds the files)
    target: str
    prompt: str
    context: list[str]
    gates: list[dict]
    check: Path | None
    # Tasks whose reference solution is applied to the sandbox before this one: the model
    # starts from code where those fixes are already made.
    prerequisites: list[str] = field(default_factory=list)
    base: Path = ROOT      # the bench, or the folder of a private terrain (terrains/<name>)

    @property
    def solution(self) -> Path:
        return self.base / "solutions" / f"{self.id}.txt"


def find_fixture(name: str) -> Fixture | None:
    """The terrain of this name, in the bench or in a private terrain; None if it does not exist."""
    for b in bases():
        if (b / "fixtures" / name / "fixture.toml").exists():
            return load_fixture(name, b)
    return None


def load_fixture(name: str, root: Path = ROOT) -> Fixture:
    base = root / "fixtures" / name
    cfg = tomllib.loads((base / "fixture.toml").read_text())
    return Fixture(
        name=name,
        path=base / cfg.get("root", "."),
        link=cfg.get("link", []),
        gates=cfg.get("gates", []),
        ready=cfg.get("ready"),
        setup=cfg.get("setup", ""),
        base=root,
        project_ext=cfg.get("project_ext", []),
        project_exclude=cfg.get("project_exclude", []),
    )


def load_tasks(family: str | None = None, task_id: str | None = None) -> list[Task]:
    tasks, fixtures, seen = [], {}, {}
    paths = [(b, p) for b in bases() for p in sorted((b / "tasks").glob("*/*.toml"))]
    for base, path in paths:
        cfg = tomllib.loads(path.read_text())
        if cfg["id"] in seen:
            raise ValueError(_("{path}: id {id!r} already used by {other}").format(
                path=path, id=cfg["id"], other=seen[cfg["id"]]))
        seen[cfg["id"]] = path
        fam = path.parent.name
        # --family also accepts a comma-separated list (profiles).
        if family and fam not in family.split(","):
            continue
        # --task accepts a comma-separated list.
        if task_id and cfg["id"] not in task_id.split(","):
            continue
        key = (base, cfg["fixture"])
        if key not in fixtures:
            fixtures[key] = load_fixture(cfg["fixture"], base)
        fx = fixtures[key]
        if cfg["mode"] not in ("whole", "blocks", "files"):
            raise ValueError(_("{path}: unknown mode {mode!r}").format(path=path, mode=cfg["mode"]))
        check = base / cfg["check"] if cfg.get("check") else None
        if check and not check.exists():
            raise FileNotFoundError(_("{path}: check missing {check}").format(path=path, check=check))
        tasks.append(Task(
            id=cfg["id"], family=fam, fixture=fx, mode=cfg["mode"], target=cfg["target"],
            prompt=cfg["prompt"].strip(), context=cfg.get("context", []),
            gates=fx.gates + cfg.get("gates", []), check=check,
            prerequisites=cfg.get("prerequisites", []), base=base,
        ))
    return tasks


def apply_prerequisites(task: Task, sandbox: Path) -> None:
    """Apply the reference solutions of the prerequisite tasks to the sandbox."""
    if not task.prerequisites:
        return
    all_items = {t.id: t for t in load_tasks()}
    for pid in task.prerequisites:
        pre = all_items[pid]
        target = sandbox / pre.target
        original = target.read_text() if target.exists() else None
        res = apply_answer(pre, sandbox, original,
                           pre.solution.read_text(), {})
        if res.content is None:
            raise RuntimeError(_("{task}: prerequisite {prerequisite} cannot be applied ({error})").format(
                task=task.id, prerequisite=pid, error=res.error))


def make_task_sandbox(task: Task) -> Path:
    sandbox = make_sandbox(task.fixture)
    apply_prerequisites(task, sandbox)
    return sandbox


def _link_or_copy(src: str, dst: str) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def make_sandbox(fx: Fixture) -> Path:
    """Copy of the terrain in a throw-away folder.

    vendor/ and node_modules/ are copied as hard links: it is instant, and unlike a
    symbolic link Composer's autoloader sees the sandbox's src/, not the original
    terrain's.
    """
    base = ROOT / ".sandbox"
    base.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f"{fx.name}-", dir=base))
    dest = tmp / "work"
    shutil.copytree(fx.path, dest, symlinks=True,
                    ignore=shutil.ignore_patterns(*fx.link, "var", ".git"))
    for name in fx.link:
        if (fx.path / name).exists():
            shutil.copytree(fx.path / name, dest / name, symlinks=True,
                            copy_function=_link_or_copy)
    return dest


def drop_sandbox(sandbox: Path) -> None:
    shutil.rmtree(sandbox.parent, ignore_errors=True)


def project_files(fx: Fixture, sandbox: Path) -> list[str]:
    """Files of the sandbox that a blind task shows, sorted, relative to its root."""
    found = []
    for d, dirs, names in os.walk(sandbox):
        dirs[:] = sorted(x for x in dirs if x not in (".git", "var", *fx.link))
        for name in names:
            if fx.project_ext and not name.endswith(tuple(fx.project_ext)):
                continue
            if any(x in name for x in fx.project_exclude):
                continue
            found.append(os.path.relpath(os.path.join(d, name), sandbox))
    return sorted(found)


def project_base_module():
    """understanding/project_base.py, loaded only by the runs that use a knowledge base."""
    folder = str(ROOT / "understanding")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import project_base
    return project_base


def build_files_prompt(task: Task, sandbox: Path, project: str, base: dict | None = None,
                       native: bool = False) -> list[dict]:
    """Blind task: the instructions and a view of the project, never the target. The
    project comes first: from one task to the next only the instructions (and the
    files changed by prerequisites) differ, so the server can reuse its cache."""
    files = project_files(task.fixture, sandbox)
    if project == "tools":
        system = SYSTEM_FILES + SYSTEM_TOOLS.format(
            calls=MAX_TOOL_CALLS,
            help=projecttools.TOOLS_HELP.format(max_lines=projecttools.MAX_LINES_READ))
        if native:
            system = SYSTEM_FILES + SYSTEM_NATIVE_TOOLS.format(calls=MAX_TOOL_CALLS)
        if base:
            cards = projecttools.CARD_HELP.format(topics=", ".join(base["topics"]))
            system = system.replace("Example:\n```tool", cards + "Example:\n```tool") + SYSTEM_BASE
            view = project_base_module().render(base, sandbox, BASE_TOPICS)
            return [{"role": "system", "content": system},
                    {"role": "user", "content": f"{view}\n\nInstructions:\n{task.prompt}"}]
        return [{"role": "system", "content": system},
                {"role": "user", "content": f"Instructions:\n{task.prompt}"}]
    if project == "full":
        view = "\n\n".join(f"=== {rel} ===\n```\n{(sandbox / rel).read_text(errors='replace')}```"
                            for rel in files)
        view = f"The project's files, in full:\n\n{view}"
    else:
        view = ("The project's files (you cannot see their content):\n"
                + "\n".join(files))
    return [{"role": "system", "content": SYSTEM_FILES},
            {"role": "user", "content": f"{view}\n\nInstructions:\n{task.prompt}"}]


def build_prompt(task: Task, sandbox: Path, project: str = "tree",
                 base: dict | None = None, native: bool = False) -> list[dict]:
    if task.mode == "files":
        return build_files_prompt(task, sandbox, project, base, native)
    parts = [f"Instructions:\n{task.prompt}"]
    for rel in task.context:
        parts.append(f"Existing file, read-only: `{rel}`\n```\n"
                     f"{(sandbox / rel).read_text()}```")
    target = sandbox / task.target
    if task.mode == "blocks":
        parts.append(f"File to change: `{task.target}`\n```\n{target.read_text()}```")
    else:
        state = "to rewrite" if target.exists() else "to create"
        parts.append(f"File {state}: `{task.target}`")
    system = SYSTEM_BLOCKS if task.mode == "blocks" else SYSTEM_WHOLE
    return [{"role": "system", "content": system},
            {"role": "user", "content": "\n\n".join(parts)}]


def with_analysis(system: str) -> str:
    for old, new in ANALYSIS:
        system = system.replace(old, new)
    return system


def put_back(sandbox: Path, touched: dict[str, str | None]) -> None:
    """Give the files changed by an earlier answer their original content again."""
    for rel, old in touched.items():
        if old is None:
            (sandbox / rel).unlink(missing_ok=True)
        else:
            (sandbox / rel).write_text(old)


def apply_answer(task: Task, sandbox: Path, original: str | None, answer: str,
                 touched: dict[str, str | None] | None = None,
                 cumulative: bool = False) -> edits.EditResult:
    """Apply the model's answer. It always starts again from the original file, except in
    files mode with `cumulative`: it then applies to the files as the last answer left them.

    Files mode: `touched` keeps the original of every file changed by an earlier
    answer of the same task (None: the file did not exist); they are put back first."""
    target = sandbox / task.target
    if task.mode == "files":
        touched = {} if touched is None else touched
        if not cumulative:
            put_back(sandbox, touched)

        def read(rel: str) -> str | None:
            f = sandbox / rel
            return f.read_text(errors="replace") if f.is_file() else None

        res = edits.apply_files(answer, read)
        if res.content is not None:
            for rel, content in res.files.items():
                f = sandbox / rel
                touched.setdefault(rel, read(rel))
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(content)
        return res
    if task.mode == "blocks":
        res = edits.apply_blocks(original or "", answer)
    else:
        res = edits.extract_whole(answer)
    if res.content is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(res.content)
    elif original is not None:
        target.write_text(original)
    return res


def subst_for(task: Task) -> dict[str, str]:
    return {"target": task.target, "check": str(task.check or ""), "bench": str(ROOT),
            "terrain": str(task.base)}


def pattern(log: dict) -> str:
    """Pattern of an attempt of the log: passed, server, truncated, format, handoff, or the
    name of the failing check. Recomputed for results where the "pattern" key did not
    exist yet."""
    if "pattern" in log:
        return log["pattern"]
    if "error" in log:
        return "server"
    if log.get("finish_reason") == "length":
        return "truncated"
    if log.get("edit_error"):
        return "format"
    return next((name for name, state in log.get("gates", {}).items() if state == "fail"),
                "passed")


def variant(record: dict) -> str:
    """Displayed name of a configuration: the model, plus the options that change the
    protocol ("qwen35-9b +recall +handoff")."""
    return record["model"] + "".join(f" +{v}" for v in record.get("variant", []))


def _restart(task: Task, original: str | None, edit: edits.EditResult, recall: bool,
             cumulative: bool = False) -> str:
    if task.mode == "files" and cumulative:
        if edit.content is not None:
            return ("Your changes are kept: the files are now as you left them. Send only the further "
                    "changes that are needed, as edits of the current files.")
        text = ("None of the changes of this answer were applied: the files are as they were before "
                "it. Send them again, corrected.")
        if edit.not_found:
            text = ("These SEARCH parts are not in the current file (they start with):\n"
                    + "\n".join(f"- \"{l}\"" for l in edit.not_found) + "\n\n" + text)
        return text
    if task.mode == "files":
        text = ("Send all your changes again, each with its file path: they will be applied "
                "to the original files, not to your previous version.")
        if edit.not_found:
            text = ("These SEARCH parts are not in their file (they start with):\n"
                    + "\n".join(f"- \"{l}\"" for l in edit.not_found) + "\n\n" + text)
        return text
    if task.mode != "blocks":
        return "Send the complete corrected file again."
    text = ("Send all the corrected blocks again: they will be applied to the original "
             "file, not to your previous version.")
    if not recall:
        return text
    # "recall" variant: Qwen3.5-9B wrote its SEARCH parts from its own previous version,
    # which had already been discarded. The real file is put back in front of it.
    if edit.not_found:
        text = ("These SEARCH parts are not in the file (they start with):\n"
                 + "\n".join(f"- \"{l}\"" for l in edit.not_found) + "\n\n" + text)
    return (text + " Your previous version was discarded. The file is again exactly "
            f"this one:\n```\n{original or ''}```")


def _changes(edit: edits.EditResult, answer: str, cumulative: bool = False) -> object:
    """What an answer changes, to recognise the same answer sent twice: the resulting files,
    or the edit blocks (failing that, the text) of an answer that could not be applied, or
    that applies to files that move from one attempt to the next (`cumulative`)."""
    if edit.content is not None and not cumulative:
        return edit.content, edit.files
    return edits.BLOCK_RE.findall(answer) or answer.strip()


def _retry_help(same_as: int | None, explorer: "_Explorer | None", cumulative: bool = False) -> str:
    """Added to the feedback of a failed attempt with --retry-help."""
    parts = []
    if same_as:
        parts.append(f"Your changes are identical to those of attempt {same_as}, which had already "
                     "failed: sending them again cannot work. Question what you assumed, and "
                     "send different changes.")
    if explorer:
        explorer.grant(RETRY_CALLS)
        parts.append(f"You have {explorer.left()} tool call(s) for this correction. Before "
                     "answering, use them to check in the code what your changes rely on. The tools show "
                     + ("the files with your changes applied." if cumulative
                        else "the original files, without your changes."))
    return "\n\n".join(parts)


class _Explorer:
    """Tool phase of a blind task (--project-view tools): the model calls tools until it
    answers; the calls are counted over the whole task."""

    base_chars = 0         # size of the knowledge base in the prompt
    analysis = False       # an analysis is expected before the changes (--analysis)
    extra = 0              # calls granted to corrections, beyond MAX_TOOL_CALLS

    def __init__(self, task: Task, sandbox: Path, record: dict, base: dict | None = None):
        self.tools = projecttools.ProjectTools(
            sandbox, project_files(task.fixture, sandbox),
            (lambda name: project_base_module().read_card(base, sandbox, name)) if base else None)
        # The base has its own room, so that both conditions keep as much of the exploration.
        if base:
            self.base_chars = len(project_base_module().render(base, sandbox, BASE_TOPICS))
        self.record = record
        self.target = task.target
        self.outputs: list[int] = []          # indices of the tool outputs in messages
        record["tool_calls"] = []
        record["read_target"] = False

    def left(self) -> int:
        return MAX_TOOL_CALLS + self.extra - len(self.record["tool_calls"])

    def grant(self, calls: int) -> None:
        """Make sure that at least `calls` calls are left."""
        self.extra += max(0, calls - self.left())

    def call_of(self, text: str) -> projecttools.Call | None:
        if edits.BLOCK_RE.search(text):
            return None                       # edit blocks: this is the answer
        return projecttools.parse_call(text)

    def _output(self, call: projecttools.Call, attempt: int) -> str:
        """Run a call and record it, or say that none is left."""
        if self.left() <= 0:
            output = "No tool calls left. Answer now{}, in the format given at the start.".format(
                "" if self.analysis else " with your changes only")
        else:
            output = self.tools.run(call)
            self.record["tool_calls"].append({"tool": call.name, "args": call.args,
                                              "chars": len(output), "attempt": attempt})
            if call.name == "read_file" and call.args and \
                    edits.safe_path(call.args[0]) == self.target:
                self.record["read_target"] = True
            output += f"\n\n({self.left()} tool call(s) left)"
        return output

    def _make_room(self, messages: list[dict], added: int) -> None:
        """Shorten the oldest outputs when the conversation, with `added` characters, gets too long."""
        size = sum(len(m["content"]) for m in messages) + added
        for i in self.outputs[:-(TOOL_OUTPUTS_KEPT - 1) or None]:
            if size <= TOOL_CONTEXT + self.base_chars:
                break
            old = messages[i]["content"]
            if len(old) > TOOL_OUTPUT_OLD and not old.endswith("[... older output shortened ...]"):
                messages[i]["content"] = old[:TOOL_OUTPUT_OLD] + "\n[... older output shortened ...]"
                size -= len(old) - len(messages[i]["content"])

    def answer_native(self, messages: list[dict], completion: client.Completion, attempt: int) -> None:
        """Native calls (--native-tools): each one gets its own answer."""
        calls = [{**c, "id": c.get("id") or f"call_{len(messages)}_{i}"}
                 for i, c in enumerate(completion.tool_calls)]
        outputs = [self._output(projecttools.native_call(c), attempt) for c in calls]
        text = completion.text[-TOOL_TURN_KEPT:]
        self._make_room(messages, len(text) + sum(map(len, outputs)))
        turn = {"role": "assistant", "content": text, "tool_calls": calls}
        if completion.reasoning:       # models that reason between two calls expect it back
            turn["reasoning_content"] = completion.reasoning[-TOOL_TURN_KEPT:]
        messages.append(turn)
        for call, output in zip(calls, outputs):
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "name": (call.get("function") or {}).get("name") or "?", "content": output})
            self.outputs.append(len(messages) - 1)

    def answer(self, messages: list[dict], text: str, call: projecttools.Call,
               attempt: int) -> None:
        output = self._output(call, attempt)
        if len(text) > TOOL_TURN_KEPT:        # the call that was run is the last one: keep the end
            text = "[... beginning of this turn removed ...]\n" + text[-TOOL_TURN_KEPT:]
        self._make_room(messages, len(text) + len(output))
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content": output}]
        self.outputs.append(len(messages) - 1)


def run_task(task: Task, model: str, base_url: str, *, retries: int = 2, seed: int = 1,
             temperature: float = 0.15, max_tokens: int = 4096,
             received_text: client.Receiver | None = None, recall: bool = False,
             with_handoff: bool = False, project: str = "tree", timeout: int = 900,
             base: dict | None = None, retry_help: bool = False,
             retry_facts: bool = False, native_tools: bool = False,
             analysis: bool = False, cumulative: bool = False) -> dict:
    """`received_text` (optional) receives the model's output as it streams (see
    client.chat), and ("call", "attempt n/N") before each call.

    `recall`: each retry of a blocks task gives the original file again.
    `with_handoff`: see benchlib/handoff.py; same number of calls as a normal run.
    `project`: what a blind task (mode "files") shows of the project, see PROJECT_VIEWS.
    `base`: knowledge base of the project (understanding/project_base.py), for "tools".
    `retry_help`: a correction that repeats an earlier answer is told so, and each
    correction of a blind task has at least RETRY_CALLS tool calls.
    `retry_facts`: adds to each correction what the project says about the failure
    (benchlib/facts.py).
    `native_tools`: with "tools", the tools are declared to the server and the model calls
    them in its own form, instead of the bench's text form.
    `analysis`: a blind task asks for a short analysis before the changes (see ANALYSIS).
    `cumulative`: in a blind task each correction starts from the files as the previous
    attempt left them, as a developer works, instead of the original files.
    `timeout`: seconds allowed per request (reading a whole project can take minutes)."""
    sandbox = make_task_sandbox(task)
    target = sandbox / task.target
    original = target.read_text() if target.exists() else None
    native_tools = native_tools and task.mode == "files" and project == "tools"
    analysis, cumulative = (on and task.mode == "files" for on in (analysis, cumulative))
    messages = build_prompt(task, sandbox, project, base, native_tools)
    if analysis:
        messages[0]["content"] = with_analysis(messages[0]["content"])
    tools_sent = {"tools": projecttools.native_specs(list(base["topics"]) if base else None)} \
        if native_tools else None
    touched: dict[str, str | None] = {}
    explorer = None
    if with_handoff:
        messages[0]["content"] += handoff.SYSTEM_INSTRUCTION
    record: dict = {
        # What a hidden check tells the model after a failure. Before 29/12/2026: "nothing" (no key).
        "feedback": "symptoms",
        "task": task.id, "family": task.family, "mode": task.mode, "model": model,
        "seed": seed, "passed": False, "attempts": 0, "first_pass": False,
        "clean_edit": None, "failure": None, "attempt_log": [],
        "wall_s": 0.0, "prompt_tokens": 0, "completion_tokens": 0,
        "prefill_tps": [], "gen_tps": [],
    }
    options = [name for name, active in (("recall", recall), ("handoff", with_handoff),
                                         (f"project-{project}", task.mode == "files"),
                                         ("project-base", task.mode == "files" and bool(base)),
                                         ("retry-help", retry_help), ("retry-facts", retry_facts),
                                         ("native-tools", native_tools), ("analysis", analysis),
                                         ("cumulative", cumulative))
               if active]
    if options:
        record["variant"] = options
    patterns: list[str] = []
    cards_given: set[str] = set()
    sent: list[object] = []            # what each earlier attempt changed
    request_made: str | None = None    # trigger, if the last message asked for the handoff
    if task.mode == "files" and project == "tools":
        explorer = _Explorer(task, sandbox, record, base)
        explorer.analysis = analysis
    try:
        with metrics.Sampler() as sampler:
            for attempt in range(1, retries + 2):
                record["attempts"] = attempt
                if received_text is not None:
                    received_text("call", f"handoff requested ({attempt}/{retries + 1})" if request_made
                         else f"attempt {attempt}/{retries + 1}")
                no_call_left_said = False
                while True:
                    extra = tools_sent
                    if native_tools and no_call_left_said:
                        # It asked for a tool with no call left: now it may only answer. Some
                        # models would otherwise ask again and send an empty answer.
                        extra = {**tools_sent, "tool_choice": "none"}
                    completion = client.chat(base_url, model, messages, temperature=temperature,
                                       max_tokens=max_tokens, seed=seed + 1000 * record.get("resent", 0),
                                       received_text=received_text, timeout=timeout, extra=extra)
                    record["wall_s"] += completion.wall_s
                    record["prompt_tokens"] += completion.prompt_tokens or 0
                    record["completion_tokens"] += completion.completion_tokens or 0
                    if completion.prefill_tps:
                        record["prefill_tps"].append(completion.prefill_tps)
                    if completion.gen_tps:
                        record["gen_tps"].append(completion.gen_tps)
                    if native_tools and UNREADABLE in (completion.error or "") \
                            and record.get("resent", 0) < MAX_RESENT:
                        record["resent"] = record.get("resent", 0) + 1
                        continue
                    if native_tools and completion.tool_calls and not (
                            explorer.left() <= 0 and no_call_left_said):
                        no_call_left_said = explorer.left() <= 0
                        explorer.answer_native(messages, completion, attempt)
                        continue
                    call = explorer.call_of(completion.text) if explorer and not completion.error else None
                    if call is None or (explorer.left() <= 0 and no_call_left_said):
                        break
                    no_call_left_said = explorer.left() <= 0
                    explorer.answer(messages, completion.text, call, attempt)
                    if received_text is not None:
                        received_text("call", f"attempt {attempt}/{retries + 1}, "
                                              f"tool call {len(record['tool_calls'])}/{MAX_TOOL_CALLS + explorer.extra}")
                if completion.error:
                    record["failure"] = "server"
                    record["attempt_log"].append({"error": completion.error, "pattern": "server",
                                                  "reasoning": completion.reasoning})
                    break

                block = handoff.extract(completion.text) if with_handoff else None
                if block is not None or request_made:
                    # Handoff answer: spontaneous, or requested by the bench (even if the
                    # model did not respect the format: the raw text is then kept).
                    record["handoff"] = {
                        "source": "bench" if request_made else "model",
                        "trigger": request_made, "attempt": attempt,
                        "valid": block is not None,
                        "complete": bool(block and block["complete"]),
                        "fields": block["fields"] if block else {},
                        "truncated": completion.finish_reason == "length",
                    }
                    record["failure"] = record["failure"] or "handoff"
                    record["attempt_log"].append({"pattern": "handoff", "answer": completion.text,
                                                  "reasoning": completion.reasoning,
                                                  "finish_reason": completion.finish_reason})
                    break

                edit = apply_answer(task, sandbox, original, completion.text, touched, cumulative)
                if attempt == 1 and (task.mode == "blocks"
                                     or (task.mode == "files" and edit.blocks)):
                    record["clean_edit"] = edit.clean
                log: dict = {"edit_error": edit.error, "blocks": edit.blocks,
                             "exact": edit.exact, "fuzzy": edit.fuzzy, "gates": {},
                             "answer": completion.text, "reasoning": completion.reasoning,
                             "gate_output": {}}
                changes = _changes(edit, completion.text, cumulative)
                same_as = sent.index(changes) + 1 if changes in sent else None
                sent.append(changes)
                if same_as:
                    log["same_as"] = same_as
                if task.mode == "files":
                    # Did the model find the file the task is about?
                    log["files"] = sorted(edit.files)
                    record["found_target"] = record.get("found_target", False) or task.target in edit.files
                if edit.content is None and completion.finish_reason == "length":
                    # Token budget used up (often by reasoning): retrying would hit the
                    # same limit.
                    record["failure"] = "truncated"
                    log["finish_reason"] = "length"
                    log["pattern"] = "truncated"
                    record["attempt_log"].append(log)
                    patterns.append("truncated")
                    if with_handoff and attempt <= retries:
                        request_made = handoff.finding(patterns)
                        messages += [{"role": "assistant", "content": completion.text},
                                     {"role": "user", "content": handoff.request(request_made)}]
                        continue
                    break
                errors: list[str] = []         # PHP errors of the project's own code
                if edit.content is None:
                    record["failure"] = "format"
                    feedback = f"Your answer is unusable: {edit.error}. Follow the format."
                else:
                    results = gates.run_gates(task.gates, sandbox, subst_for(task))
                    log["gates"] = {r.name: r.status for r in results}
                    log["gate_output"] = {r.name: r.output for r in results
                                          if r.status == "fail"}
                    ok = gates.all_pass(results)
                    if ok and not (task.mode == "files" and task.target
                                   and task.target not in edit.files):
                        record["passed"] = True
                        record["first_pass"] = attempt == 1
                        record["failure"] = None
                        log["pattern"] = "passed"
                        record["attempt_log"].append(log)
                        break
                    if ok:
                        # Blind task: the checks pass but the answer did not change the
                        # target file. The task is about that file: it does not count.
                        record["failure"] = "target"
                        feedback = (f"The checks pass, but your answer did not change the target "
                                    f"file `{task.target}`. This task is about that file: find it "
                                    "and change it.")
                    else:
                        bad = next(r for r in results if r.status != "pass")
                        record["failure"] = bad.name
                        if bad.status == "skipped":
                            feedback = (f"The check `{bad.name}` could not run: {bad.output}. "
                                        "This is a bench problem, not your answer.")
                        else:
                            feedback = ("The checks failed:\n\n"
                                        + gates.feedback_text(results))
                    errors = gates.php_errors("\n".join(r.output for r in results if r.status == "fail"))
                    if errors:
                        log["php_errors"] = errors
                # The tools must show the files the next answer applies to.
                found: list[str] = []
                if retry_facts:
                    found = facts.excerpts(errors, lambda rel: (sandbox / rel).read_text(errors="replace")
                                           if (sandbox / rel).is_file() else None)
                if not cumulative:
                    put_back(sandbox, touched)
                elif explorer:
                    explorer.tools.files_changed(project_files(task.fixture, sandbox))
                if retry_facts:
                    tools = explorer.tools if explorer else projecttools.ProjectTools(
                        sandbox, project_files(task.fixture, sandbox))
                    found += facts.definitions(errors, tools)
                    if tools.card:
                        found += facts.cards([p for p, _line in facts.places(errors)] + sorted(edit.files),
                                             tools.card, cards_given)
                    if more := facts.text(found):
                        log["facts"] = more
                        feedback += f"\n\n{more}"
                log["pattern"] = record["failure"]
                record["attempt_log"].append(log)
                patterns.append(record["failure"])
                if with_handoff and attempt <= retries:
                    request_made = handoff.finding(patterns)
                    if request_made:
                        messages += [{"role": "assistant", "content": completion.text},
                                     {"role": "user",
                                      "content": f"{feedback}\n\n{handoff.request(request_made)}"}]
                        continue
                suffix = _restart(task, original, edit, recall, cumulative)
                if retry_help and (more := _retry_help(same_as, explorer, cumulative)):
                    suffix = f"{more}\n\n{suffix}"
                if analysis:
                    suffix += f"\n\n{ANALYSIS_RETRY}"
                messages += [{"role": "assistant", "content": completion.text},
                             {"role": "user", "content": f"{feedback}\n\n{suffix}"}]
        record["peak_vram_mb"] = sampler.peak_vram_mb
        record["peak_ram_mb"] = sampler.peak_ram_mb
    finally:
        drop_sandbox(sandbox)
    return record


def selftest_task(task: Task) -> tuple[bool, str]:
    """Validate a task without a model.

    The untouched terrain must fail the checks, the reference solution must pass them.
    Otherwise the task measures nothing.
    """
    solution = task.solution
    if not solution.exists():
        return False, _("no reference solution")
    sandbox = make_task_sandbox(task)
    try:
        target = sandbox / task.target
        original = target.read_text() if target.exists() else None
        before = gates.run_gates(task.gates, sandbox, subst_for(task))
        if gates.all_pass(before):
            return False, _("the untouched terrain already passes the checks")
        edit = apply_answer(task, sandbox, original, solution.read_text(), {})
        if edit.content is None:
            return False, _("solution cannot be applied: {error}").format(error=edit.error)
        if task.mode == "files" and task.target not in edit.files:
            return False, _("the solution does not change the target {target}").format(target=task.target)
        if (task.mode == "blocks" or (task.mode == "files" and edit.blocks)) and not edit.clean:
            return False, _("the solution's blocks do not apply verbatim")
        after = gates.run_gates(task.gates, sandbox, subst_for(task))
        if not gates.all_pass(after):
            bad = next(r for r in after if r.status != "pass")
            return False, _("the solution does not pass \"{name}\" ({status}):\n{output}").format(
                name=bad.name, status=bad.status, output=bad.output)
        return True, "ok"
    finally:
        drop_sandbox(sandbox)
