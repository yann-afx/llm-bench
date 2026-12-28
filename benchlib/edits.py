"""Extraction and application of the changes produced by the model.

Three modes:
- whole  : the model returns the whole file;
- blocks : the model returns SEARCH/REPLACE blocks applied to the existing file;
- files  : the model finds the files itself (blind tasks): before each group of blocks,
           or before a complete file in a code block, a line with the file's path.
"""
from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass, field

FENCE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
BLOCK_RE = re.compile(
    r"^<{5,9} SEARCH[^\n]*\n(.*?)^={5,9}[ \t]*\n(.*?)^>{5,9} REPLACE[^\n]*$",
    re.DOTALL | re.MULTILINE,
)


@dataclass
class EditResult:
    content: str | None = None   # new content of the file, None on failure
    blocks: int = 0              # number of blocks found
    exact: int = 0               # blocks applied verbatim
    fuzzy: int = 0               # blocks applied tolerating whitespace (see _normalize)
    failed: int = 0              # blocks not found in the file
    ambiguous: int = 0           # blocks present several times (first occurrence taken)
    error: str | None = None
    not_found: list[str] = field(default_factory=list)  # first line of the SEARCH parts not found
    files: dict[str, str] = field(default_factory=dict)  # files mode: path -> new content

    @property
    def clean(self) -> bool:
        """True if every block applied verbatim, without ambiguity."""
        return self.blocks > 0 and self.exact == self.blocks and self.ambiguous == 0


def extract_whole(text: str) -> EditResult:
    fences = FENCE_RE.findall(text)
    body = max(fences, key=len) if fences else text
    body = body.strip("\n")
    if not body.strip():
        return EditResult(error="empty answer")
    return EditResult(content=body + "\n")


def _normalize(line: str) -> str:
    """Line without indentation or trailing spaces, and every run of inner spaces or tabs
    reduced to one space (a model that copies `// <TAB>echo` as `//  echo` must not fail
    for that). Words stay separated: `a b` does not match `ab`."""
    return " ".join(line.split())


def _fuzzy_find(haystack: list[str], needle: list[str]) -> list[int]:
    """Positions where `needle` appears, whitespace normalized (see _normalize)."""
    norm_h = [_normalize(l) for l in haystack]
    norm_n = [_normalize(l) for l in needle]
    n = len(norm_n)
    return [i for i in range(len(norm_h) - n + 1) if norm_h[i:i + n] == norm_n]


def apply_blocks(original: str, text: str) -> EditResult:
    blocks = BLOCK_RE.findall(text)
    res = EditResult(blocks=len(blocks))
    if not blocks:
        res.error = "no SEARCH/REPLACE block found"
        return res

    content = original
    for search, replace in blocks:
        if search.strip() == "":
            res.failed += 1
            res.not_found.append("(empty SEARCH part)")
            continue
        count = content.count(search)
        if count >= 1:
            if count > 1:
                res.ambiguous += 1
            content = content.replace(search, replace, 1)
            res.exact += 1
            continue
        # Fallback: line-by-line match ignoring whitespace.
        lines = content.splitlines(keepends=True)
        needle = search.splitlines()
        hits = _fuzzy_find([l.rstrip("\n") for l in lines], needle)
        if not hits:
            res.failed += 1
            res.not_found.append(next(l.strip() for l in needle if l.strip()))
            continue
        if len(hits) > 1:
            res.ambiguous += 1
        i = hits[0]
        repl = replace if replace.endswith("\n") or replace == "" else replace + "\n"
        content = "".join(lines[:i]) + repl + "".join(lines[i + len(needle):])
        res.fuzzy += 1

    if res.failed:
        res.error = f"{res.failed} block(s) not found in the file"
        return res
    res.content = content
    return res


# A line that holds only a path: `includes/x.php`, **x.php**, File: x.php, ### x.php, x.php:
PATH_LINE_RE = re.compile(
    r"^[ \t#>*-]*(?:(?:file|path)\s*:\s*)?[`*]*([./]*[A-Za-z0-9_][A-Za-z0-9_.\-/]*\.[A-Za-z0-9]+)[`*]*:?[ \t]*$",
    re.IGNORECASE)


def safe_path(path: str) -> str | None:
    """Relative path inside the project, normalized; None if it leaves it."""
    norm = posixpath.normpath(path.strip())
    if norm.startswith("/") or norm == "." or norm.split("/")[0] == "..":
        return None
    return norm


def split_files(text: str) -> tuple[str, list[tuple[str, str]]]:
    """(text before the first path line, [(path, text of its part)]). Path lines inside a
    code block or between SEARCH and REPLACE do not count."""
    head: list[str] = []
    parts: list[tuple[str, list[str]]] = []
    in_fence = in_block = False
    for line in text.splitlines(keepends=True):
        bare = line.strip()
        if re.match(r"^<{5,9} SEARCH", bare):
            in_block = True
        elif re.match(r"^>{5,9} REPLACE", bare):
            in_block = False
        elif bare.startswith("```") and not in_block:
            in_fence = not in_fence
        elif not in_fence and not in_block:
            m = PATH_LINE_RE.match(line.rstrip("\n"))
            if m:
                parts.append((m.group(1), []))
                continue
        (parts[-1][1] if parts else head).append(line)
    return "".join(head), [(p, "".join(lines)) for p, lines in parts]


def apply_files(text: str, read: Callable[[str], str | None]) -> EditResult:
    """Answer of a blind task. `read(path)` gives the original content of a file of the
    project, or None if it does not exist. Each part is either edit blocks (applied to
    the file as the previous parts left it) or a complete file in a code block."""
    head, parts = split_files(text)
    res = EditResult()
    if BLOCK_RE.search(head):
        res.error = "edit blocks without a file path line before them"
        return res
    if not parts:
        res.error = "no file path line followed by edit blocks or a code block"
        return res
    for raw, body in parts:
        path = safe_path(raw)
        if path is None:
            res.error = f"path outside the project: {raw}"
            return res
        current = res.files[path] if path in res.files else read(path)
        if BLOCK_RE.search(body):
            if current is None:
                res.error = f"file not found: {path} (edit blocks need an existing file)"
                return res
            sub = apply_blocks(current, body)
            res.blocks += sub.blocks
            res.exact += sub.exact
            res.fuzzy += sub.fuzzy
            res.failed += sub.failed
            res.ambiguous += sub.ambiguous
            res.not_found += [f"{path}: {l}" for l in sub.not_found]
            if sub.content is not None:
                res.files[path] = sub.content
        else:
            fences = FENCE_RE.findall(body)
            if not fences:
                continue          # a path mentioned in the text, with nothing after it
            res.files[path] = max(fences, key=len).strip("\n") + "\n"
    if res.failed:
        res.error = f"{res.failed} block(s) not found in their file"
        return res
    if not res.files:
        res.error = "no file path line followed by edit blocks or a code block"
        return res
    res.content = ""      # success marker; the contents are in res.files
    return res
