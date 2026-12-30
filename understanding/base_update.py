"""Update of the cross-cutting cards of a knowledge base, line by line, from what changed.

`project_base.py update` gives the model a card with numbered lines and the difference of
the code since that card was written. The model answers with the lines to replace, delete or
add; this module applies them, so every other line stays exactly as it was, and refuses an
answer that names something the code does not contain.

The code each card describes is kept beside the base (Store): no version control needed.
"""
from __future__ import annotations

import difflib
import gzip
import json
import re
from pathlib import Path

import code_map

HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
WORD = re.compile(r"[A-Za-z_]\w{2,}")
IN_BACKTICKS = re.compile(r"`([^`\n]+)`")
OPERATION = re.compile(r"^\W*(REPLACE|DELETE|ADD AFTER)\s+(?:LINE\s+)?\[?(\d+)\]?[*`]*\s*:?[*`]*(?:\s|$)(.*)$")
BULLET = re.compile(r"^(\s*(?:[-*]|\d+\.)\s+)")
MAX_DIFF = 30000             # characters of difference given to the model: about 9k tokens
MAX_NEW_FILE = 8000          # characters of an added file shown in the difference
MANY_UPDATES = 20            # beyond, a full rewrite of the card is advised

# Prompt sent to the models (never translated).
SYSTEM_UPDATE = (
    "You keep the documentation of a legacy project true. You are given what changed in the "
    "code (removed lines start with -, added lines with +), then one card of the documentation, "
    "whose lines are numbered. The card was true before the change.\n"
    "Correct only what the change makes false, and add only what the change brings and a reader "
    "of this card must know. Most changes concern few lines, often none: a line that is still "
    "true stays as it is, even if you would write it better. Do not mention the change itself "
    "(no \"now\", \"no longer\", \"was renamed\"): the card describes the present code. State only "
    "what the code shows, with the exact names of files, functions and tables.\n"
    "A replaced line keeps everything the change leaves true: to bring something else, use ADD "
    "AFTER. Write as briefly as the lines around: the card is read whole each time, so no detail "
    "that only a reader of the file itself needs.\n"
    "Answer in this exact format, nothing else:\n"
    "ANALYSIS: one to four sentences: what the change does, and which numbered lines it makes "
    "false or incomplete.\n"
    "Then NO CHANGE, or one operation per line:\n"
    "REPLACE 12: the whole new text of line 12\n"
    "DELETE 14\n"
    "ADD AFTER 9: the text of a new line\n"
    "The numbers are always those of the card as given: adding or deleting does not shift them. "
    "To add several lines at the same place, repeat the same number."
)


