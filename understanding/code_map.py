#!/usr/bin/env python3
"""Compact map of a legacy PHP project, to inject into a model's prompt.

Regular-expression analysis, no dependency: fast and approximate, enough to tell the
model where to look. For each file: included files, classes and functions, SQL tables
mentioned, parameters read from $_GET, $_POST, etc.

    ./code_map.py ~/src/myproject --stats             size of the map at each level
    ./code_map.py ~/src/myproject --level compact     print the map

Levels: files (list and includes), compact (+ functions and tables), full (+ function
parameters and user inputs), commented (+ header comments of each file, minus authors,
dates and addresses).
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from benchlib.i18n import _  # noqa: E402

# Ignored folders: tooling, dependencies, and third-party libraries copied into the project.
EXCLUDED = {"vendor", "node_modules", ".svn", ".git", ".idea", "logs", "cache", "tmp", "PHPMailer"}
EXTENSIONS = {".php", ".inc", ".phtml"}
LEVELS = ("files", "compact", "full", "commented", "whole")
# "whole" is not a map: the code itself, with the templates, scripts and SQL around the
# PHP, minus the usual front-end libraries. For models with a very long context.
WHOLE_EXTENSIONS = EXTENSIONS | {".html", ".js", ".css", ".sql"}
LIBRARY = re.compile(r"jquery|bootstrap|\.min\.", re.IGNORECASE)
# Comments kept at the "commented" level: those in the first lines of the file, minus
# decoration, authors, dates and e-mail addresses.
HEADER_LINES = 40
MAX_NOTES = 8
COMMENT = re.compile(r"^\s*(?://|#(?!\[)|/?\*+)\s?(.*?)\s*(?:\*/)?\s*$")
USELESS_NOTE = re.compile(r"@|\b(auteur|author|maj|date|copyright|version)\b|\d{2}/\d{2}/\d{4}",
                          re.IGNORECASE)

BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
COMMENT_LINE = re.compile(r"^\s*(//|#(?!\[)).*$", re.MULTILINE)
INCLUSION = re.compile(r"\b(?:require|include)(?:_once)?\b([^;]*);", re.IGNORECASE)
PHP_STRING = re.compile(r"['\"]([^'\"]+\.(?:php|inc|phtml))['\"]")
CLASS = re.compile(r"^\s*(?:abstract\s+|final\s+)?(class|interface|trait)\s+(\w+)",
                    re.MULTILINE | re.IGNORECASE)
FUNCTION = re.compile(r"\bfunction\s+&?\s*(\w+)\s*\(([^)]*)\)", re.IGNORECASE)
VARIABLE = re.compile(r"\$(\w+)")
TABLE = re.compile(r"\b(?:FROM|JOIN|INTO|UPDATE)\s+[`\"']?(\w+)", re.IGNORECASE)
ENTRY = re.compile(r"\$_(GET|POST|REQUEST|FILES|SESSION|COOKIE)\s*\[\s*['\"]([\w-]+)['\"]")
# False positives of TABLE in comments and ordinary strings (English and French words).
STOP_WORDS = {"the", "a", "an", "this", "that", "le", "la", "les", "un", "une", "des",
              "du", "de", "select", "where", "set", "values", "dual", "php", "it", "to"}


@dataclass
class Card:
    path: str
    inclusions: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)
    functions: list[tuple[str, str, str | None]] = field(default_factory=list)  # name, params, class
    tables: list[str] = field(default_factory=list)
    entries: dict[str, list[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def header_notes(source: str) -> list[str]:
    """Useful comments from the first lines: purpose of the file, vocabulary, etc."""
    notes = []
    for line in source.splitlines()[:HEADER_LINES]:
        m = COMMENT.match(line)
        if not m:
            continue
        text = m.group(1).strip()
        letters = sum(c.isalpha() for c in text)
        code = re.search(r"[;{}$]|\w\(|^(if|else|switch|case|function|return)\b", text)
        if letters < 8 or text.count("=") >= 4 or code or USELESS_NOTE.search(text):
            continue  # decoration, commented-out code, author, date
        notes.append(text)
    return notes[:MAX_NOTES]


def unique(seq):
    seen, out = set(), []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def parse(root: Path, file: Path) -> Card:
    raw = file.read_text(encoding="utf-8", errors="replace")
    source = COMMENT_LINE.sub("", BLOCK_COMMENT.sub("", raw))
    card = Card(str(file.relative_to(root)), notes=header_notes(raw))

    for m in INCLUSION.finditer(source):
        card.inclusions += [Path(c).name if c.startswith("/") else c.lstrip("./")
                             for c in PHP_STRING.findall(m.group(1))]
    card.inclusions = unique(card.inclusions)

    classes = [(m.start(), m.group(2)) for m in CLASS.finditer(source)]
    card.classes = [name for _, name in classes]
    for m in FUNCTION.finditer(source):
        owner = None
        for start, name in classes:  # approximation: the last class opened before
            if start < m.start():
                owner = name
        params = ", ".join(VARIABLE.findall(m.group(2)))
        card.functions.append((m.group(1), params, owner))

    card.tables = unique(t for t in TABLE.findall(source)
                           if t.lower() not in STOP_WORDS and not t.isdigit() and len(t) > 1)
    for genre, key in ENTRY.findall(source):
        card.entries.setdefault(genre, [])
        if key not in card.entries[genre]:
            card.entries[genre].append(key)
    return card


def write(card: Card, level: str) -> str:
    lines = [f"## {card.path}"]
    if card.inclusions:
        lines.append("includes: " + ", ".join(card.inclusions))
    if level == "files":
        return "\n".join(lines)

    if level == "commented" and card.notes:
        lines.append("notes: " + " | ".join(card.notes))
    detail = level in ("full", "commented")
    free = [f"{n}({p})" if detail else n for n, p, c in card.functions if c is None]
    if free:
        lines.append("functions: " + ", ".join(free))
    for cls in card.classes:
        methods = [f"{n}({p})" if detail else n for n, p, c in card.functions if c == cls]
        lines.append(f"class {cls}: " + ", ".join(methods))
    if card.tables:
        lines.append("tables: " + ", ".join(card.tables))
    if detail and card.entries:
        lines.append("inputs: " + "; ".join(f"{g} {', '.join(k)}"
                                               for g, k in card.entries.items()))
    return "\n".join(lines)


def project_files(root: Path, extensions: set[str]) -> list[Path]:
    return sorted(
        f for f in root.rglob("*")
        if f.is_file() and f.suffix.lower() in extensions
        and not any(part in EXCLUDED for part in f.relative_to(root).parts)
    )


def names(files: list[Path], root: Path) -> list[str]:
    return [str(f.relative_to(root)) for f in files]


def whole_files(root: Path) -> list[Path]:
    return [f for f in project_files(root, WHOLE_EXTENSIONS) if not LIBRARY.search(f.name)]


def code_map(root: Path, level: str) -> str:
    if level == "whole":
        return "\n\n".join(f"=== {f.relative_to(root)} ===\n"
                           f"{f.read_text(encoding='utf-8', errors='replace')}"
                           for f in whole_files(root)) + "\n"
    files = project_files(root, EXTENSIONS)
    cards = [parse(root, f) for f in files]
    header = f"# Project map ({len(cards)} PHP files)\n"
    return header + "\n\n".join(write(f, level) for f in cards) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project", type=Path)
    parser.add_argument("--level", choices=LEVELS, default="compact")
    parser.add_argument("--stats", action="store_true",
                        help=_("only show the size of the map at each level"))
    args = parser.parse_args()
    root = args.project.expanduser().resolve()
    if not root.is_dir():
        print(_("folder not found: {path}").format(path=root), file=sys.stderr)
        return 1

    if args.stats:
        print(_("Rough estimate: 1 token ≈ 3.5 characters of code."))
        for level in LEVELS:
            text = code_map(root, level)
            print(_("{level:9} {chars:8} characters  ≈ {tokens:7} tokens").format(
                level=level, chars=len(text), tokens=f"{len(text) / 3.5:.0f}"))
        return 0
    sys.stdout.write(code_map(root, args.level))
    return 0


if __name__ == "__main__":
    sys.exit(main())
