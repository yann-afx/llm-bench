"""Tool watch: follow the engines, models and tools you use or set aside, and notice when
something changes that is worth a new trial.

    ./bench.py watch                  checks every item, prints and records what changed
    ./bench.py watch --due            same, only if the last check is older than the interval
    ./bench.py watch list             the items and what was last seen, without network
    ./bench.py watch seen NAME|--all  a change has been looked at: it is no longer reported

The list is a TOML file (watch.toml at the root, or --watch FILE; watch.example.toml is
the model):

    [defaults]
    interval_hours = 24          # --due: how old the last check may be
    trial_profile = "smoke"      # profile of the trial commands proposed for a change

    [item.llama-cpp]
    source = "github"            # github | npm | pypi | hf | hf-author
    repo = "ggml-org/llama.cpp"
    status = "adopted"           # adopted | watching | dropped
    version = "b7400"            # the one in use (optional): a newer one is a change
    llama_swap = ["qwen4-direct"]  # entries that depend on it: trial commands for them

    [item.some-tool]
    source = "npm"
    package = "@scope/tool"
    status = "dropped"
    reason = "no PHP support"
    revisit_if = ["PHP support"]   # what would make it worth a new look

Sources: `github` (latest release, else latest tag; GITHUB_TOKEN raises the rate limit),
`npm` and `pypi` (latest version), `hf` (last commit of a Hugging Face repository), and
`hf-author` (the newest repositories of an author or organisation, `match` filters their
names with a regular expression; HF_TOKEN is sent when set).

What was observed and what you have seen are kept in results/watch/state.json; each check
writes results/watch/<date>.md and .json. A change is reported until `watch seen`: the
report is meant to be read by you or by your agent (AGENTS.md, "Tool watch"), who judges it
against `reason` and `revisit_if` and prepares a trial, launched only with your agreement.
"""
from __future__ import annotations

import json
import os
import re
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .i18n import _

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILE = ROOT / "watch.toml"
EXAMPLE_FILE = ROOT / "watch.example.toml"
FOLDER = ROOT / "results" / "watch"

SOURCES = ("github", "npm", "pypi", "hf", "hf-author")
STATUSES = ("adopted", "watching", "dropped")
AUTHOR_LIMIT = 20          # newest repositories looked at for an hf-author item
NOTES_LIMIT = 3000         # characters of release notes kept in the report
USER_AGENT = "llm-bench-watch"


class WatchError(Exception):
    pass


# ── the list ──────────────────────────────────────────────────────────────────────────

def load(path: Path | None = None) -> dict:
    """The watch list, checked. Without a file: an empty list (and a hint)."""
    path = path or DEFAULT_FILE
    if not path.exists():
        return {"_path": path, "defaults": {}, "item": {}, "_missing": True}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise WatchError(f"{path}: {exc}") from exc
    data.setdefault("defaults", {})
    data.setdefault("item", {})
    for name, item in data["item"].items():
        _check_item(name, item)
    from . import discover
    try:
        discover.check(data)
    except discover.DiscoverError as exc:
        raise WatchError(str(exc)) from exc
    data["_path"] = path
    return data


_KEY = {"github": "repo", "hf": "repo", "npm": "package", "pypi": "package",
        "hf-author": "author"}


def _check_item(name: str, item: dict) -> None:
    source = item.get("source")
    if source not in SOURCES:
        raise WatchError(_("item {name}: source must be one of {sources}").format(
            name=name, sources=", ".join(SOURCES)))
    if not item.get(_KEY[source]):
        raise WatchError(_("item {name}: key {key} is missing").format(
            name=name, key=_KEY[source]))
    status = item.setdefault("status", "watching")
    if status not in STATUSES:
        raise WatchError(_("item {name}: status must be one of {statuses}").format(
            name=name, statuses=", ".join(STATUSES)))
    if "match" in item:
        re.compile(item["match"])


# ── sources ───────────────────────────────────────────────────────────────────────────

@dataclass
class Observation:
    latest: str                    # version, commit, or (hf-author) newest repository
    date: str = ""                 # ISO date of the latest version when known
    url: str = ""                  # where to read about it
    notes: str = ""                # release notes, shortened
    names: list[str] = field(default_factory=list)   # hf-author: repositories seen


Fetch = Callable[[str, dict], object]   # (url, headers) -> decoded JSON


def http_json(url: str, headers: dict) -> object:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def _github_headers() -> dict:
    token = os.environ.get("GITHUB_TOKEN")
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _hf_headers() -> dict:
    token = os.environ.get("HF_TOKEN")
    return {"Authorization": f"Bearer {token}"} if token else {}


