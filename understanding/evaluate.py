#!/usr/bin/env python3
"""Understanding test on a legacy project: does the model point at the right files?

Each question of the TOML file is asked with a map of the project (code_map.py), at
several levels of detail. The model ends its answer with a line
"FILES: a.php, b.php", which is compared with the expected files.

    ./evaluate.py --model gpt-oss-20b --project ~/src/myproject --questions questions-myproject.toml
    ./evaluate.py --preview --project ~/src/myproject --questions questions-myproject.toml
    ./evaluate.py --review results/qwen35-9b/20261118-xxxxxx.jsonl [--markdown]

Measures per question: recall (share of the expected files found), precision (share of
the cited files that are expected), wrongly cited files, format respected.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import code_map  # noqa: E402  (same folder)
import project_base  # noqa: E402  (same folder)
from benchlib import client, profiles, record  # noqa: E402
from benchlib.display import duration, count, pct, table  # noqa: E402
from benchlib.console import ProgressReporter  # noqa: E402
from benchlib.i18n import _  # noqa: E402

# Prompts sent to the models (never translated).
SYSTEM = (
    "You are an experienced PHP developer discovering a legacy project (in-house "
    "framework, no Composer, no autoload). You are given a map of the project, then a "
    "question.\n"
    "Map legend: \"## path\" opens a file; \"includes\" lists its require and include "
    "statements; \"functions\" and \"class X\" list what it defines; \"tables\" lists the "
    "SQL tables mentioned in its code; \"inputs\" lists the parameters read from $_GET, "
    "$_POST, $_SESSION, etc.\n"
    "Explain your reasoning briefly, then end with a single line, in this exact format:\n"
    "FILES: path/one.php, path/two.php\n"
    "Copy the paths as they appear in the map, and cite only the files that answer the "
    "question."
)
# At the "whole" level the model gets the code itself instead of a map.
SYSTEM_WHOLE = (
    "You are an experienced PHP developer discovering a legacy project (in-house "
    "framework, no Composer, no autoload). You are given the full source of the project, "
    "then a question.\n"
    "Each file starts with a line \"=== path ===\".\n"
    "Explain your reasoning briefly, then end with a single line, in this exact format:\n"
    "FILES: path/one.php, path/two.php\n"
    "Copy the paths as they appear in the source, and cite only the files that answer the "
    "question."
)
SYSTEM_BASE = (
    "You are an experienced PHP developer discovering a legacy project (in-house "
    "framework, no Composer, no autoload). You are given a knowledge base of the project: "
    "topics written by someone who read all the code, then the role of each file. Then "
    "comes a question.\n"
    "Explain your reasoning briefly, then end with a single line, in this exact format:\n"
    "FILES: path/one.php, path/two.php\n"
    "Copy the paths as they appear in the base, and cite only the files that answer the "
    "question."
)
SYSTEMS = {"whole": SYSTEM_WHOLE, "base": SYSTEM_BASE}
FILES_LINE = re.compile(r"^\W*FILES?\W*:\s*(.*)$", re.IGNORECASE | re.MULTILINE)
READ_LINE = re.compile(r"^\W*READ\W*:\s*(.*)$", re.IGNORECASE | re.MULTILINE)

READING_INSTRUCTION = (
    "Before answering, you may read the code of at most {n} files. Explain briefly which "
    "ones would help you most to answer, then end with a single line, in this exact "
    "format:\nREAD: path/one.php, path/two.php\nDo not give the FILES line yet."
)
READING_FOLLOWUP = (
    "Here is the code of the requested files{cut}.\n\n{contents}\n\n"
    "Now answer the question, ending with the FILES line."
)


def known_files(root: Path) -> list[str]:
    text = code_map.code_map(root, "files")
    return [l[3:].strip() for l in text.splitlines() if l.startswith("## ")]


def extract(text: str, known: list[str]) -> tuple[list[str], bool]:
    """Files cited by the model, and whether the requested format was respected."""
    lines = list(FILES_LINE.finditer(text))
    if lines:
        raw = re.split(r"[,\s]+", lines[-1].group(1))
        cited = [b.strip("`*'\"()[]").removeprefix("./") for b in raw]
        return list(dict.fromkeys(c for c in cited if c)), True
    # Fallback: known paths mentioned anywhere in the answer.
    return [c for c in known if c in text], False


def to_read(text: str, known: list[str], n: int) -> list[str]:
    """Files the model asks to read (known paths only, at most n)."""
    lines = list(READ_LINE.finditer(text))
    if not lines:
        return []
    raw = [b.strip("`*'\"()[]").removeprefix("./") for b in re.split(r"[,\s]+", lines[-1].group(1))]
    return [b for b in dict.fromkeys(raw) if b in known][:n]


def contents(root: Path, files: list[str], limit: int) -> tuple[str, bool]:
    """Code of the files, each truncated to `limit` characters."""
    block_list, cut = [], False
    for f in files:
        code = (root / f).read_text(encoding="utf-8", errors="replace")
        if len(code) > limit:
            code, cut = code[:limit] + "\n[... rest truncated ...]", True
        block_list.append(f"File `{f}`:\n```php\n{code}\n```")
    return "\n\n".join(block_list), cut


def score(expected_values: list[str], cited: list[str], accepted: list[str] = ()) -> dict:
    """Recall on the expected files; an "accepted" file is neither required nor counted as wrong."""
    a, c, ok = set(expected_values), set(cited), set(expected_values) | set(accepted)
    return {
        "recall": len(a & c) / len(a),
        "precision": len(c & ok) / len(c) if c else 0.0,
        "wrong": sorted(c - ok),
        "missed": sorted(a - c),
    }


def load_questions(path: Path, known: list[str], filter_value: str | None) -> list[dict]:
    questions = []
    for q in tomllib.loads(path.read_text())["question"]:
        if filter_value and q["id"] != filter_value:
            continue
        if not q.get("expected"):
            print(_("! {id} ignored: no expected file").format(id=q["id"]), file=sys.stderr)
            continue
        unknown = [f for f in q["expected"] + q.get("accepted", []) if f not in known]
        if unknown:
            print(_("! {id}: expected files missing from the map (typo?): {files}").format(
                id=q["id"], files=", ".join(unknown)), file=sys.stderr)
        questions.append(q)
    return questions


def messages_for(map_text: str, question: str, level: str = "") -> list[dict]:
    return [{"role": "system", "content": SYSTEMS.get(level, SYSTEM)},
            {"role": "user", "content": f"{map_text}\n\nQuestion: {question}"}]


def summary(records: list[dict], markdown: bool = False) -> str:
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in records:
        if r.get("error"):
            continue
        groups.setdefault((r["level"], r["type"]), []).append(r)
        groups.setdefault((r["level"], "ALL"), []).append(r)
    avg = lambda rs, k: sum(r[k] for r in rs) / len(rs)  # noqa: E731
    lines = [[level, genre, str(len(rs)), pct(avg(rs, "recall")), pct(avg(rs, "precision")),
               count(sum(len(r["wrong"]) for r in rs) / len(rs), 1),
               pct(sum(r["format_ok"] for r in rs), len(rs)), duration(avg(rs, "wall_s"))]
              for (level, genre), rs in sorted(groups.items())]
    text = table([_("Map"), _("Type"), _("Questions"), _("Recall"), _("Precision"),
                      _("Wrongly cited"), _("Format OK"), _("Average time")], lines, markdown=markdown)
    errors = sum(1 for r in records if r.get("error"))
    if errors:
        text += "\n\n" + _("{count} question(s) with a server error, left out of the table.").format(
            count=errors)
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", metavar="NAME",
                        help=_("named profile from profiles.toml (tool = \"understanding\"); "
                               "options typed in addition take precedence"))
    parser.add_argument("--profiles", metavar="FILE", help=_("file other than profiles.toml"))
    parser.add_argument("--project", type=Path)
    parser.add_argument("--questions", type=Path)
    parser.add_argument("--review", type=Path, metavar="FILE.jsonl",
                        help=_("show again the table of a recorded result, without a model"))
    parser.add_argument("--markdown", action="store_true",
                        help=_("final table in Markdown rather than in aligned columns"))
    parser.add_argument("--model", help=_("model name on the llama-swap side"))
    parser.add_argument("--base-url", default="http://localhost:8080/v1")
    parser.add_argument("--reading", type=int, default=0, metavar="N",
                        help=_("two-step planner: the model reads N files of its choice "
                               "before answering (0 = map only)"))
    parser.add_argument("--file-size", type=int, default=5000,
                        help=_("characters kept per file read (--reading mode)"))
    parser.add_argument("--maps", default="full,commented",
                        help=_("map levels to compare, among {levels}").format(
                            levels=", ".join(code_map.LEVELS)))
    parser.add_argument("--base", type=Path, metavar="FILE.json",
                        help=_("knowledge base used by --maps base (project_base.py)"))
    parser.add_argument("--question", help=_("ask only this question (id)"))
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--temperature", type=float, default=0.15)
    parser.add_argument("--max-tokens", type=int, default=2048)
    parser.add_argument("--request-timeout", type=int, default=900, metavar="S",
                        help=_("seconds allowed per request (default: 900); reading a whole "
                               "project can take minutes"))
    parser.add_argument("--sampling", choices=sorted(client.PROFILES),
                        help=_("sampling settings sent with every request (benchlib/client.py PROFILES)"))
    parser.add_argument("--resume", metavar="RESULTS",
                        help=_("continue this results file (dashboard pause): questions "
                               "already recorded are skipped"))
    parser.add_argument("--preview", action="store_true",
                        help=_("show the prompt of the first question and its size, without a model"))
    try:
        profile_argv, rest, profile_name = profiles.expand_argv(sys.argv[1:], profiles.UNDERSTANDING)
    except profiles.ProfileError as exc:
        parser.error(str(exc))
    args = parser.parse_args([*profile_argv, *rest])

    if args.review:
        records = [json.loads(l) for l in args.review.read_text().splitlines() if l.strip()]
        print(summary(records, args.markdown))
        return 0
    if not args.project or not args.questions:
        parser.error(_("--project and --questions are required (except with --review)"))
    root = args.project.expanduser().resolve()
    levels = [n.strip() for n in args.maps.split(",")]
    possible = (*code_map.LEVELS, "base")
    if any(n not in possible for n in levels):
        parser.error(_("--maps: possible levels are {levels}").format(levels=", ".join(possible)))
    if "base" in levels and not (args.base and args.base.exists()):
        parser.error(_("--maps base needs --base, an existing knowledge base"))
    known = known_files(root)
    all_files = tomllib.loads(args.questions.read_text()).get("score_all_files", False)
    if all_files:
        known = code_map.names(code_map.whole_files(root), root)
    questions = load_questions(args.questions, known, args.question)
    if not questions:
        print(_("no question to ask"), file=sys.stderr)
        return 1
    code_maps = {n: project_base.render(project_base.load(args.base), root) if n == "base"
                 else code_map.code_map(root, n) for n in levels}
    # Templates, scripts and SQL are only shown at the "whole" and "base" levels. Unless the questions
    # say `score_all_files = true`, citing one is neither right nor wrong.
    not_scored = set() if all_files else set(code_map.names(code_map.whole_files(root), root)) - set(known)

    if args.preview:
        for n in levels:
            msgs = messages_for(code_maps[n], questions[0]["question"], n)
            size = sum(len(m["content"]) for m in msgs)
            print(_("map \"{level}\": prompt of {size} characters ≈ {tokens} tokens").format(
                level=n, size=size, tokens=f"{size / 3.5:.0f}"))
        print("\n" + _("--- full prompt, map \"{level}\" ---").format(level=levels[-1]))
        for m in messages_for(code_maps[levels[-1]], questions[0]["question"], levels[-1]):
            print(f"[{m['role']}]\n{m['content']}\n")
        return 0
    if args.sampling:
        client.PROFILE.update(client.PROFILES[args.sampling])
    if not args.model:
        parser.error(_("--model is required (except with --preview)"))

    suffix = f"+reading{args.reading}" if args.reading else ""
    records, done_items = [], set()
    if args.resume:
        # Resume: same file, questions already recorded are skipped.
        path = Path(args.resume).expanduser()
        if not path.is_absolute():
            path = HERE.parent / path
        try:
            records = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
        except (OSError, json.JSONDecodeError) as exc:
            print(_("cannot resume: {path} ({error})").format(path=path, error=exc),
                  file=sys.stderr)
            return 1
        done_items = {(r["run"], r["level"], r["id"]) for r in records if r.get("model") == args.model}
        print(f"resuming {path}: " + _("{count} question(s) already asked").format(count=len(done_items)))
    else:
        output = HERE / "results" / args.model.replace("/", "_")
        output.mkdir(parents=True, exist_ok=True)
        path = output / f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        print(f"results in {path}")
    paused = False
    todo = [(run, level, q) for run in range(args.runs) for level in levels
               for q in questions if (run, level + suffix, q["id"]) not in done_items]
    with path.open("a" if done_items else "w") as out, \
            ProgressReporter(len(todo), "questions", model=args.model) as prog:
        if not prog.load(args.base_url, args.model):
            out.close()
            if not done_items:
                path.unlink()   # no empty results file
            return 1
        hardware = record.record(args.base_url, args.model)
        if profile_name:
            hardware["profile"] = {"name": profile_name, "options": profile_argv}
        for run, level, q in todo:
            if prog.pause_requested():
                # Pause requested from the dashboard (p key, or submit.py --pause): the
                # previous question is recorded, the rest will resume in this file.
                prog.pause(resume_command(path))
                paused = True
                break
            label = f"[{run + 1}/{args.runs}] {level} {q['id']}"
            prog.step(label)
            def call(msgs, caption, run=run):
                if prog.receiver:
                    prog.receiver("call", caption)
                return client.chat(args.base_url, args.model, msgs,
                                   temperature=args.temperature,
                                   max_tokens=args.max_tokens, seed=args.seed + run,
                                   timeout=args.request_timeout,
                                   received_text=prog.receiver)
            msgs = messages_for(code_maps[level], q["question"], level)
            read, waiting = [], 0.0
            if args.reading:
                msgs[-1]["content"] += "\n\n" + READING_INSTRUCTION.format(n=args.reading)
                prog.label = f"{label} (choosing files)"
                step1 = call(msgs, "choosing files")
                prog.label = f"{label} (answer)"
                waiting = step1.wall_s
                read = to_read(step1.text, known, args.reading)
                code, cut = contents(root, read, args.file_size)
                msgs += [{"role": "assistant", "content": step1.text},
                         {"role": "user", "content": READING_FOLLOWUP.format(
                             contents=code or "(no valid file requested)",
                             cut=" (long files truncated)" if cut else "")}]
            completion = call(msgs, "answer")
            rec = {"model": args.model, "run": run, "sampling": args.sampling,
                   "level": level + (f"+reading{args.reading}" if args.reading else ""),
                   "id": q["id"], "type": q["type"], "wall_s": completion.wall_s + waiting,
                   "prompt_tokens": completion.prompt_tokens,
                   "completion_tokens": completion.completion_tokens, "read": read,
                   "expected_read": sorted(set(read) & set(q["expected"]))}
            truncated = (not completion.error and completion.finish_reason == "length"
                       and not FILES_LINE.search(completion.text))
            if truncated:
                # Failed answer, not a server error: counted as empty.
                rec |= score(q["expected"], []) | {
                    "cited": [], "format_ok": False, "truncated": True,
                    "answer": completion.text, "reasoning": completion.reasoning}
                prog.write(f"[{run + 1}/{args.runs}] {level:9} {q['id']:26} TRUNCATED "
                      + _("(token budget used up)") + f"  {duration(rec['wall_s'])}")
            elif completion.error:
                rec["error"] = completion.error
                prog.write(f"[{run + 1}/{args.runs}] {level:9} {q['id']:26} "
                           + _("ERROR {error}").format(error=completion.error), error=True)
            else:
                cited, format_ok = extract(completion.text, known)
                scored = [c for c in cited if level not in SYSTEMS or c not in not_scored]
                rec |= score(q["expected"], scored, q.get("accepted", [])) | {
                    "cited": cited, "format_ok": format_ok, "answer": completion.text,
                    "reasoning": completion.reasoning}
                prog.write(f"[{run + 1}/{args.runs}] {level:9} {q['id']:26} "
                      + _("recall {recall:>5}  precision {precision:>5}  wrong {wrong}  {time:>9}").format(
                          recall=pct(rec["recall"]), precision=pct(rec["precision"]),
                          wrong=len(rec["wrong"]), time=duration(rec["wall_s"]))
                      + ("" if format_ok else "  " + _("(format not respected)"))
                      + ("  " + _("read: {read}, of which expected {expected}").format(
                          read=len(read), expected=len(rec["expected_read"]))
                         if args.reading else ""))
            records.append(rec)
            rec["record"] = hardware
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            out.flush()
            prog.advance()
    if paused:
        print(f"results (partial): {path}")
        return 0
    print(f"\n{summary(records, args.markdown)}\n\nresults: {path}")
    return 0


def resume_command(path: Path) -> str:
    """The command that was run, without any --resume, plus --resume <file>."""
    argv, skip = [], False
    for a in sys.argv[1:]:
        if skip:
            skip = False
            continue
        if a == "--resume":
            skip = True
            continue
        if not a.startswith("--resume="):
            argv.append(a)
    root = HERE.parent
    target = path.relative_to(root) if path.is_relative_to(root) else path
    return shlex.join(["./understanding/evaluate.py", *argv, "--resume", str(target)])


if __name__ == "__main__":
    sys.exit(main())
