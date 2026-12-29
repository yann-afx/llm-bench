"""Search tools for blind tasks (run option --project-view tools).

The model sees the instructions only. Before answering it may call tools, one per turn,
in a ```tool code block:

    ```tool
    search_code "canRead\\(" includes/
    ```

The bench runs the call on the sandbox and sends the output back. When the model has
seen enough, it answers with its changes in the files format (benchlib/edits.py). The
protocol is plain text, so it works with any OpenAI-compatible engine, whether or not
it parses native tool calls; the native form Qwen models slip into
(<tool_call><function=NAME><parameter=K>V</parameter>...) is accepted too, with its
usual slips: a parameter without its name, or the text call inside <tool_call>.

Every tool only reads, and only the files the fixture shows (project_ext and
project_exclude), inside the sandbox.
"""
from __future__ import annotations

import fnmatch
import json
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import edits

MAX_LINES_READ = 250        # lines per read_file call
MAX_HITS = 40               # lines per search_code / find_symbol / callers call
MAX_LINE_CHARS = 200        # a hit longer than this is cut

TOOLS_HELP = """\
Tools (one call per turn, in a ```tool code block, arguments separated by spaces,
quoted with "..." when they contain spaces):
- list_files [DIR]                    the project's files, optionally under DIR
- search_code PATTERN [PATH]          lines matching the regular expression PATTERN
                                      (case-insensitive), optionally only in PATH, a
                                      file, a directory or a glob such as "*.php"
- read_file FILE [START [END]]        lines START to END of FILE (at most {max_lines}
                                      lines per call, exactly as they are in the file)
- find_symbol NAME                    where functions, methods and classes whose name
                                      contains NAME are defined
- callers NAME                        the lines that call the function or method NAME
Example:
```tool
search_code "function upload" includes/
```"""
# Added when the run gives a knowledge base (--project-base).
CARD_HELP = """- read_card NAME                      a card of the knowledge base: a topic ({topics})
                                      or the path of a file
"""

# The same tools, declared to the server (run option --native-tools): each model then calls
# them in the form it was trained on, and the server reads the calls.
_SPECS = {
    "list_files": ("The project's files, optionally under a directory.",
                   {"dir": ("string", "directory", False)}),
    "search_code": ("Lines matching a regular expression (case-insensitive).",
                    {"pattern": ("string", "regular expression", True),
                     "path": ("string", 'only in this file, directory or glob such as "*.php"', False)}),
    "read_file": (f"Lines of a file, exactly as they are in it (at most {MAX_LINES_READ} lines per call).",
                  {"file": ("string", "path of the file", True),
                   "start": ("integer", "first line", False), "end": ("integer", "last line", False)}),
    "find_symbol": ("Where functions, methods and classes whose name contains NAME are defined.",
                    {"name": ("string", "name or part of it", True)}),
    "callers": ("The lines that call a function or method.",
                {"name": ("string", "function or method", True)}),
}


def native_specs(topics: list[str] | None = None) -> list[dict]:
    """The tools in the format of the OpenAI API; read_card only with a knowledge base."""
    specs = dict(_SPECS)
    if topics:
        specs["read_card"] = ("A card of the knowledge base.", {
            "name": ("string", f"a topic ({', '.join(topics)}) or the path of a file", True)})
    return [{"type": "function", "function": {
        "name": name, "description": text, "parameters": {
            "type": "object",
            "properties": {k: {"type": t, "description": d} for k, (t, d, _r) in params.items()},
            "required": [k for k, (_t, _d, r) in params.items() if r]}}}
        for name, (text, params) in specs.items()]


