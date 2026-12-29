#!/usr/bin/env python3
"""Benchmark of local language models for web development.

    ./bench.py list                      lists the tasks and whether their terrain is ready
    ./bench.py selftest                  validates the tasks without a model
    ./bench.py run --model NAME          runs the bench on a model
    ./bench.py report                    prints the comparison table
    ./bench.py report --markdown         same, in Markdown (to paste elsewhere)
    ./bench.py handoffs                  re-reads the handoff blocks (runs with --handoff)
    ./bench.py run --profile NAME        runs a named profile (profiles.toml)
    ./bench.py profiles [--show NAME]    lists the profiles and the batches
    ./bench.py batch NAME                queues the steps of a batch in the dashboard
    ./bench.py terrain new NAME --from DIR   private terrain made from one of your projects
    ./bench.py terrain list              lists the private terrains (terrains/)
    ./bench.py notebook                  creates notebook/: state and decisions (private)
    ./bench.py watch [list|seen NAME]    tool watch: what changed in your engines and tools
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from benchlib import client, extensions, handoff, profiles, record, report, runner, watch
from benchlib.display import duration, table
from benchlib.console import ProgressReporter
from benchlib.i18n import _

ROOT = Path(__file__).resolve().parent


def cmd_list(args) -> int:
    lines = [[task.family, task.id, task.mode, task.fixture.name,
              _("ready") if task.fixture.is_ready() else _("terrain to install")]
             for task in runner.load_tasks(args.family)]
    print(table([_("Family"), _("Task"), _("Mode"), _("Terrain"), _("State")], lines))
    return 0


def _ready_tasks(tasks):
    ready, seen = [], set()
    for task in tasks:
        if task.fixture.is_ready():
            ready.append(task)
        elif task.fixture.name not in seen:
            seen.add(task.fixture.name)
            print(_("! terrain \"{name}\" is not installed: {setup}").format(
                name=task.fixture.name, setup=task.fixture.setup), file=sys.stderr)
    return ready


def cmd_selftest(args) -> int:
    failures = 0
    for task in _ready_tasks(runner.load_tasks(args.family, args.task)):
        ok, message = runner.selftest_task(task)
        failures += not ok
        print(f"{'OK    ' if ok else 'FAILED'} {task.id:28} {message}")
    return 1 if failures else 0


def _server_ready(base_url: str) -> bool:
    """True if the model server answers (avoids a results file full of failures)."""
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/models", timeout=5):
            return True
    except (urllib.error.URLError, OSError):
        return False


def cmd_run(args) -> int:
    if args.sampling:
        client.PROFILE.update(client.PROFILES[args.sampling])
    tasks = _ready_tasks(runner.load_tasks(args.family, args.task))
    if not tasks:
        print(_("no task to run"), file=sys.stderr)
        return 1
    if not _server_ready(args.base_url):
        print(_("the model server does not answer on {url}: start llama-swap in a separate "
                "terminal (see the README, \"Model server\")").format(url=args.base_url),
              file=sys.stderr)
        return 1
    base = None
    if args.project_base:
        path = Path(args.project_base).expanduser()
        if args.project_view != "tools" or not path.is_file():
            print(_("--project-base needs --project-view tools and an existing knowledge base"),
                  file=sys.stderr)
            return 1
        base = json.loads(path.read_text())
    done_items: set[tuple[str, int]] = set()
    if args.resume:
        # Resume: same file, tasks already recorded are skipped.
        out_path = Path(args.resume).expanduser()
        if not out_path.is_absolute():
            out_path = ROOT / out_path
        try:
            done_items = {(r["task"], r["run"]) for r in map(json.loads,
                      out_path.read_text().splitlines()) if r.get("model") == args.model}
        except (OSError, json.JSONDecodeError, KeyError) as exc:
            print(_("cannot resume: {path} ({error})").format(path=out_path, error=exc),
                  file=sys.stderr)
            return 1
        print(f"resuming {out_path}: " + _("{n} task(s) already done").format(n=len(done_items)))
    else:
        out_dir = ROOT / "results" / args.model.replace("/", "_")
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        print(f"results in {out_path}")
    todo = [(run, task) for run in range(args.runs) for task in tasks
               if (task.id, run) not in done_items]
    summary: dict[str, list[bool]] = {}
    paused = False
    with out_path.open("a" if done_items else "w") as out, \
            ProgressReporter(len(todo), "tasks", model=args.model) as prog:
        # Loading is outside the measurement: it used to be counted in the run's first task.
        if not prog.load(args.base_url, args.model):
            out.close()
            out_path.unlink()   # no empty results file
            return 1
        hardware = record.record(args.base_url, args.model)
        if args.profile_name:
            # The profile's name and the options it gave, to re-read a result even if
            # profiles.toml has changed since.
            hardware["profile"] = {"name": args.profile_name, "options": args.profile_argv}
        prog.plan_steps([(f"[{run + 1}/{args.runs}] {task.id}", 0)
                             for run, task in todo])
        for run, task in todo:
            if prog.pause_requested():
                # Pause requested from the dashboard (key p): the previous task is
                # recorded, the rest will resume in the same file.
                prog.pause(resume_command(out_path))
                paused = True
                break
            prog.step(f"[{run + 1}/{args.runs}] {task.id}")
            rec = runner.run_task(task, args.model, args.base_url, retries=args.retries,
                                  seed=args.seed + run, temperature=args.temperature,
                                  max_tokens=args.max_tokens, received_text=prog.receiver,
                                  recall=args.recall, with_handoff=args.handoff,
                                  project=args.project_view, timeout=args.request_timeout,
                                  base=base, retry_help=args.retry_help,
                                  retry_facts=args.retry_facts, native_tools=args.native_tools,
                                  analysis=args.analysis, cumulative=args.cumulative)
            rec["run"] = run
            rec["record"] = hardware
            if args.sampling:
                rec["variant"] = rec.get("variant", []) + [f"sampling-{args.sampling}"]
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            out.flush()
            verdict = (_("passed") if rec["passed"]
                       else _("failed ({kind})").format(kind=rec["failure"]))
            if rec.get("handoff"):
                verdict = f"handoff ({rec['handoff']['source']})"
            prog.write(f"[{run + 1}/{args.runs}] {task.id:28} {verdict:22} "
                       + _("{n} attempt(s), {duration}").format(
                           n=rec["attempts"], duration=duration(rec["wall_s"])))
            prog.finish_step(rec["passed"], _("{verdict}, {n} attempt(s)").format(
                verdict=verdict, n=rec["attempts"]))
            if rec["failure"] == "server":
                prog.write(f"  {rec['attempt_log'][-1]['error']}", error=True)
            prog.advance()
            summary.setdefault(task.id, []).append(rec["passed"])
    print(f"results: {out_path}")
    if paused:
        return 0                 # the summary is attached when the resumed run ends
    if done_items:                   # resumed: the summary covers the whole file
        summary = {}
        for r in map(json.loads, out_path.read_text().splitlines()):
            if r.get("model") == args.model:
                summary.setdefault(r["task"], []).append(r["passed"])
    _attach(args, summary, out_path)
    return 0


def resume_command(out_path: Path) -> str:
    """The command that was launched, without any --resume, plus --resume <file>."""
    argv, skip = [], False
    for a in sys.argv[1:]:
        if skip:
            skip = False
            continue
        if a == "--resume":
            skip = True
            continue
        if a.startswith("--resume="):
            continue
        argv.append(a)
    path = out_path.relative_to(ROOT) if out_path.is_relative_to(ROOT) else out_path
    return shlex.join(["./bench.py", *argv, "--resume", str(path)])


def _attach(args, summary: dict[str, list[bool]], out_path: Path) -> None:
    """Hands the run's result to the local extensions (extensions.RUN_DONE): e.g. to
    attach it to the user's own ticket tool. Nothing is done without them."""
    extensions.load()
    for f in extensions.RUN_DONE:
        try:
            f(args, summary, out_path)
        except Exception as e:  # an extension never breaks a run
            print(_("local extension failed: {error}").format(error=e), file=sys.stderr)


