"""Named profiles: the frame of a test written once in a file, then launched by name.

    ./bench.py run --profile quick --model qwen4-direct
    ./understanding/evaluate.py --profile understanding --model qwen4-direct
    ./bench.py profiles                      lists profiles and batches
    ./bench.py profiles --show quick         the command a profile expands to
    ./bench.py batch evening                 queues every step of a batch in the dashboard

The file (profiles.toml at the root, or --profiles FILE) is TOML:

    [defaults]                  # every profile starts from these values
    max_tokens = 8192

    [profile.quick]
    description = "Smoke test"
    tasks = ["sf-service", "front-js-format"]
    runs = 1

    [profile.qwen4-full]
    extends = "full"            # inherits another profile, then overrides
    model = "qwen4-direct"

    [batch.evening]
    steps = ["qwen4-full", { profile = "full", model = "qwen36-direct" }]

A profile expands to command-line options placed before the ones typed by hand, so an
option given on the command line always wins over the profile.
"""
from __future__ import annotations

import shlex
import tomllib
from pathlib import Path

from .i18n import _

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILE = ROOT / "profiles.toml"
EXAMPLE_FILE = ROOT / "profiles.example.toml"

BENCH, UNDERSTANDING = "bench", "understanding"
COMMANDS = {BENCH: ["./bench.py", "run"], UNDERSTANDING: ["./understanding/evaluate.py"]}

# Profile key -> (command-line option, kind). Kinds: value, list (joined with commas),
# flag (option present when true).
_COMMON = {
    "model": ("--model", "value"),
    "base_url": ("--base-url", "value"),
    "runs": ("--runs", "value"),
    "seed": ("--seed", "value"),
    "temperature": ("--temperature", "value"),
    "max_tokens": ("--max-tokens", "value"),
    "sampling": ("--sampling", "value"),
}
OPTIONS = {
    BENCH: {**_COMMON,
            "families": ("--family", "list"),
            "tasks": ("--task", "list"),
            "retries": ("--retries", "value"),
            "recall": ("--recall", "flag"),
            "handoff": ("--handoff", "flag"),
            "project_view": ("--project-view", "value"),
            "project_base": ("--project-base", "value"),
            "retry_help": ("--retry-help", "flag"),
            "retry_facts": ("--retry-facts", "flag"),
            "native_tools": ("--native-tools", "flag"),
            "analysis": ("--analysis", "flag"),
            "cumulative": ("--cumulative", "flag"),
            "request_timeout": ("--request-timeout", "value")},
    UNDERSTANDING: {**_COMMON,
                    "project": ("--project", "value"),
                    "questions": ("--questions", "value"),
                    "maps": ("--maps", "list"),
                    "reading": ("--reading", "value"),
                    "file_chars": ("--file-size", "value"),
                    "question": ("--question", "value"),
                    "request_timeout": ("--request-timeout", "value")},
}
META = {"description", "extends", "tool"}


class ProfileError(ValueError):
    pass


def load(path: Path | None = None) -> dict:
    """The profiles file, parsed. Without a path: profiles.toml, else the shipped example."""
    if path is None:
        path = DEFAULT_FILE if DEFAULT_FILE.exists() else EXAMPLE_FILE
    try:
        data = tomllib.loads(Path(path).expanduser().read_text())
    except FileNotFoundError:
        raise ProfileError(_("profiles file not found: {path}").format(path=path)) from None
    except tomllib.TOMLDecodeError as exc:
        raise ProfileError(f"{path}: {exc}") from None
    data["_path"] = str(path)
    for name in data.get("profile", {}):
        resolve(data, name)          # reports every mistake at load time, not mid-batch
    for name in data.get("batch", {}):
        batch_steps(data, name)
    return data