TOOL_BLOCK_RE = re.compile(r"```tool[ \t]*\n(.*?)```", re.DOTALL)
NATIVE_CALL_RE = re.compile(r"<tool_call>\s*(.*?)(?:</tool_call>|\Z)", re.DOTALL)
NATIVE_FUNC_RE = re.compile(r"<function=([\w-]+)>?")
NATIVE_PARAM_RE = re.compile(r"<parameter[=>](.*?)(?:</parameter>|(?=<parameter[=>])|</function>|\Z)", re.DOTALL)
# <function=read_file index.php 1 50> or <function=read_file>index.php</parameter>
TEXT_IN_FUNC_RE = re.compile(r"<function=[\w-]+(?:[ \t]+([^\n<]+?)>?[ \t]*(?=\n|<|\Z)|>[ \t]*([^\s<][^\n<]*))")
# <function=search_code> NEWLINE "x" *.php NEWLINE </function>
BODY_TEXT_RE = re.compile(r"<function=[\w-]+>\s*\n([^<\n]+)\n")
# <read_file>index.php</read_file>
NAME_AS_TAG_RE = re.compile(r"\A<(list_files|search_code|read_file|find_symbol|callers|read_card)>([^<\n]*)")
NAMED_PARAM_RE = re.compile(r"([A-Za-z_]\w*)>(.*)", re.DOTALL)
# <tool_call>tool NEWLINE search_code "x" . NEWLINE </tool>: the text call in native tags
TEXT_IN_NATIVE_RE = re.compile(r"\A(?:tool)?>?\s*((?:list_files|search_code|read_file|find_symbol|callers|read_card)\b[^\n<]*)")
# <parameter=tool> NEWLINE read_file a.php: the text call as the value of a parameter
TEXT_IN_PARAM_RE = re.compile(r"<parameter=tool>\s*((?:list_files|search_code|read_file|find_symbol|callers|read_card)\b[^\n<]*)")
# <parameter=a.php 275 295: a file and its lines in one parameter
FILE_AND_LINES_RE = re.compile(r"(\S+)\s+(\d+)>?(?:\s+(\d+))?")
# Native parameter names accepted for each positional argument.
NATIVE_SLOTS = {
    "list_files": [("dir", "path", "directory")],
    "search_code": [("pattern", "regex", "query"), ("path", "file", "dir", "file_path")],
    "read_file": [("file", "path", "file_path", "filename"), ("start", "start_line"), ("end", "end_line")],
    "find_symbol": [("name", "symbol")],
    "callers": [("name", "symbol", "function")],
    "read_card": [("name", "card", "topic", "file", "path")],
}
# <parameter=index.php> NEWLINE 251: a value written where the name should be
VALUE_AS_NAME_RE = re.compile(r"(\S*[./]\S*)>\s*(?:\n(.*))?", re.DOTALL)
QUOTED_RE = re.compile(r"""(["'])((?:\\.|(?!\1).)*)\1(?:\s+(\S+))?""", re.DOTALL)