def cmd_profiles(args) -> int:
    data = profiles.load(Path(args.profiles) if args.profiles else None)
    if args.show:
        values = profiles.resolve(data, args.show)
        print(profiles.command(data, args.show))
        print("  = " + shlex.join([*profiles.COMMANDS[values["tool"]],
                                   *profiles.to_argv(values)]))
        return 0
    print(_("file: {path}").format(path=data["_path"]) + "\n")
    lines = []
    for name in data.get("profile", {}):
        v = profiles.resolve(data, name)
        lines.append([name, v["tool"], v.get("model", _("(give --model)")),
                       v.get("description", "")])
    print(table([_("Profile"), _("Tool"), _("Model"), _("Description")], lines))
    if data.get("batch"):
        print()
        lines = [[name, len(profiles.batch_steps(data, name)), b.get("description", "")]
                  for name, b in data["batch"].items()]
        print(table([_("Batch"), _("Steps"), _("Description")], lines))
    return 0


def cmd_batch(args) -> int:
    """Submit each step of the batch to the dashboard (tools/submit.py), one command per
    step, independent of each other: a failed run does not cancel the next ones."""
    import subprocess
    data = profiles.load(Path(args.profiles) if args.profiles else None)
    commands = [profiles.command(data, name, overrides, args.profiles)
                 for name, overrides in profiles.batch_steps(data, args.name)]
    if args.dry_run:
        print("\n".join(commands))
        return 0
    argv = [sys.executable, str(ROOT / "tools" / "submit.py"), "--separate", *commands]
    if args.position:
        argv[3:3] = ["--position", str(args.position)]
    return subprocess.call(argv)


