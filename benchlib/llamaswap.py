"""llama-swap driven by the dashboard: start, stop, log, loaded model.

If it already answers when the dashboard starts (launched in another terminal), it is
"external": it is watched without being touched, and its log stays where it was
launched. As soon as it stops answering, the dashboard starts its own. That one listens
on all interfaces (0.0.0.0) so that the /ui interface is reachable through Tailscale:
the firewall (ufw) only lets port 8080 through on tailscale0. It is stopped when the
dashboard closes, together with its llama-servers.

Ours is launched with --watch-config: a change to llama-swap.yaml is re-read without
stopping anything. If it stops anyway outside the dashboard: stop requested (signal, or
code 0) -> another llama-swap that answers becomes "external", otherwise the dashboard
restarts its own after RESTART_DELAY seconds; error code -> "crashed", F2.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from benchlib.i18n import _

ROOT_DIR = Path(__file__).resolve().parent.parent
PORT = 8080
URL = f"http://127.0.0.1:{PORT}"
COMMAND = ["llama-swap", "--config", str(ROOT_DIR / "llama-swap.yaml"),
            "--listen", f"0.0.0.0:{PORT}", "--watch-config"]

RESTART_DELAY = 5      # seconds left for a llama-swap launched elsewhere to answer

STOPPED, STARTING, READY, EXTERNAL, CRASHED = (_("stopped"), _("starting"), _("ready"),
                                              _("external"), _("crashed"))


def _get(path: str, timeout: float = 2) -> bytes | None:
    try:
        with urllib.request.urlopen(URL + path, timeout=timeout) as r:
            return r.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


class LlamaSwap:
    def __init__(self, command: list[str] = COMMAND, log: Path | None = None):
        self.command = command
        self.log = log
        self.state = STOPPED
        self.code: int | None = None
        self.lines: list[str] = []
        self.models: list[dict] = []      # /running : [{"model": ..., "state": ...}]
        self._proc: subprocess.Popen | None = None
        self._stop = threading.Event()
        self._auto = True                  # restart if the external one disappears
        self._death_seen: float | None = None  # when we saw our own stopped outside the dashboard

    # --- state -----------------------------------------------------------------------
    @property
    def ready(self) -> bool:
        return self.state in (READY, EXTERNAL)

    def loaded_model(self) -> tuple[str, str] | None:
        """(name, state) of the model launched by llama-swap, if there is one."""
        for m in self.models:
            return m.get("model", "?"), m.get("state", "?")
        return None

    def watch(self) -> "LlamaSwap":
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._probe()
            self._stop.wait(1.0)

    def _probe(self) -> None:
        responds = _get("/health") is not None
        ours = self._proc is not None and self._proc.poll() is None
        if responds:
            if not ours and self._proc is not None:
                # Ours was stopped outside the dashboard and another one took the port.
                self._note(_("dashboard's llama-swap stopped (code {code}); another one answers: "
                            "watched as external").format(code=self._proc.returncode))
                self._proc = self._death_seen = None
            self.state = READY if ours else EXTERNAL
            raw = _get("/running")
            try:
                self.models = json.loads(raw).get("running", []) if raw else []
            except (json.JSONDecodeError, AttributeError):
                self.models = []
        else:
            self.models = []
            if ours:
                self.state = STARTING
            elif self._proc is not None:          # ours stopped outside the dashboard
                self.code = self._proc.returncode
                if self.code > 0 or not self._auto:    # real error: no restart loop
                    self.state = CRASHED
                elif self._death_seen is None:            # stop requested (signal, code 0)
                    self._death_seen, self.state = time.monotonic(), STOPPED
                elif time.monotonic() - self._death_seen >= RESTART_DELAY:
                    self._note(_("llama-swap stopped outside the dashboard (code {code}), nothing "
                                "else answers: restarting").format(code=self.code))
                    self._proc = self._death_seen = None
                    self.begin()
            elif self.state == EXTERNAL and self._auto:
                self._note(_("external llama-swap stopped: starting our own"))
                self.begin()
            elif self.state != STARTING:
                self.state = STOPPED

    # --- actions --------------------------------------------------------------------
    def begin(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        if _get("/health") is not None:
            self.state = EXTERNAL
            self._note(_("llama-swap already answers on port {port} (launched elsewhere): "
                        "watched, not driven. Stop it there for the dashboard to take "
                        "over.").format(port=PORT))
            return
        self._note("$ " + " ".join(self.command))
        try:
            self._proc = subprocess.Popen(
                self.command, cwd=ROOT_DIR, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as exc:
            self.state = CRASHED
            self._note(_("cannot launch llama-swap: {error}").format(error=exc))
            return
        self.state, self.code, self._death_seen = STARTING, None, None
        threading.Thread(target=self._read, args=(self._proc,), daemon=True).start()

    def _read(self, proc: subprocess.Popen) -> None:
        for raw in proc.stdout:
            self._note(raw.decode("utf-8", errors="replace").rstrip("\n"))
        code = proc.wait()
        self._note(_("# llama-swap finished (code {code})").format(code=code))

    def _note(self, line: str) -> None:
        self.lines.append(line)
        if len(self.lines) > 5000:
            del self.lines[:1000]
        if self.log is not None:
            try:
                with self.log.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass

    def stop(self, delay: float = 10) -> None:
        """Stops our llama-swap (and its llama-servers). No effect on an external one."""
        proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        self._note(_("stopping llama-swap…"))
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            try:
                proc.wait(timeout=delay)
                break
            except subprocess.TimeoutExpired:
                continue
        self.state = STOPPED

    def restart(self) -> None:
        self.stop()
        time.sleep(0.5)
        self.begin()

    def unload(self) -> bool:
        """Unloads the model (GET /unload): the VRAM is freed, llama-swap stays up."""
        ok = _get("/unload", timeout=30) is not None
        self._note(_("model unloaded") if ok else _("unload failed (/unload)"))
        return ok

    def close(self) -> None:
        self._stop.set()
        self.stop()