def observe(item: dict, fetch: Fetch = http_json) -> Observation:
    source = item["source"]
    if source == "github":
        repo = item["repo"]
        try:
            r = fetch(f"https://api.github.com/repos/{repo}/releases/latest", _github_headers())
            return Observation(r["tag_name"], (r.get("published_at") or "")[:10],
                               r.get("html_url", ""), (r.get("body") or "")[:NOTES_LIMIT])
        except urllib.error.HTTPError as exc:
            if exc.code != 404:      # 404: no release, only tags
                raise
        tags = fetch(f"https://api.github.com/repos/{repo}/tags?per_page=1", _github_headers())
        if tags:
            return Observation(tags[0]["name"], "",
                               f"https://github.com/{repo}/releases/tag/{tags[0]['name']}")
        # Neither release nor tag: the last commit of the default branch.
        commits = fetch(f"https://api.github.com/repos/{repo}/commits?per_page=1",
                        _github_headers())
        if not commits:
            raise WatchError(_("no release, no tag and no commit"))
        c = commits[0]
        return Observation(c["sha"][:12], (c.get("commit", {}).get("committer", {})
                                           .get("date") or "")[:10],
                           f"https://github.com/{repo}/commits",
                           (c.get("commit", {}).get("message") or "")[:NOTES_LIMIT])
    if source == "npm":
        package = item["package"]
        r = fetch(f"https://registry.npmjs.org/{urllib.parse.quote(package, safe='@')}", {})
        latest = r["dist-tags"]["latest"]
        return Observation(latest, (r.get("time", {}).get(latest) or "")[:10],
                           f"https://www.npmjs.com/package/{package}")
    if source == "pypi":
        package = item["package"]
        r = fetch(f"https://pypi.org/pypi/{package}/json", {})
        latest = r["info"]["version"]
        files = r.get("releases", {}).get(latest) or [{}]
        return Observation(latest, (files[0].get("upload_time") or "")[:10],
                           f"https://pypi.org/project/{package}/{latest}/")
    if source == "hf":
        repo = item["repo"]
        r = fetch(f"https://huggingface.co/api/models/{repo}", _hf_headers())
        return Observation(r["sha"][:12], (r.get("lastModified") or "")[:10],
                           f"https://huggingface.co/{repo}/commits/main")
    # hf-author
    author = item["author"]
    r = fetch("https://huggingface.co/api/models?" + urllib.parse.urlencode(
        {"author": author, "sort": "createdAt", "direction": -1, "limit": AUTHOR_LIMIT}),
        _hf_headers())
    pattern = re.compile(item["match"], re.I) if item.get("match") else None
    names = [m["id"] for m in r if not pattern or pattern.search(m["id"])]
    if not names:
        return Observation("", url=f"https://huggingface.co/{author}")
    return Observation(names[0], (r[0].get("createdAt") or "")[:10],
                       f"https://huggingface.co/{author}", names=names)


# ── state and changes ─────────────────────────────────────────────────────────────────

def state_file(folder: Path = FOLDER) -> Path:
    return folder / "state.json"


def load_state(folder: Path = FOLDER) -> dict:
    try:
        return json.loads(state_file(folder).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"checked": None, "items": {}}


def save_state(state: dict, folder: Path = FOLDER) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tmp = state_file(folder).with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(state_file(folder))


@dataclass
class Change:
    name: str
    item: dict
    seen: str | list | None
    observation: Observation
    new_names: list[str] = field(default_factory=list)   # hf-author


