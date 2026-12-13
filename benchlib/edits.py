"""Extraction and application of the changes produced by the model.

Two modes:
- whole  : the model returns the whole file;
- blocks : the model returns SEARCH/REPLACE blocks applied to the existing file.
"""
from __future__ import annotations

import re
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
