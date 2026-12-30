#!/usr/bin/env python3
"""Knowledge base of a project: cards written once by a model, kept up to date with the code.

Two kinds of cards, in one JSON file:
  files    one card per file (role, what it does), written from the file alone
  topics   cross-cutting cards (architecture, data, back end, front end, journeys),
           written from the whole project: needs a model with a very long context

What the code says for certain (functions, tables, links between files) is extracted at
each use, never asked of the model. Each card keeps the fingerprints of the files it comes
from: `build` rewrites only the cards whose sources changed, `status` lists them.
`update` brings everything up to date after a change without reading the project again: the
cards of the changed files, then the lines of the topics that the change makes false (see
base_update.py). It needs no long context.

    ./project_base.py build files  --project DIR --base FILE.json --model NAME
    ./project_base.py build topics --project DIR --base FILE.json --model LONG-CONTEXT-NAME
    ./project_base.py update       --project DIR --base FILE.json --model NAME
    ./project_base.py undo         --project DIR --base FILE.json     # the last update of the topics
    ./project_base.py status       --project DIR --base FILE.json
    ./project_base.py show         --project DIR --base FILE.json     # what a model receives

A model then uses it through `evaluate.py --maps base --base FILE.json`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import base_update  # noqa: E402  (same folder)
import code_map  # noqa: E402
from benchlib import client  # noqa: E402
from benchlib.console import ProgressReporter  # noqa: E402
from benchlib.display import duration  # noqa: E402
from benchlib.i18n import _  # noqa: E402

HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
FILE_NAME = re.compile(r"[\w./-]+\.(?:php|inc|phtml|html|js|css|sql)\b")
# new X, X::, extends X, instanceof X, catch (X
CLASS_USE = re.compile(r"\bnew\s+\\?(\w+)|\b(\w+)\s*::|\b(?:extends|instanceof)\s+\\?(\w+)|"
                       r"\bcatch\s*\(\s*\\?(\w+)", re.IGNORECASE)
MAX_FILE = 70000             # characters of a file given to the model: about 20k tokens

# Prompts sent to the models (never translated).
SYSTEM_FILE = (
    "You document a legacy project for developers who will not read this file. You are given "
    "facts extracted from the code, then the code. Commented-out code does not count.\n"
    "Answer in this exact format, nothing else:\n"
    "SUMMARY: one sentence, 30 words at most: what the file is for.\n"
    "- up to 8 short points: what it does, for whom (which user roles), which request "
    "parameters or events trigger it, what it reads or writes, traps for a developer.\n"
    "State only what the code shows. Use the exact names of functions, tables and files."
)
SYSTEM_TOPIC = (
    "You document a legacy project for developers who will not read the code. You are given "
    "the full source of the project; each file starts with a line \"=== path ===\". "
    "Commented-out code does not count. State only what the code shows, use the exact names "
    "of functions and tables, and always give the full path of the files you mention, as "
    "written in the source. Be dense: 900 words at most, short points, no introduction."
)
TOPICS = {
    "architecture": "Describe the architecture: entry points, how a request is routed and which "
                    "files handle which action, how a page is produced, configuration, shared "
                    "libraries, scheduled jobs, and the vocabulary (names used in the code against "
                    "names shown to users).",
    "data": "Describe the data: each table, what it stores, which files read it and which files "
            "write it, links between tables, files stored on disk, and what is deleted or expires.",
    "back": "Describe the server side: main classes and their responsibilities, user roles, where "
            "each access right is computed and checked (and where a check is missing), business "
            "rules, e-mails sent.",
    "front": "Describe the browser side: which template is displayed for which page and role, which "
             "scripts each one loads, what each script does, checks made in the browser, and "
             "requests sent to the server in the background.",
    "journeys": "Describe the main user journeys that cross the whole project. For each one, give "
                "in order the files involved, from the template or script to the server code and "
                "the tables.",
}


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def sources(root: Path) -> dict[str, str]:
    return {str(f.relative_to(root)): f.read_text(encoding="utf-8", errors="replace")
            for f in code_map.whole_files(root)}


def named_files(code: dict[str, str], text: str, folder: str = "") -> tuple[list[str], list[str]]:
    """The files of the project a text names, by path, by path relative to a folder, or by
    a file name that only one file has; then the names that match none."""
    by_name: dict[str, list[str]] = {}
    for path in code:
        by_name.setdefault(path.rsplit("/", 1)[-1], []).append(path)
    found, unknown = [], []
    for written in FILE_NAME.findall(text):
        name = re.sub(r"^(?:\.{0,2}/)+", "", written)
        near = os.path.normpath(os.path.join(folder, name))
        same = by_name.get(name.rsplit("/", 1)[-1], [])
        target = name if name in code else near if near in code else \
            same[0] if len(same) == 1 else None
        if target:
            found.append(target)
        else:
            unknown.append(written)
    return code_map.unique(found), code_map.unique(unknown)


def links(code: dict[str, str]) -> dict[str, list[str]]:
    """For each file, the other files of the project its code names (comments left out)."""
    out = {}
    for path, text in code.items():
        text = HTML_COMMENT.sub("", code_map.BLOCK_COMMENT.sub("", text))
        text = code_map.COMMENT_LINE.sub("", text)
        out[path] = [p for p in named_files(code, text, os.path.dirname(path))[0] if p != path]
    return out


def classes_to_load(code: dict[str, str]) -> dict[str, list[str]]:
    """For each PHP file, the project's classes that it, or a file it includes, uses and that none
    of them loads: whoever includes the file must load them. Approximate, like code_map:
    an include counts wherever it is written, even in a branch."""
    source, defined = {}, {}
    for path, text in code.items():
        if Path(path).suffix.lower() in code_map.EXTENSIONS:
            text = code_map.COMMENT_LINE.sub("", code_map.BLOCK_COMMENT.sub("", text))
            source[path] = text
            for m in code_map.CLASS.finditer(text):
                defined.setdefault(m.group(2).lower(), (m.group(2), path))
    includes, uses = {}, {}
    for path, text in source.items():
        uses[path] = [defined[n] for groups in CLASS_USE.findall(code_map.INCLUSION.sub("", text))
                      for n in [next(g for g in groups if g).lower()] if n in defined]
        includes[path] = [p for m in code_map.INCLUSION.finditer(text)
                          for p in named_files(code, m.group(1), os.path.dirname(path))[0]]
    out = {}
    for path in source:
        loaded, todo = [path], [path]
        while todo:
            new = [p for p in includes.get(todo.pop(), []) if p not in loaded]
            loaded += new
            todo += new
        out[path] = code_map.unique(name for p in loaded for name, file in uses.get(p, [])
                                    if file not in loaded)
    return out


def load(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    return {"files": {}, "topics": {}}


def save(path: Path, base: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(base, ensure_ascii=False, indent=1) + "\n")
    tmp.replace(path)


def stale_files(base: dict, code: dict[str, str]) -> list[str]:
    return [p for p, text in code.items() if base["files"].get(p, {}).get("sha") != digest(text)]


def stale_topics(base: dict, code: dict[str, str]) -> list[str]:
    """A topic is stale when a file it cites changed, or when files were added or removed."""
    out = []
    for name in TOPICS:
        card = base["topics"].get(name)
        if not card or card["list"] != digest("\n".join(code)) or \
                any(p not in code or digest(code[p]) != sha for p, sha in card["sources"].items()):
            out.append(name)
    return out


def topics_to_update(base: dict, code: dict[str, str], store: base_update.Store) -> list[str]:
    """Topics written before the last change of the code, cited files or not."""
    out = []
    for name, card in base["topics"].items():
        old = store.code(card["state"]) if "state" in card else None
        if name in TOPICS and old is not None and base_update.changed(old, code):
            out.append(name)
    return out


def file_card(name: str, card: dict) -> str:
    return "\n".join([f"## {name}", card["summary"], *card["points"]])


def update_topics(args, base: dict, code: dict[str, str]) -> int:
    """Corrects, in each topic, the lines that the change of the code makes false."""
    store = base_update.Store(args.base)
    outdated = stale_topics(base, code)
    unknown = [n for n in TOPICS if n not in base["topics"] or
               "state" not in base["topics"][n] and n in outdated]
    for name in unknown:
        print(_("{name}: the code it describes was not kept; run build topics").format(name=name))
    for name, card in base["topics"].items():
        if "state" not in card and name not in unknown:     # written before `update` existed
            card["state"] = store.add(code, digest)
    failed, todo = len(unknown), []
    new_state = store.add(code, digest)
    for name in [n for n in TOPICS if n in base["topics"] and n not in unknown]:
        card = base["topics"][name]
        old = store.code(card["state"])
        if old is None:
            failed += 1
            print(_("{name}: the code it describes was not kept; run build topics").format(name=name))
            continue
        paths = base_update.changed(old, code)
        diff = base_update.difference(old, code, paths)
        if not paths:
            follow(card, code, new_state)
        elif len(diff) > base_update.MAX_DIFF:
            failed += 1
            print(_("{name}: the change is too big ({size} characters); run build topics").format(
                name=name, size=len(diff)))
        else:
            todo.append((name, old, paths, diff))
    save(args.base, base)
    if not todo:
        return 1 if failed else 0
    new_words = base_update.words(code)
    with ProgressReporter(len(todo), "cards", model=args.model) as prog:
        if not prog.load(args.base_url, args.model):
            return 1
        for name, old, paths, diff in todo:
            prog.step(name)
            card, old_words = base["topics"][name], base_update.words(old)
            lines, shown = base_update.numbered(card["text"])
            cards = "\n\n".join(file_card(p, base["files"][p]) for p in paths
                                if p in code and base["files"].get(p, {}).get("sha") == digest(code[p]))
            messages = [{"role": "system", "content": base_update.SYSTEM_UPDATE},
                        {"role": "user", "content": base_update.prompt(
                            name, TOPICS[name], shown, lines, diff, cards, old_words - new_words)}]
            text, ops, problems, tokens, wall, answers = None, [], [], 0, 0.0, []
            removed = base_update.removed_words(diff)
            for attempt in range(2):
                done = client.chat(args.base_url, args.model, messages, max_tokens=args.max_tokens,
                                   timeout=args.request_timeout, received_text=prog.receiver)
                tokens, wall = tokens + (done.completion_tokens or 0), wall + done.wall_s
                answers.append(done.text)
                if done.error:
                    problems = [done.error]
                    break
                asked = base_update.parse(done.text)
                if done.finish_reason == "length" or asked is None:
                    problems = ["the answer has neither NO CHANGE nor a readable operation"]
                else:
                    if attempt:             # asked twice: keeps the rest of the answer
                        asked = base_update.without_losses(lines, asked, new_words, removed)
                    text, ops, problems = base_update.apply(lines, asked)
                    problems += base_update.check(ops, text, old_words, new_words,
                                                  lambda line: named_files(code, line)[1])
                    problems += base_update.losses(lines, ops, new_words, removed).values()
                if not problems:
                    break
                messages += [{"role": "assistant", "content": done.text},
                             {"role": "user", "content": "Your answer was not applied:\n- " +
                              "\n- ".join(problems) + "\nAnswer again, whole, in the same format. The "
                              "line numbers are those of the card as given."}]
            stamp = {"model": args.model, "date": time.strftime("%Y-%m-%d %H:%M")}
            remember(args.base, {"topic": name, "files": paths, **stamp, "operations": ops,
                                 "applied": not problems, "problems": problems, "answers": answers,
                                 **({} if problems else {"before": dict(card)})})
            if problems:
                failed += 1
                prog.write(f"{name:15} FAILED {'; '.join(problems)}", error=True)
            else:
                follow(card, code, new_state)
                if ops:
                    cited, unknown_names = named_files(code, text)
                    card.update(text=text, unknown=unknown_names, updated=stamp,
                                sources={p: digest(code[p]) for p in cited},
                                updates=card.get("updates", 0) + 1)
                save(args.base, base)
                prog.write(f"{name:15} {len(ops)} line(s) changed  {tokens} tokens  {duration(wall)}")
                if card.get("updates", 0) >= base_update.MANY_UPDATES:
                    prog.write(_("{name}: {count} updates since it was written; build topics would "
                                 "start afresh").format(name=name, count=card["updates"]))
            prog.advance()
    print(_("{count} card(s) not written").format(count=failed) if failed else _("base up to date"))
    return 1 if failed else 0


def follow(card: dict, code: dict[str, str], state: dict[str, str]) -> None:
    """The card is true of this code: its fingerprints move on, its text does not."""
    card["state"], card["list"] = dict(state), digest("\n".join(code))
    card["sources"] = {p: digest(code[p]) for p in card["sources"] if p in code}


def history(base_path: Path) -> Path:
    return base_path.with_suffix(".history.jsonl")


def remember(base_path: Path, entry: dict) -> None:
    with history(base_path).open("a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def undo(args, base: dict) -> int:
    """Puts back the topics as they were before the last update that changed or followed them."""
    path = history(args.base)
    entries = [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []
    applied = [e for e in entries if e["applied"]]
    if not applied:
        print(_("no update to undo"))
        return 1
    last, seen = [], set()
    for e in reversed(applied):              # one update writes each topic once
        if e["topic"] in seen or e["files"] != applied[-1]["files"]:
            break
        seen.add(e["topic"])
        last.append(e)
    for e in last:
        base["topics"][e["topic"]] = e["before"]
        entries.remove(e)
    save(args.base, base)
    path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))
    print(_("put back: {names}").format(names=", ".join(sorted(seen))))
    return 0


def render(base: dict, root: Path, topics: tuple[str, ...] = tuple(TOPICS)) -> str:
    """The base as a model receives it: the topics asked for, then one entry per file."""
    code = sources(root)
    out_links = links(code)
    used_by: dict[str, list[str]] = {p: [] for p in code}
    for path, targets in out_links.items():
        for t in targets:
            used_by[t].append(path)
    to_load = classes_to_load(code)
    old_files, old_topics = set(stale_files(base, code)), set(stale_topics(base, code))
    out = ["# Project knowledge base"]
    for name in topics:
        if name in base["topics"]:
            old = " (OUT OF DATE: the code changed since)" if name in old_topics else ""
            out.append(f"# Topic: {name}{old}\n{base['topics'][name]['text']}")
    out.append("# Files\nExtracted from the code:\n- used by: the files whose code names this one\n"
               "- needs loaded: classes that this file, or a file it includes, uses and that none of "
               "them loads; to include it from a new place, load them too")
    for path in code:
        card = base["files"].get(path)
        summary = card["summary"] if card else "(no card)"
        old = " (OUT OF DATE)" if card and path in old_files else ""
        users = ", ".join(used_by[path]) or "no other file"
        needs = f"\nneeds loaded: {', '.join(to_load[path])}" if to_load.get(path) else ""
        out.append(f"## {path}{old}\n{summary}\nused by: {users}{needs}")
    return "\n\n".join(out) + "\n"


def read_card(base: dict, root: Path, name: str) -> str:
    """One whole card, for a model that asks for it: a topic, or the path of a file."""
    code = sources(root)
    name = name.strip().removeprefix("./")
    if name in base["topics"]:
        old = " (OUT OF DATE: the code changed since)" if name in stale_topics(base, code) else ""
        return f"# Topic: {name}{old}\n{base['topics'][name]['text']}"
    if name in base["files"]:
        card = base["files"][name]
        old = " (OUT OF DATE: the code changed since)" if name in stale_files(base, code) else ""
        needs = classes_to_load(code).get(name)
        return "\n".join([f"## {name}{old}", card["summary"], *card["points"],
                          *([f"- needs loaded: {', '.join(needs)}"] if needs else [])])
    return f"no such card: {name}. Topics: {', '.join(base['topics'])}; or the path of a file."


def file_prompt(root: Path, path: str, text: str, out_links: dict[str, list[str]]) -> str:
    facts = []
    if Path(path).suffix.lower() in code_map.EXTENSIONS:
        facts += code_map.write(code_map.parse(root, root / path), "full").splitlines()[1:]
    if out_links[path]:
        facts.append("names these files: " + ", ".join(out_links[path]))
    users = [p for p, targets in out_links.items() if path in targets]
    facts.append("named by: " + (", ".join(users) or "no other file"))
    if len(text) > MAX_FILE:
        text = text[:MAX_FILE] + "\n[... rest truncated ...]"
    return f"File: {path}\n\nFacts:\n" + "\n".join(facts) + f"\n\nCode:\n```\n{text}\n```"


def read_file_card(answer: str) -> dict | None:
    m = re.search(r"SUMMARY\W*:\W*(.+)", answer)
    if not m:
        return None
    points = [l.strip() for l in answer[m.end():].splitlines() if l.strip().startswith(("-", "*"))]
    return {"summary": m.group(1).strip().strip("*").strip(), "points": points}


def build(args, base: dict, root: Path, code: dict[str, str]) -> int:
    todo = stale_files(base, code) if args.kind == "files" else stale_topics(base, code)
    if args.kind == "files":
        for gone in [p for p in base["files"] if p not in code]:
            del base["files"][gone]
        save(args.base, base)
    if not todo:
        print(_("nothing to update"))
        return 0
    out_links, failed = links(code), 0
    store = base_update.Store(args.base)
    whole = code_map.code_map(root, "whole") if args.kind == "topics" else ""
    with ProgressReporter(len(todo), "cards", model=args.model) as prog:
        if not prog.load(args.base_url, args.model):
            return 1
        for name in todo:
            prog.step(name)
            if args.kind == "files":
                messages = [{"role": "system", "content": SYSTEM_FILE},
                            {"role": "user", "content": file_prompt(root, name, code[name], out_links)}]
            else:
                # The project comes first: the server reads it once for all the topics.
                messages = [{"role": "system", "content": SYSTEM_TOPIC},
                            {"role": "user", "content": f"{whole}\n\n{TOPICS[name]}"}]
            done = client.chat(args.base_url, args.model, messages, max_tokens=args.max_tokens,
                               timeout=args.request_timeout, received_text=prog.receiver)
            stamp = {"model": args.model, "date": time.strftime("%Y-%m-%d %H:%M")}
            card, problem = None, done.error or \
                ("truncated" if done.finish_reason == "length" else None)
            if not problem and args.kind == "files":
                card = read_file_card(done.text)
                if card:
                    base["files"][name] = {"sha": digest(code[name]), **card, **stamp}
            elif not problem and done.text.strip():
                cited, unknown = named_files(code, done.text)
                card = {"list": digest("\n".join(code)),
                        "sources": {p: digest(code[p]) for p in cited},
                        "unknown": unknown, "state": store.add(code, digest),
                        "text": done.text.strip(), **stamp}
                base["topics"][name] = card
            if card:
                save(args.base, base)
                note = f"  unknown paths: {', '.join(card['unknown'])}" if card.get("unknown") else ""
                prog.write(f"{name:45} {done.completion_tokens} tokens  {duration(done.wall_s)}{note}")
            else:
                failed += 1
                prog.write(f"{name:45} FAILED {problem or 'unreadable answer'}", error=True)
            prog.advance()
    print(_("{count} card(s) not written").format(count=failed) if failed else _("base up to date"))
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("build", "update", "undo", "status", "show"))
    parser.add_argument("kind", choices=("files", "topics"), nargs="?", default="files")
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--model", help=_("model name on the llama-swap side"))
    parser.add_argument("--base-url", default="http://localhost:8080/v1")
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--request-timeout", type=int, default=3600, metavar="S")
    args = parser.parse_args()
    root = args.project.expanduser().resolve()
    base, code = load(args.base), sources(root)
    if args.action == "show":
        print(render(base, root))
        return 0
    if args.action == "status":
        for p in stale_files(base, code):
            print(f"file   {p}")
        waiting = topics_to_update(base, code, base_update.Store(args.base))
        for t in [n for n in TOPICS if n in waiting or n in stale_topics(base, code)]:
            print(f"topic  {t}")
        return 0
    if args.action == "undo":
        return undo(args, base)
    if not args.model:
        parser.error(_("--model is required"))
    client.PROFILE.update(client.PROFILES["neutral"])
    if args.action == "build":
        return build(args, base, root, code)
    store = base_update.Store(args.base)
    for path in stale_files(base, code):     # only comments or spaces changed: same card
        card = base["files"].get(path)
        before = store.texts.get(card["sha"]) if card else None
        if before is not None and not base_update.changed({path: before}, {path: code[path]}):
            card["sha"] = digest(code[path])
    save(args.base, base)
    args.kind = "files"
    failed = build(args, base, root, code)
    return update_topics(args, base, code) or failed


if __name__ == "__main__":
    sys.exit(main())