class Store:
    """The code the cards describe: each text once, by fingerprint, in one compressed file."""

    def __init__(self, base_path: Path):
        self.path = base_path.with_suffix(".code.gz")
        self.texts: dict[str, str] = {}
        if self.path.exists():
            self.texts = json.loads(gzip.decompress(self.path.read_bytes()))

    def add(self, code: dict[str, str], digest) -> dict[str, str]:
        """Keeps these files; returns the state to write on a card: {path: fingerprint}."""
        state = {path: digest(text) for path, text in code.items()}
        new = {sha: code[path] for path, sha in state.items() if sha not in self.texts}
        if new:
            self.texts.update(new)
            self.write()
        return state

    def keep_only(self, used: set[str]) -> None:
        self.texts = {sha: text for sha, text in self.texts.items() if sha in used}
        self.write()

    def write(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(gzip.compress(json.dumps(self.texts, ensure_ascii=False).encode()))
        tmp.replace(self.path)

    def code(self, state: dict[str, str]) -> dict[str, str] | None:
        """The files of a state, or None when one of them was not kept."""
        if any(sha not in self.texts for sha in state.values()):
            return None
        return {path: self.texts[sha] for path, sha in state.items()}


def meaning(path: str, text: str) -> str:
    """The text without what never changes a card: comments and spaces."""
    suffix = Path(path).suffix.lower()
    if suffix != ".sql":
        text = HTML_COMMENT.sub("", code_map.BLOCK_COMMENT.sub("", text))
    if suffix in code_map.EXTENSIONS:       # elsewhere "#" may start a CSS rule
        text = code_map.COMMENT_LINE.sub("", text)
    return " ".join(text.split())


def changed(old: dict[str, str], new: dict[str, str]) -> list[str]:
    """Files added, removed, or whose code (not only comments or spaces) changed."""
    return [p for p in code_map.unique([*new, *old])
            if (p in old) != (p in new) or
            old[p] != new[p] and meaning(p, old[p]) != meaning(p, new[p])]


def difference(old: dict[str, str], new: dict[str, str], paths: list[str]) -> str:
    """What changed, for a model; each block recalls the function it is in."""
    out, moved = [], {}
    for p in paths:
        if p not in old:
            source = next((q for q in paths if q in old and q not in new and old[q] == new[p]), None)
            if source and source not in moved:
                moved[source] = p
    for source, target in moved.items():
        out.append(f"=== {source} renamed to {target}, same content ===")
    for p in paths:
        if p in moved or p in moved.values():
            continue
        if p not in new:
            out.append(f"=== {p} deleted ===")
        elif p not in old:
            text = new[p]
            cut = "\n[... rest not shown ...]" if len(text) > MAX_NEW_FILE else ""
            out.append(f"=== {p} added ===\n{text[:MAX_NEW_FILE]}{cut}")
        else:
            before = old[p].splitlines()
            lines = []
            for line in list(difflib.unified_diff(before, new[p].splitlines(), n=3, lineterm=""))[2:]:
                m = re.match(r"@@ -(\d+)", line)
                if m:
                    above = before[:int(m.group(1)) + 2]
                    inside = next((l.strip() for l in reversed(above)
                                   if code_map.FUNCTION.search(l) or code_map.CLASS.search(l)), "")
                    line = f"@@ in: {inside}" if inside else "@@"
                lines.append(line)
            out.append(f"=== {p} changed ===\n" + "\n".join(lines))
    return "\n\n".join(out)


def words(code: dict[str, str]) -> set[str]:
    return {w for path, text in code.items() for w in WORD.findall(f"{path}\n{text}")}


def quoted(line: str) -> set[str]:
    """The names a line gives as code: the words between backticks."""
    return {w for part in IN_BACKTICKS.findall(line) for w in WORD.findall(part)}


def numbered(text: str) -> tuple[list[str], str]:
    """The lines of a card, and the card as shown to the model (empty lines not numbered)."""
    lines = text.splitlines()
    return lines, "\n".join(f"[{i}] {l}" if l.strip() else "" for i, l in enumerate(lines, 1))


def parse(answer: str) -> list[tuple[str, int, str]] | None:
    """The operations asked for, [] for NO CHANGE, None when the answer has neither."""
    found: list[list] = []
    nothing = False
    for line in answer.splitlines():
        m = OPERATION.match(line)
        if m:
            found.append([m.group(1), int(m.group(2)), m.group(3)])
        elif re.match(r"^\W*NO CHANGE\W*$", line):
            nothing = True
        elif found and found[-1][0] != "DELETE" and line.strip() and not line.startswith("```"):
            found[-1][2] += "\n" + line
    if not found:
        return [] if nothing else None
    # The numbers shown before the lines, that a model may copy, are not part of the text.
    return [(op, n, re.sub(r"(?m)^\s*\[\d+\]\s?", "", text).strip("\n").rstrip()) for op, n, text in found]


def apply(lines: list[str], operations: list[tuple[str, int, str]]) -> tuple[str, list[dict], list[str]]:
    """The new text, what was done (with the old lines), and what cannot be done."""
    replaced: dict[int, str | None] = {}
    added: dict[int, list[str]] = {}
    done, problems = [], []
    for op, n, text in unshifted(lines, operations):
        if op == "DELETE" and 1 <= n <= len(lines) and not lines[n - 1].strip():
            continue                        # an empty line says nothing
        if not 1 <= n <= len(lines) or not lines[n - 1].strip() and op != "ADD AFTER":
            problems.append(f"{op} {n}: the card has no line numbered {n}")
            continue
        if op != "DELETE" and not text.strip():
            problems.append(f"{op} {n}: no text given")
            continue
        old = lines[n - 1]
        bullet = BULLET.match(old)
        if op == "ADD AFTER":
            if bullet and not BULLET.match(text) and not text.startswith("#"):
                text = bullet.group(1) + text.lstrip()
            added.setdefault(n, []).append(text)
            done.append({"op": "add", "line": n, "new": text})
            continue
        if n in replaced:
            problems.append(f"{op} {n}: line {n} has two operations")
            continue
        if op == "DELETE":
            replaced[n] = None
            done.append({"op": "delete", "line": n, "old": old})
            continue
        if bullet and not BULLET.match(text):
            text = bullet.group(1) + text.lstrip()
        elif bullet:
            text = re.match(r"\s*", old).group() + text.lstrip()
        replaced[n] = text
        if text != old:
            done.append({"op": "replace", "line": n, "old": old, "new": text})
    out = []
    for i, line in enumerate(lines, 1):
        new = replaced.get(i, line)
        out += [new] if new is not None else []
        out += added.get(i, [])
        if i in added and not line.strip() and i < len(lines) and lines[i].strip():
            out.append("")                  # added in the gap before a heading: keeps the gap
    return "\n".join(out), done, problems


def unshifted(lines: list[str], operations: list[tuple[str, int, str]]) -> list[tuple[str, int, str]]:
    """The same operations, where a model that counted its own new lines (ADD AFTER 35, 36, 37
    when 36 is empty) meant one place."""
    out, start, last = [], 0, 0
    for op, n, text in operations:
        if op != "ADD AFTER":
            start = last = 0
        elif start and n == last + 1:       # already found to count its own lines
            last, n = n, start
        elif last and n == last + 1 and n <= len(lines) and not lines[n - 1].strip():
            start, last, n = last, n, last
        else:
            start, last = 0, n
        out.append((op, n, text))
    return out


def removed_words(diff: str) -> set[str]:
    """The names on the lines the change removes, and those of the files it removes or renames."""
    return {w for line in diff.splitlines()
            if line.startswith("-") or re.match(r"=== .* (deleted|renamed to .*) ===$", line)
            for w in WORD.findall(line)}


def losses(lines: list[str], done: list[dict], new_words: set[str], removed: set[str]) -> dict[int, str]:
    """{line: problem} for the lines whose content an update drops though the change does not
    touch it: many of the names they give are still in the code, on no removed line, and in
    none of the new lines."""
    problems = {}
    kept = {w for d in done if "new" in d for w in quoted(d["new"])}
    for d in done:
        names = quoted(d.get("old", "")) & new_words
        dropped = names - removed - kept
        # A deleted line says nothing any more: a third of its names is enough.
        if len(dropped) >= 2 and len(dropped) * (3 if d["op"] == "delete" else 2) > len(names):
            problems[d["line"]] = (
                f"{d['op']} {d['line']}: the card would lose what this line says of "
                f"{', '.join(sorted(dropped)[:6])}, which the change does not touch; "
                f"leave the line, or use ADD AFTER {d['line']} to bring something else")
    gone = {d["line"] for d in done if d["op"] == "delete"}
    for n in sorted(gone):
        if lines[n - 1].startswith("#"):
            after = next((i for i in range(n + 1, len(lines) + 1)
                          if lines[i - 1].strip() and i not in gone), None)
            if after and not lines[after - 1].startswith("#"):
                problems[n] = f"DELETE {n}: this heading still has line {after} under it"
    return problems


def without_losses(lines: list[str], operations: list[tuple[str, int, str]], new_words: set[str],
                   removed: set[str]) -> list[tuple[str, int, str]]:
    """The operations of an answer less those that lose something: their lines stay as they are."""
    while lost := losses(lines, apply(lines, operations)[1], new_words, removed):
        operations = [o for o in operations if o[0] == "ADD AFTER" or o[1] not in lost]
    return operations


def check(done: list[dict], text: str, old_words: set[str], new_words: set[str],
          unknown_files) -> list[str]:
    """What is wrong with an update: a new line that names something the code does not contain,
    or a line left as it was that names something the change removed from the code.
    `unknown_files(line)` lists the file names of a line that match no file of the project."""
    problems = []
    for d in done:
        if d["op"] == "delete":
            continue
        # A name already wrong before the change is not this update's fault.
        gone, before = old_words - new_words, d.get("old", "")
        known = new_words | (quoted(before) - old_words)
        files = {f for f in unknown_files(d["new"])
                 if f not in unknown_files(before) or set(WORD.findall(f)) & gone}
        wrong = sorted((quoted(d["new"]) - known) | files)
        if wrong:
            problems.append(f"{d['op']} {d['line']}: not in the present code: {', '.join(wrong)}")
    fresh = {l for d in done if "new" in d for l in d["new"].splitlines()}
    for line in text.splitlines():
        gone = sorted((quoted(line) & old_words) - new_words) if line not in fresh else []
        if gone:
            problems.append(f"this line still names what the change removed ({', '.join(gone)}): {line.strip()}")
    return problems


def concerned(lines: list[str], names: set[str]) -> list[int]:
    return [i for i, l in enumerate(lines, 1) if quoted(l) & names]


def prompt(topic: str, scope: str, shown: str, lines: list[str], diff: str, cards: str,
           gone: set[str]) -> str:
    """The change first: the server reads it once for all the cards."""
    hint = ""
    dead = concerned(lines, gone)
    if dead:
        names = sorted({w for i in dead for w in quoted(lines[i - 1]) & gone})
        hint = (f"\n\nThe change removed these names from the project: {', '.join(names)}. Lines that "
                f"name them: {', '.join(map(str, dead))}.")
    about = f"Present cards of the changed files:\n{cards}\n\n" if cards else ""
    return (f"What changed in the code:\n\n{diff}\n\n{about}"
            f"Card \"{topic}\". Its scope: {scope}\n\n{shown}{hint}")
