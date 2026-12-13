"""Task loading, sandbox, generate -> check -> correct loop."""
from __future__ import annotations

import os
import shutil
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import client, edits, gates, handoff, metrics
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


@dataclass
class Fixture:
    name: str
    path: Path
    link: list[str] = field(default_factory=list)
    gates: list[dict] = field(default_factory=list)
    ready: str | None = None
    setup: str = ""
    base: Path = ROOT      # the bench, or the folder of a private terrain

    def is_ready(self) -> bool:
        return self.path.is_dir() and (self.ready is None or (self.path / self.ready).exists())


@dataclass
class Task:
    id: str
    family: str
    fixture: Fixture
    mode: str              # whole | blocks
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
        if cfg["mode"] not in ("whole", "blocks"):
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
                           pre.solution.read_text())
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


def build_prompt(task: Task, sandbox: Path) -> list[dict]:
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


def apply_answer(task: Task, sandbox: Path, original: str | None, answer: str) -> edits.EditResult:
    """Apply the model's answer. It always starts again from the original file."""
    target = sandbox / task.target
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


def _restart(task: Task, original: str | None, edit: edits.EditResult, recall: bool) -> str:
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


def run_task(task: Task, model: str, base_url: str, *, retries: int = 2, seed: int = 1,
             temperature: float = 0.15, max_tokens: int = 4096,
             received_text: client.Receiver | None = None, recall: bool = False,
             with_handoff: bool = False) -> dict:
    """`received_text` (optional) receives the model's output as it streams (see
    client.chat), and ("call", "attempt n/N") before each call.

    `recall`: each retry of a blocks task gives the original file again.
    `with_handoff`: see benchlib/handoff.py; same number of calls as a normal run."""
    sandbox = make_task_sandbox(task)
    target = sandbox / task.target
    original = target.read_text() if target.exists() else None
    messages = build_prompt(task, sandbox)
    if with_handoff:
        messages[0]["content"] += handoff.SYSTEM_INSTRUCTION
    record: dict = {
        "task": task.id, "family": task.family, "mode": task.mode, "model": model,
        "seed": seed, "passed": False, "attempts": 0, "first_pass": False,
        "clean_edit": None, "failure": None, "attempt_log": [],
        "wall_s": 0.0, "prompt_tokens": 0, "completion_tokens": 0,
        "prefill_tps": [], "gen_tps": [],
    }
    options = [name for name, active in (("recall", recall), ("handoff", with_handoff)) if active]
    if options:
        record["variant"] = options
    patterns: list[str] = []
    request_made: str | None = None    # trigger, if the last message asked for the handoff
    try:
        with metrics.Sampler() as sampler:
            for attempt in range(1, retries + 2):
                record["attempts"] = attempt
                if received_text is not None:
                    received_text("call", f"handoff requested ({attempt}/{retries + 1})" if request_made
                         else f"attempt {attempt}/{retries + 1}")
                completion = client.chat(base_url, model, messages, temperature=temperature,
                                   max_tokens=max_tokens, seed=seed, received_text=received_text)
                record["wall_s"] += completion.wall_s
                record["prompt_tokens"] += completion.prompt_tokens or 0
                record["completion_tokens"] += completion.completion_tokens or 0
                if completion.prefill_tps:
                    record["prefill_tps"].append(completion.prefill_tps)
                if completion.gen_tps:
                    record["gen_tps"].append(completion.gen_tps)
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

                edit = apply_answer(task, sandbox, original, completion.text)
                if attempt == 1 and task.mode == "blocks":
                    record["clean_edit"] = edit.clean
                log: dict = {"edit_error": edit.error, "blocks": edit.blocks,
                             "exact": edit.exact, "fuzzy": edit.fuzzy, "gates": {},
                             "answer": completion.text, "reasoning": completion.reasoning,
                             "gate_output": {}}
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
                if edit.content is None:
                    record["failure"] = "format"
                    feedback = f"Your answer is unusable: {edit.error}. Follow the format."
                else:
                    results = gates.run_gates(task.gates, sandbox, subst_for(task))
                    log["gates"] = {r.name: r.status for r in results}
                    log["gate_output"] = {r.name: r.output for r in results
                                          if r.status == "fail"}
                    if gates.all_pass(results):
                        record["passed"] = True
                        record["first_pass"] = attempt == 1
                        record["failure"] = None
                        log["pattern"] = "passed"
                        record["attempt_log"].append(log)
                        break
                    record["failure"] = next(r.name for r in results if r.status == "fail")
                    feedback = ("The checks failed:\n\n"
                                + gates.feedback_text(results))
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
                suffix = _restart(task, original, edit, recall)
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
        edit = apply_answer(task, sandbox, original, solution.read_text())
        if edit.content is None:
            return False, _("solution cannot be applied: {error}").format(error=edit.error)
        if task.mode == "blocks" and not edit.clean:
            return False, _("the solution's blocks do not apply verbatim")
        after = gates.run_gates(task.gates, sandbox, subst_for(task))
        if not gates.all_pass(after):
            failed = next(r for r in after if r.status == "fail")
            return False, _("the solution fails \"{name}\":\n{output}").format(
                name=failed.name, output=failed.output)
        skipped = [r.name for r in after if r.status == "skipped"]
        note = " " + _("(skipped: {names})").format(names=", ".join(skipped)) if skipped else ""
        return True, "ok" + note
    finally:
        drop_sandbox(sandbox)