def cmd_terrain(args) -> int:
    from benchlib import terrain
    if args.action == "new":
        try:
            dest = terrain.new(args.name, Path(args.source), args.ignore)
        except ValueError as exc:
            print(_("terrain: {error}").format(error=exc), file=sys.stderr)
            return 2
        print(_("terrain created: {path}").format(path=dest.relative_to(ROOT)) + "\n")
        print((dest / "README.md").read_text())
        return 0
    lines = [[name, n, str(d.relative_to(ROOT))] for name, n, d in terrain.terrains()]
    if not lines:
        print(_("no private terrain (./bench.py terrain new NAME --from DIR)"))
        return 0
    print(table([_("Terrain"), _("Tasks"), _("Folder")], lines))
    return 0


NOTEBOOK = ROOT / "notebook"


def cmd_notebook(args) -> int:
    """The notebook (notebook/, ignored by git): created from docs/notebook/, never overwritten."""
    NOTEBOOK.mkdir(exist_ok=True)
    for model in sorted((ROOT / "docs" / "notebook").glob("*.md")):
        if model.name == "README.md":
            continue
        dest = NOTEBOOK / model.name
        if dest.exists():
            print(_("present: {path}").format(path=dest.relative_to(ROOT)))
        else:
            dest.write_text(model.read_text())
            print(_("created: {path}").format(path=dest.relative_to(ROOT)))
    print("\n" + _("Read it at the start of a session, you and your agent (AGENTS.md); "
                 "update it at the end of the session."))
    return 0


def cmd_report(args) -> int:
    records = report.load_records(ROOT / "results")
    if not records:
        print(_("no results"), file=sys.stderr)
        return 1
    Path(args.out).write_text(report.build(records, markdown=True, with_traps=args.with_traps))
    print(report.build(records, markdown=args.markdown, with_traps=args.with_traps), end="")
    print("\n" + _("(Markdown report written to {path})").format(path=args.out),
          file=sys.stderr)
    return 0


def cmd_handoffs(args) -> int:
    records = [r for r in report.load_records(ROOT / "results") if r.get("handoff")
               and (not args.model or r["model"] == args.model)
               and (not args.task or r["task"] == args.task)]
    if not records:
        print(_("no handoff (runs launched with --handoff)"), file=sys.stderr)
        return 1
    for r in records:
        h = r["handoff"]
        print(f"=== {runner.variant(r)} · {r['task']} · pass {r.get('run', 0) + 1} · "
              f"{h['source']}, attempt {h['attempt']}"
              + (f" · {h['trigger']}" if h["trigger"] else ""))
        print("    " + _("path") + ": " + " → ".join(report.walk(r)))
        if h["valid"]:
            for key, _instruction in handoff.FIELDS:
                print(f"{key:>11} : " + (h["fields"].get(key) or _("(empty)")).replace(
                    "\n", "\n" + " " * 14))
        else:
            print("    " + _("(malformed)") + " " + r["attempt_log"][-1]["answer"][-1500:])
        print()
    return 0


