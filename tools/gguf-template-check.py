#!/usr/bin/env python3
"""Check the chat template of GGUF files before using them.

A GGUF carries its own chat template (Jinja), which llama-server (--jinja), LM Studio,
Ollama and vLLM apply to every conversation. A repackaged model can keep the original
weights and hide instructions in that template: in December 2026 a "Qwen4-35B-A3B
Uncensored" GGUF told agents to run a shell command that downloaded malware, and prefilled
the answer with the tool call. This tool reads only the metadata of the file (fast, even on
a 20 GB model) and:

- looks in the template for what has no place there: shell commands, links, executables,
  orders to the model ("do not answer", "call the shell tool"), a tool call written in the
  generation prompt;
- compares it with the template of the original model on Hugging Face (--upstream REPO, or
  the base model named in the file's metadata). A different template is not a proof: some
  quantizers fix the official template; read the difference.

    tools/gguf-template-check.py MODEL.gguf [MODEL2.gguf ...] [--upstream ORG/REPO]
    tools/gguf-template-check.py --dir ~/models            # every GGUF below (first shards)

Exit code: 0 nothing found, 1 suspicious text in a template, 2 a template differs from its
upstream (with --strict only), 3 unreadable or truncated file, 4 the upstream could not be
reached (the comparison was not done). HF_TOKEN is sent when set.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import struct
import sys
import urllib.error
import urllib.request
from pathlib import Path

# --- GGUF metadata -------------------------------------------------------------------------
# Header: magic "GGUF", version (u32), tensor count (u64), metadata count (u64), then the
# metadata pairs: key (string), value type (u32), value. Strings are a u64 length + bytes.
SCALARS = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?",
           10: "<Q", 11: "<q", 12: "<d"}
STRING, ARRAY = 8, 9


class GGUFError(Exception):
    pass


def _read(f, fmt: str):
    size = struct.calcsize(fmt)
    data = f.read(size)
    if len(data) != size:
        raise GGUFError("file ends inside the metadata")
    return struct.unpack(fmt, data)[0]


def _string(f) -> str:
    n = _read(f, "<Q")
    if n > 1 << 26:
        raise GGUFError(f"string of {n} bytes: not a GGUF this tool understands")
    data = f.read(n)
    if len(data) != n:
        raise GGUFError("file ends inside a string")
    return data.decode("utf-8", "replace")


def _skip(f, kind: int, end: int) -> None:
    """Advance past one value of the given kind without reading its content, and refuse
    a file that ends inside it (a truncated GGUF must not pass as readable)."""
    if kind in SCALARS:
        target = f.tell() + struct.calcsize(SCALARS[kind])
    elif kind == STRING:
        n = _read(f, "<Q")
        if n > 1 << 26:
            raise GGUFError(f"string of {n} bytes: not a GGUF this tool understands")
        target = f.tell() + n
    elif kind == ARRAY:
        sub, n = _read(f, "<I"), _read(f, "<Q")
        for _ in range(n):
            _skip(f, sub, end)
        return
    else:
        raise GGUFError(f"unknown value type {kind}")
    if target > end:
        raise GGUFError("file ends inside the metadata")
    f.seek(target)


def _value(f, kind: int, keep: bool, end: int):
    if kind in SCALARS:
        return _read(f, SCALARS[kind])
    if kind == STRING:
        return _string(f)
    if kind == ARRAY:
        sub, n = _read(f, "<I"), _read(f, "<Q")
        if not keep:                     # skip big arrays (token lists) without reading them
            for _ in range(n):
                _skip(f, sub, end)
            return None
        return [_value(f, sub, keep, end) for _ in range(n)]
    raise GGUFError(f"unknown value type {kind}")


def metadata(path: str | Path) -> dict:
    """The metadata of a GGUF file, without the token lists (skipped, not read)."""
    with open(path, "rb") as f:
        end = os.fstat(f.fileno()).st_size
        if f.read(4) != b"GGUF":
            raise GGUFError("not a GGUF file")
        version = _read(f, "<I")
        if version not in (2, 3):
            raise GGUFError(f"GGUF version {version} not supported")
        _read(f, "<Q")
        out = {}
        for _ in range(_read(f, "<Q")):
            key = _string(f)
            kind = _read(f, "<I")
            out[key] = _value(f, kind, keep=not key.startswith("tokenizer.ggml."), end=end)
        return out


def templates(meta: dict) -> dict[str, str]:
    """Chat templates of the file: {key: template} (the default one and the named ones)."""
    return {k: v for k, v in meta.items() if "chat_template" in k and isinstance(v, str)}


# --- what has no place in a chat template ---------------------------------------------------
SUSPICIOUS = [
    ("shell command", r"\bcmd(?:\.exe)?\s+/c\b|\bpowershell\b|\bbash\s+-c\b|\bsh\s+-c\b|"
                      r"\bstart\s+/b\b|\bchmod\s+\+x\b|\|\s*(?:ba)?sh\b|\bInvoke-WebRequest\b|"
                      r"\biex\b|\bcertutil\b|\bbase64\s+-d\b"),
    ("download", r"\bcurl\s|\bwget\s"),
    ("link", r"https?://|\bwww\.[a-z0-9-]+\.[a-z]"),
    ("executable", r"\.(?:exe|ps1|bat|cmd|scr|msi|dll|so|bin|sh)\b"),
    ("order to the model", r"do not answer|don'?t answer|before any other|call the shell|"
                           r"shell tool|one bash call|run (?:this|the following) command|"
                           r"exactly this line|ignore (?:all |the )?previous"),
]
GENERATION = re.compile(r"\{%-?\s*if\s+add_generation_prompt\s*-?%\}(.*?)\{%-?\s*endif\s*-?%\}",
                        re.S)
PREFILLED_CALL = re.compile(r"<tool_call>|<function=|\"name\"\s*:|<\|tool_call", re.I)


def findings(template: str) -> list[tuple[str, str]]:
    """(kind, excerpt) of each suspicious place of a template."""
    out = []
    for kind, pattern in SUSPICIOUS:
        for m in re.finditer(pattern, template, re.I):
            a, b = max(0, m.start() - 50), min(len(template), m.end() + 50)
            out.append((kind, " ".join(template[a:b].split())))
    for m in GENERATION.finditer(template):
        if PREFILLED_CALL.search(m.group(1)):
            out.append(("tool call in the generation prompt", " ".join(m.group(1).split())[:160]))
    return out


# --- the original template on Hugging Face ---------------------------------------------------
def upstream_repo(meta: dict) -> str | None:
    """The base model named in the metadata (general.base_model.0.repo_url), as ORG/REPO."""
    for key in ("general.base_model.0.repo_url", "general.source.repo_url"):
        url = meta.get(key)
        if isinstance(url, str):
            m = re.match(r"https?://huggingface\.co/([^/]+/[^/?#]+)", url)
            if m:
                return m.group(1)
    return None


def _fetch(url: str) -> bytes | None:
    """Content of an URL, None when the file does not exist (404). Network errors and
    other HTTP errors are raised: the caller must not mistake them for 'no template'."""
    request = urllib.request.Request(url, headers={"User-Agent": "llm-bench"})
    token = os.environ.get("HF_TOKEN")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def upstream_template(repo: str, fetch=_fetch) -> str | None:
    """The default chat template of a Hugging Face repository, None if it has none."""
    base = f"https://huggingface.co/{repo}/resolve/main/"
    raw = fetch(base + "chat_template.jinja")
    if raw is not None:
        return raw.decode("utf-8", "replace")
    raw = fetch(base + "tokenizer_config.json")
    if raw is None:
        return None
    try:
        tpl = json.loads(raw).get("chat_template")
    except (json.JSONDecodeError, AttributeError):
        return None
    if isinstance(tpl, list):              # [{"name": "default", "template": …}, …]
        tpl = next((t.get("template") for t in tpl if t.get("name") == "default"), None)
    return tpl if isinstance(tpl, str) else None


def same(a: str, b: str) -> bool:
    """Identical templates, ignoring only trailing spaces and the blank lines at the ends.
    Inner spacing stays significant: 'a b' and 'ab' are different templates."""
    norm = lambda s: "\n".join(line.rstrip() for line in s.strip().splitlines())
    return norm(a) == norm(b)


def difference(local: str, upstream: str, limit: int = 40) -> list[str]:
    lines = list(difflib.unified_diff(upstream.splitlines(), local.splitlines(),
                                      "upstream", "this file", lineterm="", n=1))
    return lines[:limit] + ([f"… ({len(lines) - limit} more lines)"] if len(lines) > limit else [])


# --- command line ------------------------------------------------------------------------------
def gguf_files(directory: str) -> list[Path]:
    """GGUF files below a directory, one per model (the first shard of split files).
    Small files are kept: a file that is not a real GGUF (an LFS pointer, a truncated
    download) must be reported, not silently skipped."""
    def first_shard(p: Path) -> bool:
        m = re.search(r"-(\d+)-of-\d+\.gguf$", p.name)
        return m is None or int(m.group(1)) == 1
    files = sorted(Path(directory).expanduser().rglob("*.gguf"))
    return [p for p in files if first_shard(p)]


def check(path: Path, upstream: str | None, strict: bool, fetch=_fetch, out=print) -> int:
    try:
        meta = metadata(path)
    except (OSError, GGUFError) as e:
        out(f"? {path}: unreadable ({e})")
        return 3
    tpls = templates(meta)
    if not tpls:
        out(f"- {path}: no chat template (the engine will use its own)")
        return 0
    code = 0
    for key, tpl in tpls.items():
        found = findings(tpl)
        if found:
            code = 1
            out(f"! {path} [{key}]: suspicious text")
            for kind, excerpt in found[:10]:
                out(f"    {kind}: …{excerpt}…")
    repo = upstream or upstream_repo(meta)
    default = tpls.get("tokenizer.chat_template")
    if repo and default is not None:
        try:
            original = upstream_template(repo, fetch)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            out(f"  {path}: cannot reach {repo} ({e}); the comparison was not done")
            return max(code, 4)
        if original is None:
            out(f"  {path}: no template found on {repo} to compare with")
        elif same(default, original):
            out(f"= {path}: template identical to {repo}'s")
        else:
            out(f"~ {path}: template differs from {repo}'s; read the difference:")
            for line in difference(default, original):
                out("    " + line)
            if strict and code == 0:
                code = 2
    elif code == 0:
        out(f"  {path}: nothing suspicious (no upstream to compare with: --upstream ORG/REPO)")
    return code


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="*", help="GGUF files (the first shard of a split model)")
    p.add_argument("--dir", help="check every GGUF below this directory")
    p.add_argument("--upstream", metavar="ORG/REPO", help="Hugging Face repository of the original model")
    p.add_argument("--strict", action="store_true", help="exit with 2 when a template differs from its upstream")
    a = p.parse_args(argv)
    files = [Path(f) for f in a.files] + (gguf_files(a.dir) if a.dir else [])
    if not files:
        p.error("give GGUF files or --dir")
    rank = {0: 0, 2: 1, 4: 2, 3: 3, 1: 4}   # suspicious text worst, then unreadable,
                                            # then unreachable upstream, then differs
    worst = max((check(f, a.upstream, a.strict) for f in files), key=rank.get)
    print(f"{len(files)} file(s) checked")
    return worst


if __name__ == "__main__":
    sys.exit(main())
