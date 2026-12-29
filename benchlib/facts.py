"""Facts from the project added to a failed attempt's feedback (run option --retry-facts).

From the PHP errors of the attempt: the lines of code they point to, where a missing class
or function is defined and who loads it, the methods a class really has. With a knowledge
base, also the cards of the files involved. Everything is read from the project, never
from the check.
"""
from __future__ import annotations

import re
from collections.abc import Callable

from .projecttools import ProjectTools

AROUND = 5                   # lines shown before and after the line of an error
MAX_METHODS = 60
MAX_LOADERS = 6
MAX_CARDS = 3
MAX_CHARS = 8000             # all the facts of one correction

PLACE_RE = re.compile(r"\bin ([\w./-]+\.\w+) on line (\d+)")
NO_CLASS_RE = re.compile(r'(?:Class|Interface|Trait) "\\?([\w\\]+)" not found')
NO_METHOD_RE = re.compile(r"undefined method \\?([\w\\]+)::(\w+)\(")
NO_FUNCTION_RE = re.compile(r"undefined function \\?([\w\\]+)\(")


def places(errors: list[str]) -> list[tuple[str, int]]:
    """Files and lines named by the errors, in order, each once."""
    found = [(p, int(n)) for e in errors for p, n in PLACE_RE.findall(e)]
    return list(dict.fromkeys(found))


def excerpts(errors: list[str], read: Callable[[str], str | None]) -> list[str]:
    """The code around each error, in the version that was run: call it before the original
    files are put back."""
    out = []
    for path, line in places(errors):
        lines = (read(path) or "").splitlines()
        if not 0 < line <= len(lines):
            continue
        first = max(1, line - AROUND)
        shown = "\n".join(f"{'>' if i == line else ' '} {i}: {ProjectTools._cut(lines[i - 1])}"
                          for i in range(first, min(len(lines), line + AROUND) + 1))
        out.append(f"{path}, around line {line}, with your changes applied:\n```\n{shown}\n```")
    return out


def _definition(tools: ProjectTools, name: str, kinds: tuple[str, ...]) -> tuple[str, int] | None:
    return next(((rel, i) for rel, i, kind, qn in tools.symbols()
                 if kind in kinds and qn.lower() == name.lower()), None)


def definitions(errors: list[str], tools: ProjectTools) -> list[str]:
    """What the original project says about the names the errors complain about."""
    out = []
    types = ("class", "interface", "trait")
    for error in errors:
        missing = [(m.group(1), types) for m in NO_CLASS_RE.finditer(error)]
        missing += [(m.group(1), ("function",)) for m in NO_FUNCTION_RE.finditer(error)]
        for full, kinds in missing:
            name = full.rsplit("\\", 1)[-1]
            if not (where := _definition(tools, name, kinds)):
                out.append(f"{name} is not defined anywhere in the project.")
                continue
            base = re.escape(where[0].rsplit("/", 1)[-1])
            loads = tools.search_code(rf"\b(?:require|include)(?:_once)?\b.*\b{base}").splitlines()
            text = f"{name} is defined in {where[0]}, line {where[1]}."
            if loads[0].startswith("no matching"):
                text += " No file loads it by name."
            else:
                text += " Files that load it:\n" + "\n".join(f"- {l}" for l in loads[:MAX_LOADERS])
            out.append(text)
        for m in NO_METHOD_RE.finditer(error):
            name = m.group(1).rsplit("\\", 1)[-1]
            methods = [f"{qn.split('::')[1]} (line {i})" for _, i, kind, qn in tools.symbols()
                       if kind == "method" and qn.lower().startswith(name.lower() + "::")]
            if methods:
                out.append(f"{name} has no method {m.group(2)}. Its methods: "
                           + ", ".join(methods[:MAX_METHODS]))
    return list(dict.fromkeys(out))


def cards(paths: list[str], card: Callable[[str], str], given: set[str]) -> list[str]:
    """Cards of the files involved, each given once per task."""
    out = []
    for path in dict.fromkeys(paths):
        if path in given or len(out) == MAX_CARDS:
            continue
        text = card(path)
        if not text.startswith("no such card"):
            given.add(path)
            out.append(text)
    return out


def text(parts: list[str]) -> str:
    """The parts that fit in MAX_CHARS, under one title; empty without any."""
    kept, size = [], 0
    for part in parts:
        if size + len(part) <= MAX_CHARS:
            kept.append(part)
            size += len(part)
    return "Facts from the project:\n\n" + "\n\n".join(kept) if kept else ""
