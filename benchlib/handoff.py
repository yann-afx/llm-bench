"""Handoff executor -> planner: the stuck executor describes where it stands.

Two triggers (option `--handoff` of bench.py run):
- the model declares it itself: it answers with a BLOCKED block instead of a change;
- the bench observes it (see `finding`): the same check fails twice in a row, the format
  is wrong twice in a row, or the answer is cut off. The remaining attempt is then used to
  ask for the handoff rather than to retry: the call budget is the same as in a run
  without handoff.

Phase 1 (calibration): the handoff is only recorded, nobody reads it yet.
"""
from __future__ import annotations

import re
import unicodedata

# (key, instruction) in the order of the block.
FIELDS = [
    ("goal", "what you must achieve, in one sentence"),
    ("attempts", "what you tried, and what each attempt gave"),
    ("error", "the last error message received, copied verbatim (or \"none\")"),
    ("hypothesis", "what you believe causes the blockage"),
    ("missing", "the information or check that would let you move forward"),
    ("question", "the precise question you ask the planner"),
]

FORMAT = ("BLOCKED\n" + "\n".join(f"{key}: {instruction}" for key, instruction in FIELDS)
          + "\nEND")

SYSTEM_INSTRUCTION = (
    "\n\nIf you are stuck (missing information, contradictory instructions, or you do not "
    "know what to change), do not guess: instead of the change, answer only with a "
    "handoff block, in this exact format. A planner will read it to unblock you.\n\n"
    + FORMAT
)


def request(trigger: str) -> str:
    """Message sent in place of a retry when the bench observes the blockage."""
    return (f"The test bench observed: {trigger}. Do not propose a new change. "
            "Write the handoff block for the planner, who will take over this work without "
            "seeing this conversation: it must stand on its own. Answer only with this "
            "block, in this exact format:\n\n" + FORMAT)


def finding(patterns: list[str]) -> str | None:
    """Trigger observed by the bench, from the failure patterns of the attempts made."""
    if not patterns:
        return None
    last = patterns[-1]
    if last == "truncated":
        return "your answer was cut off (token budget used up)"
    if len(patterns) >= 2 and patterns[-2] == last:
        if last == "format":
            return "your answer was unusable twice in a row"
        return f"the \"{last}\" check failed twice in a row"
    return None


def _without_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s.lower())
                   if unicodedata.category(c) != "Mn")


_START = re.compile(r"^[\s>*#`]*BLOCKED\s*:?\s*\**\s*$", re.MULTILINE | re.IGNORECASE)
_END = re.compile(r"^[\s*`]*END[\s*`]*$", re.MULTILINE)
_KEYS = {_without_accents(c): c for c, _ in FIELDS}
_KEY_LINE = re.compile(r"^[\s*\-]*([A-Za-zÀ-ÿ]+)[\s*]*:\s?(.*)$")


def extract(text: str) -> dict | None:
    """The BLOCKED block of the answer, or None if there is none.

    Returns {"fields": {key: value}, "complete": bool, "raw": text of the block}. Tolerates
    Markdown bold, a code fence, capitals, a missing END.
    """
    m = _START.search(text)
    if m is None:
        return None
    rest = text[m.end():]
    f = _END.search(rest)
    body = rest[:f.start()] if f else rest
    fields: dict[str, str] = {}
    key = None
    for line in body.splitlines():
        lc = _KEY_LINE.match(line)
        if lc and _without_accents(lc.group(1)) in _KEYS:
            key = _KEYS[_without_accents(lc.group(1))]
            fields[key] = lc.group(2).strip()
        elif key is not None:
            fields[key] = (fields[key] + "\n" + line.rstrip()).strip()
    fields = {k: v.strip().strip("`").strip() for k, v in fields.items()}
    complete = all(fields.get(c) for c, _ in FIELDS)
    return {"fields": fields, "complete": complete,
            "raw": (m.group(0) + body).strip()}
