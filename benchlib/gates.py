"""Running the checks (gates) in a task's sandbox."""
from __future__ import annotations

import os
import shlex
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

TAIL = 2500  # characters of output kept for the feedback to the model


@dataclass
class GateResult:
    name: str
    status: str          # pass | fail | skipped
    output: str = ""
    feedback: bool = True  # may the output be sent back to the model?


def run_gate(gate: dict, cwd: Path, subst: dict[str, str], timeout: int = 180) -> GateResult:
    name = gate["name"]
    feedback = gate.get("feedback", True)
    for binary in gate.get("requires", []):
        if shutil.which(binary) is None and not (cwd / binary).exists():
            return GateResult(name, "skipped", f"{binary} not found", feedback)

    cmd = gate["cmd"]
    for key, value in subst.items():
        cmd = cmd.replace("{" + key + "}", shlex.quote(value))
    # Temporary folder of the sandbox (deleted with it). Without it, PHPStan keeps its cache
    # in /tmp/phpstan, shared by the global PHPStan (legacy) and those of the Symfony
    # sandboxes: the cache kept paths to the phar of a deleted sandbox -> "Internal error:
    # ... standard_10.stub is not a file".
    tmpdir = cwd.parent / "tmp"
    tmpdir.mkdir(exist_ok=True)
    try:
        proc = subprocess.run(
            cmd, shell=True, cwd=cwd, capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "NO_COLOR": "1", "APP_ENV": "test", "TMPDIR": str(tmpdir)},
        )
    except subprocess.TimeoutExpired:
        return GateResult(name, "fail", f"timed out ({timeout}s)", feedback)
    output = (proc.stdout + proc.stderr).strip()[-TAIL:]
    return GateResult(name, "pass" if proc.returncode == 0 else "fail", output, feedback)


def run_gates(gates: list[dict], cwd: Path, subst: dict[str, str]) -> list[GateResult]:
    """Run the gates in order and stop at the first failure.

    No point in running PHPStan on a file that does not pass `php -l`.
    """
    results: list[GateResult] = []
    for gate in gates:
        res = run_gate(gate, cwd, subst)
        results.append(res)
        if res.status == "fail":
            break
    return results


def all_pass(results: list[GateResult]) -> bool:
    """True only when every gate ran and passed. A skipped gate (required binary
    missing) or an empty list is NOT a pass: a task must never succeed without its
    checks actually running."""
    return bool(results) and all(r.status == "pass" for r in results)


# PHP error in the output of a hidden check: "PHP Fatal error:  message in path:line" (or
# "on line N"). A path inside the working copy becomes relative; a path outside the copy
# (the check script itself) is removed.
PHP_ERROR = re.compile(r"PHP (Fatal|Parse) error:\s+(.+?)(?:\s+in\s+(\S+?)(?::(\d+)| on line (\d+)))?\s*$",
                        re.MULTILINE)
SANDBOX_COPY = re.compile(r"\S*/\.sandbox/[^/\s]+/work/")
OUTSIDE_COPY = re.compile(r"(?<![\w.])/(?:home|tmp|usr|var)/\S+")


def php_errors(output: str, limit: int = 3) -> list[str]:
    """PHP fatal errors of an output, with nothing of the test: message and location in
    the project's code only."""
    seen: list[str] = []
    for m in PHP_ERROR.finditer(output):
        message = m.group(2).split(" Stack trace:")[0].strip()
        # Paths inside the message ("1 passed in /.../work/index.php on line 12"): relative
        # inside the working copy, masked elsewhere (check script).
        message = OUTSIDE_COPY.sub("(test script)", SANDBOX_COPY.sub("", message))
        place = ""
        if m.group(3):
            path = SANDBOX_COPY.sub("", m.group(3))
            if not path.startswith("/"):
                place = f" in {path} on line {m.group(4) or m.group(5)}"
        text = f"PHP {m.group(1)} error: {message}{place}"
        if text not in seen:
            seen.append(text)
    return seen[:limit]


MAX_SYMPTOMS = 12
MAX_SYMPTOM_CHARS = 300


def symptoms(output: str) -> list[str]:
    """What a hidden check found not to work, in its own words: its "FAIL: ..." lines, which
    say what was expected, without the paths and code of the test. PHP errors are left to
    php_errors."""
    found = [l[5:].strip() for l in output.splitlines() if l.startswith("FAIL:")]
    clean = [OUTSIDE_COPY.sub("(test script)", SANDBOX_COPY.sub("", l))[:MAX_SYMPTOM_CHARS]
             for l in found if l and not PHP_ERROR.search(l)]
    return list(dict.fromkeys(clean))[:MAX_SYMPTOMS]


def feedback_text(results: list[GateResult]) -> str:
    """Error text sent back to the model for the next attempt.

    A hidden check (feedback = false) never shows its code or its raw output: otherwise the
    model learns the test, not the task. It gives what a developer would get in real life:
    what still does not work, as a user would report it, and the PHP errors of the project's
    code, as the logs show them.
    """
    parts = []
    for r in results:
        if r.status != "fail":
            continue
        if r.feedback:
            parts.append(f"[{r.name}]\n{r.output}")
            continue
        text = f"[{r.name}] The expected behaviour is not met."
        if seen := symptoms(r.output):
            text += " These points were expected and do not work:\n" + "\n".join(f"- {s}" for s in seen)
        if errors := php_errors(r.output):
            text += ("\nWhile running your code, PHP stopped with:\n"
                     + "\n".join(f"- {e}" for e in errors))
        parts.append(text if seen or errors else text + " Read the instructions again.")
    return "\n\n".join(parts)