def resolve(data: dict, name: str, _chain: tuple[str, ...] = ()) -> dict:
    """The profile's values: defaults, then the profiles it extends, then its own."""
    profiles = data.get("profile", {})
    if name not in profiles:
        known = ", ".join(sorted(profiles)) or _("none")
        raise ProfileError(_("unknown profile {name!r} (known: {known})").format(
            name=name, known=known))
    if name in _chain:
        raise ProfileError(_("profiles extend each other in a loop: {chain}").format(
            chain=" -> ".join(_chain + (name,))))
    own = profiles[name]
    base = (resolve(data, own["extends"], _chain + (name,)) if "extends" in own
            else dict(data.get("defaults", {})))
    values = {**base, **{k: v for k, v in own.items() if k != "extends"}}
    tool = values.get("tool", BENCH)
    if tool not in OPTIONS:
        raise ProfileError(_("profile {name!r}: tool must be one of {tools}").format(
            name=name, tools=", ".join(OPTIONS)))
    unknown = set(values) - set(OPTIONS[tool]) - META
    if unknown:
        raise ProfileError(_("profile {name!r}: unknown key(s) for tool {tool!r}: {keys}").format(
            name=name, tool=tool, keys=", ".join(sorted(unknown))))
    values["tool"] = tool
    return values


def to_argv(values: dict) -> list[str]:
    """Command-line options for resolved profile values (meta keys left out)."""
    argv = []
    for key, (option, kind) in OPTIONS[values["tool"]].items():
        if key not in values:
            continue
        v = values[key]
        if kind == "flag":
            if v:
                argv.append(option)
        elif kind == "list":
            argv += [option, ",".join(map(str, v)) if isinstance(v, list) else str(v)]
        else:
            argv += [option, str(v)]
    return argv


def expand_argv(argv: list[str], tool: str) -> tuple[list[str], list[str], str | None]:
    """Takes --profile NAME (and --profiles FILE) out of argv. Returns (the profile's
    options, the remaining argv, the profile name); the caller puts the profile's options
    first, so that options typed by hand win."""
    name = file = None
    rest, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a in ("--profile", "--profiles") and i + 1 < len(argv):
            if a == "--profile":
                name = argv[i + 1]
            else:
                file = argv[i + 1]
            i += 2
            continue
        if a.startswith("--profile="):
            name = a.split("=", 1)[1]
        elif a.startswith("--profiles="):
            file = a.split("=", 1)[1]
        else:
            rest.append(a)
        i += 1
    if name is None:
        return [], rest, None
    values = resolve(load(Path(file) if file else None), name)
    if values["tool"] != tool:
        raise ProfileError(_("profile {name!r} is for {actual!r}, not {tool!r}: "
                            "launch it with {command}").format(
            name=name, actual=values["tool"], tool=tool,
            command=" ".join(COMMANDS[values["tool"]])))
    return to_argv(values), rest, name


def batch_steps(data: dict, name: str) -> list[tuple[str, dict]]:
    """The steps of a batch, as (profile name, overrides) pairs."""
    batches = data.get("batch", {})
    if name not in batches:
        known = ", ".join(sorted(batches)) or _("none")
        raise ProfileError(_("unknown batch {name!r} (known: {known})").format(
            name=name, known=known))
    steps = []
    for step in batches[name].get("steps", []):
        if isinstance(step, str):
            step = {"profile": step}
        if not isinstance(step, dict) or "profile" not in step:
            raise ProfileError(_("batch {name!r}: each step is a profile name or "
                                "{{ profile = ..., <overrides> }}").format(name=name))
        overrides = {k: v for k, v in step.items() if k != "profile"}
        values = {**resolve(data, step["profile"]), **overrides}
        unknown = set(overrides) - set(OPTIONS[values["tool"]])
        if unknown:
            raise ProfileError(_("batch {name!r}, step {step!r}: unknown key(s) {keys}").format(
                name=name, step=step["profile"], keys=", ".join(sorted(unknown))))
        steps.append((step["profile"], overrides))
    if not steps:
        raise ProfileError(_("batch {name!r} has no steps").format(name=name))
    return steps


def command(data: dict, name: str, overrides: dict | None = None,
            profiles_file: str | None = None) -> str:
    """The shell command that launches a profile (with overrides), for the dashboard queue."""
    values = {**resolve(data, name), **(overrides or {})}
    argv = [*COMMANDS[values["tool"]], "--profile", name]
    if profiles_file:
        argv += ["--profiles", profiles_file]
    argv += to_argv({"tool": values["tool"], **(overrides or {})})
    return shlex.join(argv)