PHP_DEF_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|static|final|abstract)\s+)*function\s+&?(\w+)\s*\(", re.IGNORECASE)
CLASS_RE = re.compile(r"^\s*(?:(?:abstract|final)\s+)*(class|interface|trait)\s+(\w+)", re.IGNORECASE)
# Strings and line comments, left out when counting braces (approximate: enough to know
# whether a function is inside a class).
STRING_OR_COMMENT_RE = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|//.*$|#.*$")
JS_DEF_RE = re.compile(r"^\s*(?:(?:var|let|const)\s+)?(\w+)\s*[:=]\s*function\b")


@dataclass
class Call:
    name: str
    args: list[str] = field(default_factory=list)
    error: str | None = None     # the call could not be read


def _text_call(line: str) -> Call:
    try:
        words = shlex.split(line)
    except ValueError as e:
        return Call("?", error=f"cannot read the call ({e}): {line.strip()}")
    return Call(words[0], words[1:]) if words else Call("?", error="empty tool block")


def _native_args(name: str, body: str) -> list[str]:
    """Arguments of a native call, in positional order. Named parameters take their place;
    those written without a name (<parameter=index.php</parameter>) fill the others."""
    named, unnamed = {}, []
    for raw in NATIVE_PARAM_RE.findall(body):
        value = re.sub(r"</[^>\n]*>?$", "", raw.strip()).strip()     # index.php</index.php
        if m := NAMED_PARAM_RE.fullmatch(value):
            named[m.group(1)] = m.group(2).strip()
        elif m := VALUE_AS_NAME_RE.fullmatch(value):
            unnamed += [v.strip() for v in m.groups() if v and v.strip()]
        elif m := QUOTED_RE.fullmatch(value):
            unnamed += [v for v in m.group(2, 3) if v]
        elif name == "read_file" and (m := FILE_AND_LINES_RE.fullmatch(value)):
            unnamed += [v for v in m.groups() if v]
        elif value:
            unnamed.append(value[1:] if value[0] in "\"'" else value)   # quote never closed
    args = []
    for aliases in NATIVE_SLOTS.get(name, []):
        key = next((k for k in aliases if k in named), None)
        args.append(named.pop(key) if key else unnamed.pop(0) if unnamed else "")
    while args and not args[-1]:
        args.pop()
    return args + list(named.values()) + unnamed


def parse_call(text: str) -> Call | None:
    """The tool call of a turn, or None if the turn has none (it is then the answer)."""
    blocks = TOOL_BLOCK_RE.findall(text)
    if blocks:
        return _text_call(next((l for l in blocks[-1].splitlines() if l.strip()), ""))
    native = NATIVE_CALL_RE.findall(text)
    if native and not edits.BLOCK_RE.search(text):
        body = native[-1]
        if m := TEXT_IN_PARAM_RE.search(body):
            return _text_call(m.group(1))
        if func := NATIVE_FUNC_RE.search(body):
            if (m := TEXT_IN_FUNC_RE.search(body)) and (inline := m.group(1) or m.group(2)):
                call = _text_call(f"{func.group(1)} {inline}")
                if len(call.args) > 1 or call.error:
                    return call
                body = f"<parameter={call.args[0]}</parameter>" + body if call.args else body
            args = _native_args(func.group(1), body)
            if not args and (m := BODY_TEXT_RE.search(body)):
                return _text_call(f"{func.group(1)} {m.group(1)}")
            return Call(func.group(1), args)
        if m := NAME_AS_TAG_RE.match(body):
            return _text_call(f"{m.group(1)} {m.group(2)}")
        if m := TEXT_IN_NATIVE_RE.match(body):
            return _text_call(m.group(1))
        return Call("?", error="tool call without a function name")
    return None


def native_call(call: dict) -> Call:
    """A call returned by the server (OpenAI format): its arguments, in positional order."""
    func = call.get("function") or {}
    name = func.get("name") or "?"
    try:
        given = json.loads(func.get("arguments") or "{}")
    except json.JSONDecodeError as e:
        return Call(name, error=f"arguments are not valid JSON ({e})")
    if not isinstance(given, dict):
        return Call(name, error="arguments must be a JSON object")
    named = {k: str(v) for k, v in given.items() if v is not None}
    args = []
    for aliases in NATIVE_SLOTS.get(name, []):
        key = next((k for k in aliases if k in named), None)
        args.append(named.pop(key) if key else "")
    while args and not args[-1]:
        args.pop()
    return Call(name, args + list(named.values()))


class ProjectTools:
    def __init__(self, root: Path, files: list[str], card: Callable[[str], str] | None = None):
        self.card = card           # reads a card of the knowledge base, when there is one
        self.root = root
        self.files = files                  # relative paths shown to the model
        self._symbols: list[tuple[str, int, str, str]] | None = None

    def files_changed(self, files: list[str]) -> None:
        """The project moved: forget what was read of it."""
        self.files, self._symbols = files, None

    # --- helpers ---------------------------------------------------------------------

    def _text(self, rel: str) -> str:
        return (self.root / rel).read_text(errors="replace")

    def _select(self, path: str | None) -> list[str]:
        if not path or path.strip() in (".", "./"):
            return self.files
        norm = edits.safe_path(path)
        if norm is None:
            return []
        if any(c in norm for c in "*?["):
            return [f for f in self.files
                    if fnmatch.fnmatch(f, norm) or fnmatch.fnmatch(f.rsplit("/", 1)[-1], norm)]
        if norm in self.files:
            return [norm]
        prefix = norm.rstrip("/") + "/"
        return [f for f in self.files if f.startswith(prefix)]

    @staticmethod
    def _cut(line: str) -> str:
        line = line.rstrip("\n")
        return line if len(line) <= MAX_LINE_CHARS else line[:MAX_LINE_CHARS] + " [...]"

    @staticmethod
    def _capped(hits: list[str], what: str) -> str:
        if not hits:
            return f"no {what}"
        more = len(hits) - MAX_HITS
        out = "\n".join(hits[:MAX_HITS])
        return out + (f"\n[... {more} more {what} not shown: narrow the search]" if more > 0 else "")

    def symbols(self) -> list[tuple[str, int, str, str]]:
        """(file, line, kind, qualified name) of every definition, by regular expressions:
        PHP functions, methods, classes; JavaScript functions."""
        if self._symbols is None:
            found = []
            for rel in self.files:
                cls, cls_depth, depth, opened = None, 0, 0, False
                for i, line in enumerate(self._text(rel).splitlines(), 1):
                    if m := CLASS_RE.match(line):
                        cls, cls_depth, opened = m.group(2), depth, False
                        found.append((rel, i, m.group(1).lower(), cls))
                    elif m := PHP_DEF_RE.match(line):
                        if cls and depth > cls_depth:
                            found.append((rel, i, "method", f"{cls}::{m.group(1)}"))
                        else:
                            found.append((rel, i, "function", m.group(1)))
                    elif rel.endswith(".js") and (m := JS_DEF_RE.match(line)):
                        found.append((rel, i, "function", m.group(1)))
                    code = STRING_OR_COMMENT_RE.sub("", line)
                    depth += code.count("{") - code.count("}")
                    opened = opened or depth > cls_depth
                    if cls and opened and depth <= cls_depth:
                        cls = None
            self._symbols = found
        return self._symbols

    # --- tools -----------------------------------------------------------------------

    def list_files(self, d: str | None = None) -> str:
        chosen = self._select(d)
        return "\n".join(chosen) if chosen else f"no file under {d}"

    def search_code(self, pattern: str, path: str | None = None) -> str:
        if r"\|" in pattern and not re.search(r"(?<!\\)\|", pattern):
            pattern = pattern.replace(r"\|", "|")      # "or" written as in grep
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error as e:
            return f"invalid regular expression: {e}"
        chosen = self._select(path)
        if not chosen:
            return f"no file matches {path}"
        hits = [f"{rel}:{i}: {self._cut(line)}" for rel in chosen
                for i, line in enumerate(self._text(rel).splitlines(), 1) if rx.search(line)]
        return self._capped(hits, "matching lines")

    def read_file(self, rel: str, start: str | None = None, end: str | None = None) -> str:
        norm = edits.safe_path(rel)
        if norm not in self.files:
            return f"no such file: {rel} (see list_files)"
        lines = self._text(norm).splitlines(keepends=True)
        try:
            a = max(1, int(start)) if start else 1
            b = int(end) if end else a + MAX_LINES_READ - 1
        except ValueError:
            return "START and END must be line numbers"
        b = min(b, len(lines), a + MAX_LINES_READ - 1)
        if a > len(lines):
            return f"{norm} has only {len(lines)} lines"
        head = f"{norm}, lines {a}-{b} of {len(lines)}:\n"
        tail = "" if b == len(lines) else f"\n[... file continues: read_file {norm} {b + 1}]"
        return head + "```\n" + "".join(lines[a - 1:b]) + "```" + tail

    def find_symbol(self, name: str) -> str:
        low = name.lower().split("::")[-1]
        hits = [f"{rel}:{i}: {kind} {qn}" for rel, i, kind, qn in self.symbols()
                if low in qn.lower().split("::")[-1]]
        return self._capped(hits, "definitions")

    def callers(self, name: str) -> str:
        short = re.escape(name.split("::")[-1].split("->")[-1])
        rx = re.compile(rf"(?:->|::|\b){short}\s*\(", re.IGNORECASE)
        defs = {(rel, i) for rel, i, _, _ in self.symbols()}
        hits = [f"{rel}:{i}: {self._cut(line.strip())}" for rel in self.files
                for i, line in enumerate(self._text(rel).splitlines(), 1)
                if rx.search(line) and (rel, i) not in defs]
        return self._capped(hits, "calls")

    def run(self, call: Call) -> str:
        if call.error:
            return f"Error: {call.error}"
        tool = {"list_files": (self.list_files, 0, 1), "search_code": (self.search_code, 1, 2),
                "read_file": (self.read_file, 1, 3), "find_symbol": (self.find_symbol, 1, 1),
                "callers": (self.callers, 1, 1)}
        if self.card:
            tool["read_card"] = (self.card, 1, 1)
        names, tool = ", ".join(tool), tool.get(call.name)
        if tool is None:
            return f"Error: unknown tool {call.name!r}. Tools: {names}."
        func, low, high = tool
        if not low <= len(call.args) <= high or (low and not call.args[0]):
            return f"Error: {call.name} takes {low} to {high} argument(s), got {len(call.args)}."
        try:
            return func(*call.args)
        except OSError as e:
            return f"Error: {e}"