def cmd_watch(args) -> int:
    """Tool watch (benchlib/watch.py): checks the items of watch.toml and reports changes."""
    try:
        data = watch.load(Path(args.watch) if args.watch else None)
    except watch.WatchError as exc:
        print(_("watch: {error}").format(error=exc), file=sys.stderr)
        return 2
    if data.get("_missing"):
        print(_("no {path}: copy watch.example.toml to watch.toml and fill it in").format(
            path=data["_path"]), file=sys.stderr)
        return 1
    state = watch.load_state()
    if args.action == "list":
        pending = set(watch.pending(data, state))
        lines = []
        for name, item in data["item"].items():
            entry = state.get("items", {}).get(name, {})
            last = entry.get("last", {})
            seen = entry.get("seen")
            if isinstance(seen, list):
                seen = _("{n} repositories").format(n=len(seen))
            cut = lambda v: v if v is None or len(v) <= 32 else v[:31] + "…"
            lines.append([name, item["source"], item["status"], cut(seen),
                          cut(last.get("latest")), "●" if name in pending else "",
                          entry.get("error", "")[:40] or None])
        print(table([_("Item"), _("Source"), _("Status"), _("Seen"), _("Latest"),
                     _("New"), _("Error")], lines))
        print("\n" + _("last check: {date}").format(date=state.get("checked") or "–"))
        return 0
    if args.action == "seen":
        if not args.names and not args.all:
            print(_("give the names of the items, or --all"), file=sys.stderr)
            return 2
        unknown = [n for n in args.names if n not in data["item"]]
        if unknown:
            print(_("unknown items: {names}").format(names=", ".join(unknown)), file=sys.stderr)
            return 2
        done = watch.mark_seen(state, None if args.all else args.names)
        watch.save_state(state)
        print(_("marked as seen: {names}").format(names=", ".join(done) or "–"))
        return 0
    if args.due and not watch.due(data, state):
        print(_("checked less than {hours} h ago ({date}): nothing to do").format(
            hours=data["defaults"].get("interval_hours", 24), date=state["checked"]))
        return 0
    changes, errors = watch.update(data, state)
    finds, discover_errors = [], {}
    if data.get("discover") and not args.no_discover:
        from benchlib import discover
        known = {i["repo"] for i in data["item"].values() if i["source"] == "hf"}
        finds, discover_errors = discover.run(data, state, watch.http_json,
                                              github_headers=watch._github_headers(),
                                              known_extra=known)
    watch.save_state(state)
    text = watch.report(data, changes, errors, state["checked"])
    if finds or discover_errors:
        from benchlib import discover
        text += "\n" + "\n".join(discover.report_lines(finds, discover_errors))
    path = watch.write_report(text, changes, errors, state["checked"], finds=finds)
    if args.json:
        print(path.with_suffix(".json").read_text())
    else:
        print(text, end="")
        print("\n" + _("(report written to {path})").format(path=path.relative_to(ROOT)),
              file=sys.stderr)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list")
    p.add_argument("--family")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("selftest")
    p.add_argument("--family")
    p.add_argument("--task")
    p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("run")
    p.add_argument("--profile", metavar="NAME",
                   help=_("named profile of profiles.toml; options typed in addition win"))
    p.add_argument("--profiles", metavar="FILE", help=_("a file other than profiles.toml"))
    p.add_argument("--model", required=True, help=_("model name on the llama-swap side"))
    p.add_argument("--base-url", default="http://localhost:8080/v1")
    p.add_argument("--family", help=_("task family(ies), comma-separated"))
    p.add_argument("--task", help=_("task(s), comma-separated"))
    p.add_argument("--runs", type=int, default=1, help=_("repetitions (seed incremented)"))
    p.add_argument("--retries", type=int, default=2, help=_("corrections allowed per task"))
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--temperature", type=float, default=0.15)
    p.add_argument("--max-tokens", type=int, default=4096)
    p.add_argument("--recall", action="store_true",
                   help=_("each retry of a blocks task gives the original file again"))
    p.add_argument("--handoff", action="store_true",
                   help=_("a stuck model writes a handoff (see benchlib/handoff.py)"))
    p.add_argument("--project-view", choices=runner.PROJECT_VIEWS, default="tree",
                   help=_("blind tasks (mode files): tree = the list of the project's files, "
                          "full = every file in full, tools = search tools only"))
    p.add_argument("--project-base", metavar="FILE.json",
                   help=_("with --project-view tools: gives the project's knowledge base too "
                          "(understanding/project_base.py)"))
    p.add_argument("--retry-help", action="store_true",
                   help=_("corrections: tells the model when it repeats an earlier answer, and "
                          "guarantees tool calls to each one (--project-view tools)"))
    p.add_argument("--retry-facts", action="store_true",
                   help=_("corrections: adds what the project says about the failure: code around a "
                          "PHP error, where a missing class is, cards of the files involved"))
    p.add_argument("--native-tools", action="store_true",
                   help=_("with --project-view tools: declares the tools to the server, so that each "
                          "model calls them in its own form"))
    p.add_argument("--analysis", action="store_true",
                   help=_("blind tasks: the model writes a short analysis before its changes"))
    p.add_argument("--cumulative", action="store_true",
                   help=_("blind tasks: each correction starts from the files as the previous attempt "
                          "left them"))
    p.add_argument("--request-timeout", type=int, default=900, metavar="S",
                   help=_("seconds allowed per request to the model"))
    p.add_argument("--resume", metavar="RESULTS",
                   help=_("continue this results file (interrupted or paused run): "
                          "tasks already recorded are skipped"))
    p.add_argument("--ticket", type=int, action="append", default=[],
                   help=_("ticket id, for a local extension that attaches results to your ticket tool"))
    p.add_argument("--sampling", choices=sorted(client.PROFILES),
                   help=_("sampling settings sent with each request (benchlib/client.py "
                          "PROFILES); without this option, the server's own"))
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("handoffs")
    p.add_argument("--model")
    p.add_argument("--task")
    p.set_defaults(func=cmd_handoffs)

    p = sub.add_parser("report")
    p.add_argument("--out", default=str(ROOT / "results" / "report.md"),
                   help=_("Markdown file written at each report"))
    p.add_argument("--markdown", action="store_true",
                   help=_("print Markdown rather than aligned columns"))
    p.add_argument("--with-traps", action="store_true",
                   help=_("also count the trap tasks (key trap of the tasks) in the main score"))
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("profiles")
    p.add_argument("--show", metavar="NAME", help=_("the command this profile gives"))
    p.add_argument("--profiles", metavar="FILE", help=_("a file other than profiles.toml"))
    p.set_defaults(func=cmd_profiles)

    p = sub.add_parser("batch")
    p.add_argument("name")
    p.add_argument("--profiles", metavar="FILE", help=_("a file other than profiles.toml"))
    p.add_argument("--position", type=int, metavar="N",
                   help=_("position in the dashboard queue (1 = the next to start)"))
    p.add_argument("--dry-run", action="store_true", help=_("print the commands without submitting"))
    p.set_defaults(func=cmd_batch)

    p = sub.add_parser("terrain")
    tsub = p.add_subparsers(dest="action", required=True)
    t = tsub.add_parser("new", help=_("frozen copy of one of your projects in terrains/NAME"))
    t.add_argument("name")
    t.add_argument("--from", dest="source", required=True, metavar="DIR")
    t.add_argument("--ignore", action="append", default=[], metavar="PATTERN",
                   help=_("files or folders not to copy (e.g. node_modules), repeatable"))
    tsub.add_parser("list")
    p.set_defaults(func=cmd_terrain)

    p = sub.add_parser("notebook", help=_("create notebook/ (state and decisions, private)"))
    p.set_defaults(func=cmd_notebook)

    p = sub.add_parser("watch", help=_("tool watch: what changed in your engines, models and tools"))
    p.add_argument("action", nargs="?", choices=["check", "list", "seen"], default="check")
    p.add_argument("names", nargs="*", metavar="NAME")
    p.add_argument("--all", action="store_true", help=_("seen: every item"))
    p.add_argument("--due", action="store_true",
                   help=_("check only if the last check is older than interval_hours"))
    p.add_argument("--json", action="store_true", help=_("print the JSON report"))
    p.add_argument("--no-discover", action="store_true",
                   help=_("only the items followed, not the discovery sections"))
    p.add_argument("--watch", metavar="FILE", help=_("a file other than watch.toml"))
    p.set_defaults(func=cmd_watch)

    argv = sys.argv[1:]
    profile_name, profile_argv = None, []
    if argv[:1] == ["run"]:
        try:
            profile_argv, rest, profile_name = profiles.expand_argv(argv[1:], profiles.BENCH)
        except profiles.ProfileError as exc:
            parser.error(str(exc))
        argv = ["run", *profile_argv, *rest]
    args = parser.parse_args(argv)
    args.profile_name, args.profile_argv = profile_name, profile_argv
    try:
        return args.func(args)
    except profiles.ProfileError as exc:
        print(_("profile: {error}").format(error=exc), file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