def update(data: dict, state: dict, fetch: Fetch = http_json,
           now: Callable[[], str] | None = None) -> tuple[list[Change], dict[str, str]]:
    """Observes every item, records it in `state`, and returns the changes not yet seen
    and the errors (name -> message). The first observation of an item is its baseline,
    unless the item gives the version in use and the observed one differs."""
    now = now or (lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    changes, errors = [], {}
    items = state.setdefault("items", {})
    for name, item in data["item"].items():
        entry = items.setdefault(name, {})
        try:
            obs = observe(item, fetch)
        except (urllib.error.URLError, OSError, KeyError, ValueError, TypeError,
                WatchError) as exc:
            entry["error"] = errors[name] = str(exc) or type(exc).__name__
            continue
        entry.pop("error", None)
        entry["last"] = obs.__dict__
        if item["source"] == "hf-author":
            if "seen" not in entry:
                entry["seen"] = obs.names
            new = [n for n in obs.names if n not in entry["seen"]]
            if new:
                changes.append(Change(name, item, entry["seen"], obs, new))
            continue
        if "seen" not in entry:
            entry["seen"] = item.get("version") or obs.latest
        if obs.latest and not same(obs.latest, entry["seen"]):
            changes.append(Change(name, item, entry["seen"], obs))
    state["checked"] = now()
    return changes, errors


_HEX = re.compile(r"^[0-9a-f]{7,40}$")


def same(observed: str, seen: str | None) -> bool:
    """Equal versions; two commit hashes are the same when one is a prefix of the other
    (a short hash written by hand in `version`, the 12 characters kept by the watch)."""
    if not seen:
        return False
    if observed == seen:
        return True
    a, b = observed.lower(), seen.lower()
    return bool(_HEX.match(a) and _HEX.match(b)) and (a.startswith(b) or b.startswith(a))


def mark_seen(state: dict, names: list[str] | None) -> list[str]:
    """`names` None: every item. Returns the names marked."""
    done = []
    for name, entry in state.get("items", {}).items():
        if (names is None or name in names) and "last" in entry:
            last = entry["last"]
            entry["seen"] = (sorted(set(entry.get("seen") or []) | set(last["names"]))
                             if last.get("names") else last["latest"])
            done.append(name)
    return done


def due(data: dict, state: dict, now: float | None = None) -> bool:
    hours = float(data["defaults"].get("interval_hours", 24))
    if not state.get("checked"):
        return True
    last = datetime.fromisoformat(state["checked"]).timestamp()
    return (now or time.time()) - last >= hours * 3600


# ── report ────────────────────────────────────────────────────────────────────────────

def trial_commands(data: dict, item: dict) -> list[str]:
    profile = data["defaults"].get("trial_profile", "smoke")
    return [f'tools/submit.py "./bench.py run --profile {profile} --model {entry}"'
            for entry in item.get("llama_swap", [])]


def report(data: dict, changes: list[Change], errors: dict[str, str], checked: str) -> str:
    lines = ["# " + _("Tool watch, {date}").format(date=checked), ""]
    if not changes:
        lines.append(_("Nothing new since the last changes marked as seen."))
    for c in changes:
        o, item = c.observation, c.item
        lines.append(f"## {c.name} ({item['source']}, {item['status']})")
        lines.append("")
        if c.new_names:
            lines.append(_("New repositories: {names}").format(names=", ".join(c.new_names)))
        else:
            lines.append(_("Seen: {seen} → now: {latest}").format(seen=c.seen, latest=o.latest)
                         + (f" ({o.date})" if o.date else ""))
        if o.url:
            lines.append(_("Link: {url}").format(url=o.url))
        for key, label in (("note", _("Note")), ("reason", _("Set aside because"))):
            if item.get(key):
                lines.append(f"{label}: {item[key]}")
        if item.get("revisit_if"):
            lines.append(_("Worth a new look if: {conditions}").format(
                conditions="; ".join(item["revisit_if"])))
        commands = trial_commands(data, item)
        if commands:
            lines.append(_("Trial, once the change is installed:"))
            lines += [f"    {cmd}" for cmd in commands]
        if o.notes:
            lines += ["", _("Release notes (shortened):"), "", "```", o.notes.strip(), "```"]
        lines.append("")
    if errors:
        lines += ["## " + _("Not checked"), ""]
        lines += [f"- {name}: {msg}" for name, msg in errors.items()]
        lines.append("")
    lines.append(_("Once a change has been looked at: ./bench.py watch seen NAME"))
    return "\n".join(lines) + "\n"


def write_report(text: str, changes: list[Change], errors: dict, checked: str,
                 folder: Path = FOLDER, finds: list | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = re.sub(r"[^0-9]", "", checked)[:14]
    path = folder / f"{stamp}.md"
    path.write_text(text, encoding="utf-8")
    path.with_suffix(".json").write_text(json.dumps({
        "checked": checked,
        "changes": [{"name": c.name, "source": c.item["source"], "status": c.item["status"],
                     "seen": c.seen, "new_names": c.new_names, **c.observation.__dict__}
                    for c in changes],
        "errors": errors,
        "finds": [f.__dict__ for f in finds or []]}, indent=1, ensure_ascii=False),
        encoding="utf-8")
    return path


def pending(data: dict, state: dict) -> list[str]:
    """Items whose last observation has not been marked as seen (no network)."""
    out = []
    for name, item in data["item"].items():
        entry = state.get("items", {}).get(name, {})
        last = entry.get("last")
        if not last:
            continue
        if item["source"] == "hf-author":
            if set(last.get("names", [])) - set(entry.get("seen") or []):
                out.append(name)
        elif last["latest"] and not same(last["latest"], entry.get("seen")):
            out.append(name)
    return out
