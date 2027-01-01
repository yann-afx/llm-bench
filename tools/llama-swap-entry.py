#!/usr/bin/env python3
"""Add, change or remove a model entry of the llama-swap configuration, safely.

llama-swap reloads its configuration as soon as the file changes, which restarts the model
and breaks a run in progress. Run this tool **between two runs**: with the dashboard open,
submit it in the GPU queue, and it starts when the running job is over:

    tools/submit.py --gpu "tools/llama-swap-entry.py add mymodel-q4 --cmd '…'"

Actions:

    list                                entries of the configuration
    show NAME                           the text of one entry
    add NAME --cmd "COMMAND"            new entry (or --fragment FILE)
    edit NAME --cmd "COMMAND"           replace an entry (or --fragment FILE)
    remove NAME                         remove an entry

--fragment FILE: the entry as YAML, either its body (`cmd: …`, `checkEndpoint: …`) or the
whole entry (`"NAME":` then its body), with any indentation. With --cmd, --check-endpoint
and --ttl add those keys.

Safety:
- the file is edited as text: comments and the other entries stay as they are; with PyYAML
  installed, the result is parsed and checked (only the named entry changed) before writing;
- the previous file is saved in archives/ first;
- --model-file PATH [--size BYTES]: the model file must exist (and have that size), so that
  a run never starts on an incomplete download;
- refused while the dashboard is open, unless run by it (submitted with --gpu) or --force;
- --dry-run prints the change and writes nothing;
- after writing, waits until llama-swap lists the entry (or no longer does), if it runs.

Exit code: 0 done (or nothing to do), 1 refused, or failed after the write (the file is
then written: only the server confirmation failed).
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
import textwrap
import time
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG = Path(os.environ.get("LLAMA_SWAP_CONFIG", ROOT_DIR / "llama-swap.yaml"))
sys.path.insert(0, str(ROOT_DIR))
from benchlib.i18n import _  # noqa: E402

DASHBOARD = ROOT_DIR / ".dashboard"
KEY = re.compile(r'^(\s+)(?:"([^"]+)"|\'([^\']+)\'|([^\s#"\'][^:#]*?))\s*:\s*(#.*)?$')


class Refusal(Exception):
    pass


# --- reading the file as text ----------------------------------------------------------

def section_models(lines: list[str]) -> tuple[int, int]:
    """Lines [start, end) of the `models:` section (after its header line)."""
    start = next((i + 1 for i, l in enumerate(lines) if re.match(r"models\s*:\s*(#.*)?$", l)),
                 None)
    if start is None:
        raise Refusal(_("no `models:` section in the configuration"))
    end = next((i for i in range(start, len(lines))
                if lines[i] and not lines[i][0].isspace() and not lines[i].startswith("#")),
               len(lines))
    return start, end


def entries(lines: list[str]) -> tuple[dict[str, tuple[int, int]], str, int]:
    """{name: (first line, end line)}, the indentation of the entries, the section end.
    An entry runs from its key to its last line indented deeper than the key; comments and
    blank lines after it belong to what follows."""
    start, end = section_models(lines)
    indent = None
    for i in range(start, end):
        m = KEY.match(lines[i])
        if m:
            indent = m.group(1)
            break
    found: dict[str, tuple[int, int]] = {}
    if indent is None:
        return found, "  ", end
    i = start
    while i < end:
        m = KEY.match(lines[i])
        if not m or m.group(1) != indent:
            i += 1
            continue
        name = m.group(2) or m.group(3) or m.group(4)
        j, last = i + 1, i
        while j < end:
            l = lines[j]
            if l.strip():
                if len(l) - len(l.lstrip()) <= len(indent):
                    break
                last = j
            j += 1
        found[name] = (i, last + 1)
        i = last + 1
    return found, indent, end


def fragment_body(text: str, name: str) -> list[str]:
    """Body lines of an entry, without indentation, from a fragment that may hold the whole
    entry (its key first) or only its body."""
    lines = textwrap.dedent(text.expandtabs()).strip("\n").splitlines()
    useful = [k for k, l in enumerate(lines) if l.strip() and not l.lstrip().startswith("#")]
    if useful:
        m = KEY.match(" " + lines[useful[0]])
        if m and (m.group(2) or m.group(3) or m.group(4)) == name:
            lines = textwrap.dedent("\n".join(lines[useful[0] + 1:])).splitlines()
    if not any(l.strip() for l in lines):
        raise Refusal(_("empty fragment"))
    return lines


def entry_text(name: str, body: list[str], indent: str) -> list[str]:
    inner = indent if indent else "  "
    return [f'{indent}"{name}":'] + [(indent + inner + l) if l.strip() else "" for l in body]


def options_body(a) -> list[str]:
    if a.fragment:
        return fragment_body(a.fragment.read_text(), a.name)
    body = ["cmd: >", f"  {' '.join(a.cmd.split())}"]
    if a.check_endpoint:
        body.append(f"checkEndpoint: {a.check_endpoint}")
    if a.ttl is not None:
        body.append(f"ttl: {a.ttl}")
    return body


# --- the change ------------------------------------------------------------------------

def change(text: str, action: str, name: str, body: list[str] | None) -> str:
    lines = text.splitlines()
    found, indent, end = entries(lines)
    if action == "add":
        if name in found:
            raise Refusal(_("entry {name!r} already exists (use edit)").format(name=name))
        # After the last line of the section that is not blank, before the next top key.
        k = end
        while k > 0 and not lines[k - 1].strip():
            k -= 1
        block = ([""] if k and lines[k - 1].strip() and not lines[k - 1].rstrip().endswith(":")
                else []) + entry_text(name, body, indent)
        lines[k:k] = block + ([""] if k < len(lines) and lines[k].strip() else [])
    else:
        if name not in found:
            raise Refusal(_("no entry {name!r} in the configuration").format(name=name))
        i, j = found[name]
        if action == "edit":
            lines[i:j] = entry_text(name, body, indent)
        else:   # remove: the entry, and one blank line after it
            if j < len(lines) and not lines[j].strip() and (i == 0 or not lines[i - 1].strip()):
                j += 1
            del lines[i:j]
    return "\n".join(lines) + "\n"


def check(before: str, after: str, action: str, name: str) -> str | None:
    """With PyYAML: the result parses, and only the entry `name` changed. None if PyYAML is
    missing, otherwise a message."""
    try:
        import yaml
    except ImportError:
        return None
    try:
        a = (yaml.safe_load(before) or {}).get("models") or {}
        b = (yaml.safe_load(after) or {}).get("models") or {}
        rest_a = {k: v for k, v in yaml.safe_load(before).items() if k != "models"}
        rest_b = {k: v for k, v in yaml.safe_load(after).items() if k != "models"}
    except (yaml.YAMLError, AttributeError) as exc:
        raise Refusal(_("the result is not valid YAML: {error}").format(error=exc)) from None
    if rest_a != rest_b or {k: v for k, v in a.items() if k != name} != \
            {k: v for k, v in b.items() if k != name}:
        raise Refusal(_("the change would touch other entries: nothing written"))
    if action == "remove":
        if name in b:
            raise Refusal(_("the entry is still there after the change"))
    elif not isinstance(b.get(name), dict) or "cmd" not in b[name]:
        raise Refusal(_("the new entry has no `cmd`: {entry!r}").format(entry=b.get(name)))
    return _("checked with PyYAML: only this entry changed")


# --- around the change -----------------------------------------------------------------

def dashboard_open() -> bool:
    try:
        os.kill(int((DASHBOARD / "dashboard.pid").read_text().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def lists(url: str) -> set[str] | None:
    """Names llama-swap lists, None if it does not answer."""
    try:
        with urllib.request.urlopen(f"{url.rstrip('/')}/v1/models", timeout=5) as r:
            return {m.get("id") for m in json.load(r).get("data", [])}
    except (OSError, ValueError):
        return None


def wait(url: str, name: str, present: bool, delay: float) -> int:
    if lists(url) is None:
        print(_("llama-swap does not answer at {url}: it will read the file when it starts")
              .format(url=url))
        return 0
    end = time.monotonic() + delay
    while time.monotonic() < end:
        names = lists(url)
        if names is not None and (name in names) == present:
            print((_("llama-swap lists {name}") if present
                   else _("llama-swap no longer lists {name}")).format(name=name))
            return 0
        time.sleep(2)
    print((_("llama-swap does not list {name} after {delay:.0f} s: is it started with "
             "--watch-config?") if present else
           _("llama-swap still lists {name} after {delay:.0f} s: is it started with "
             "--watch-config?")).format(name=name, delay=delay), file=sys.stderr)
    return 1


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog=__doc__.split("\n\n", 1)[1])
    p.add_argument("action", choices=["list", "show", "add", "edit", "remove"])
    p.add_argument("name", nargs="?")
    p.add_argument("--config", type=Path, default=CONFIG,
                   help=_("llama-swap configuration (default: {default})").format(default=CONFIG))
    source = p.add_mutually_exclusive_group()
    source.add_argument("--cmd", help=_("command line of the engine (with ${PORT})"))
    source.add_argument("--fragment", type=Path, help=_("YAML file with the entry"))
    p.add_argument("--check-endpoint", help=_("with --cmd: checkEndpoint, e.g. /v1/models"))
    p.add_argument("--ttl", type=int, help=_("with --cmd: unload after N idle seconds"))
    p.add_argument("--model-file", type=Path, dest="file",
                   help=_("model file that must exist (not the configuration: see --config)"))
    p.add_argument("--size", type=int, help=_("with --model-file: its exact size in bytes"))
    p.add_argument("--dry-run", action="store_true", help=_("show the change, write nothing"))
    p.add_argument("--force", action="store_true",
                   help=_("write even though the dashboard is open (a run may break)"))
    p.add_argument("--url", default="http://localhost:8080", help=_("llama-swap address"))
    p.add_argument("--wait", type=float, default=120,
                   help=_("seconds to wait for llama-swap (0: do not wait)"))
    a = p.parse_args()
    try:
        text = a.config.read_text()
    except OSError as exc:
        print(_("cannot read {path}: {error}").format(path=a.config, error=exc), file=sys.stderr)
        return 1
    try:
        lines = text.splitlines()
        if a.action == "list":
            found, _indent, _end = entries(lines)
            for name, (i, j) in found.items():
                cmd = " ".join(" ".join(lines[i + 1:j]).split())
                print(f"{name:45} {cmd[:90]}")
            return 0
        if not a.name:
            p.error(_("an entry name is needed"))
        if a.action == "show":
            found, _indent, _end = entries(lines)
            if a.name not in found:
                raise Refusal(_("no entry {name!r}").format(name=a.name))
            i, j = found[a.name]
            print("\n".join(lines[i:j]))
            return 0
        if a.action in ("add", "edit") and not (a.cmd or a.fragment):
            p.error(_("{action} needs --cmd or --fragment").format(action=a.action))
        if a.file and (not a.file.is_file()
                          or (a.size is not None and a.file.stat().st_size != a.size)):
            raise Refusal(_("{path} is missing or incomplete").format(path=a.file))
        body = options_body(a) if a.action != "remove" else None
        new = change(text, a.action, a.name, body)
        note = check(text, new, a.action, a.name)
    except Refusal as exc:
        print(_("refused: {reason}; {path} is unchanged").format(reason=exc, path=a.config),
              file=sys.stderr)
        return 1
    diff = difflib.unified_diff(text.splitlines(), new.splitlines(), str(a.config),
                                str(a.config), lineterm="", n=1)
    print("\n".join(diff))
    print(note or _("PyYAML missing: the result was not parsed (pip install pyyaml)"))
    if a.dry_run:
        print(_("dry run: nothing written"))
        return 0
    if dashboard_open() and not os.environ.get("BENCH_EVENTS") and not a.force:
        print(_("refused: the dashboard is open and a run may be going. Submit this command "
                "with tools/submit.py --gpu, so that it runs between two runs (or --force)."),
              file=sys.stderr)
        return 1
    archives = ROOT_DIR / "archives"
    archives.mkdir(exist_ok=True)
    backup = archives / f"llama-swap-{time.strftime('%Y%m%d-%H%M%S')}-before-{a.action}-" \
                            f"{re.sub(r'[^A-Za-z0-9._-]', '_', a.name)}.yaml"
    backup.write_text(text)
    # Atomic write: llama-swap watches this file and must never read a half-written one.
    tmp = a.config.with_name(a.config.name + ".tmp")
    tmp.write_text(new)
    os.replace(tmp, a.config)
    print(_("written; previous version: {path}").format(path=backup.relative_to(ROOT_DIR)))
    if a.wait <= 0:
        return 0
    code = wait(a.url, a.name, a.action != "remove", a.wait)
    if code:
        print(_("note: the file was written; only the server confirmation failed"),
              file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
