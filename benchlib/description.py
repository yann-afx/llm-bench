"""What a dashboard command does, in plain words: the "Description" tab.

describe(command) returns sections (title, lines). For bench.py run (and whatever the
local extensions describe, see extensions.py): the task(s) (summary from
tasks/descriptions.toml, target file, checks, instruction sent to the model), the models
and their settings, the usual duration. For any other command: the command as is. No
network call: it is read at display time.
"""
from __future__ import annotations

import functools
import shlex
import tomllib
from pathlib import Path

from benchlib import estimation, extensions
from benchlib.i18n import _

ROOT = Path(__file__).resolve().parent.parent
Section = tuple[str, list[str]]


@functools.lru_cache(maxsize=1)
def _tasks() -> dict[str, dict]:
    tasks = {}
    from benchlib.runner import bases
    for path in [c for b in bases() for c in sorted((b / "tasks").glob("*/*.toml"))]:
        try:
            cfg = tomllib.loads(path.read_text())
            tasks[cfg["id"]] = cfg | {"family": path.parent.name}
        except (OSError, ValueError, KeyError):
            continue
    return tasks


@functools.lru_cache(maxsize=1)
def _summaries() -> dict[str, str]:
    try:
        from benchlib.runner import bases
        summaries = {}
        for b in bases():
            if (b / "tasks" / "descriptions.toml").exists():
                summaries |= tomllib.loads((b / "tasks" / "descriptions.toml").read_text())
        return summaries
    except (OSError, ValueError):
        return {}


def _task(identifier: str, *, instruction: bool) -> Section:
    cfg = _tasks().get(identifier)
    title = _("Task {id}").format(id=identifier)
    if cfg is None:
        return (title, [_("Task unknown to the bench (tasks/*/*.toml).")])
    lines = []
    if identifier in _summaries():
        lines += [_summaries()[identifier], ""]
    checks = [g.get("name", "?") for g in cfg.get("gates", [])]
    target = cfg.get("target", "?")
    lines += [_("Family: {family} · terrain: {terrain}").format(
                  family=cfg["family"], terrain=cfg.get("fixture", "?")),
              (_("File to write in full: {target}") if cfg.get("mode") == "whole"
               else _("Blind task: the model must find the files; checked file: {target}")
               if cfg.get("mode") == "files"
               else _("File to modify: {target}")).format(target=target)]
    if cfg.get("context"):
        lines.append(_("Files provided as context: {files}").format(files=", ".join(cfg["context"])))
    if checks:
        lines.append(_("Checks specific to the task: {checks}").format(checks=", ".join(checks)))
    if instruction:
        lines += ["", _("Instruction sent to the model:")] + \
                  ["  " + l for l in cfg.get("prompt", "").strip().splitlines()]
    return (title, lines)


def _duration(command: str, history: estimation.History | None) -> Section | None:
    try:
        seconds, exact = (history or estimation.History()).estimate(command)
    except Exception:  # noqa: BLE001
        return None
    if seconds is None:
        return (_("Usual duration"), [_("No comparable run in the history.")])
    m = seconds / 60
    value = f"{m:.0f} min" if m >= 10 else f"{m:.1f} min"
    message = (_("≈ {value} (median of the latest identical runs)") if exact
               else _("≈ {value} (median of the latest runs of the same task, other models)"))
    return (_("Usual duration"), [message.format(value=value)])


def describe(command: str, history: estimation.History | None = None) -> list[Section]:
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    if "--profile" in words or any(w.startswith("--profile=") for w in words):
        # The profile's options first, then those typed (they win): what the tool will run.
        try:
            from benchlib import profiles
            tool = profiles.UNDERSTANDING if any(w.endswith("evaluate.py") for w in words) \
                else profiles.BENCH
            own, rest, _name = profiles.expand_argv(words, tool)
            words = rest + own   # the first value of an option is read: the typed one
        except Exception:   # unknown profile, bad file: described as typed
            pass
    opt = lambda name, default=None: estimation._option(words, name, default)  # noqa: E731
    sections: list[Section] = []
    extensions.load()
    local = extensions.attempt(extensions.DESCRIPTIONS, words, opt)
    if local:
        sections += local
    elif any(m.endswith("bench.py") for m in words) and "run" in words:
        ids = (opt("--task").split(",") if opt("--task")
               else [i for i, c in _tasks().items()
                     if not opt("--family") or c["family"] in opt("--family").split(",")])
        sections.append((_("Bench run (model alone, no plan)"), [
            _("Model: {model}").format(model=opt("--model", "?")),
            _("Tasks: {count}").format(count=len(ids))
            + (" " + _("(family {family})").format(family=opt("--family")) if opt("--family") else "")
            + ", " + _("{runs} pass(es) each.").format(runs=opt("--runs", "3")),
            _("Answer limited to {max_tokens} tokens.").format(max_tokens=opt("--max-tokens", "?")),
            *([_("Result added as a comment on ticket {ticket}.").format(ticket=opt("--ticket"))]
              if opt("--ticket") else [])]))
        if len(ids) == 1:
            sections.append(_task(ids[0], instruction=True))
        else:
            lines = []
            for i in ids:
                lines += [f"• {i}", "  " + _summaries().get(i, _("(no summary)"))]
            sections.append((_("Tasks"), lines))
    else:
        sections.append((_("Free command"), [_("Not a bench run: no description. "
                                                 "It does not reserve the graphics card.")]))
    d = _duration(command, history)
    if d:
        sections.append(d)
    return sections
