"""Terminal session that outlives the dashboard.

A daemon keeps a shell on a pseudo-terminal and exposes it on a Unix socket
(.dashboard/terminal.sock); the dashboard connects to it to display and type. Closing the
dashboard closes neither the shell nor what runs in it (a Claude Code session): when it
reopens, the dashboard reconnects, receives the end of the output (to rebuild the screen)
and resizes the terminal, which makes the running program redraw.

Protocol, client -> daemon: messages "type (1 byte), length (4 bytes, big-endian),
content": b"i" typed bytes, b"r" size "lines columns". Daemon -> client: the raw output of
the shell, first the end kept in memory (KEEP bytes), then as it comes. Several clients
can be connected (a second dashboard): they see and type the same thing. The daemon stops
when the shell ends (exit); the dashboard starts a new one.

    python3 -m benchlib.terminal_session --folder .dashboard [--cwd DIR]    (daemon)

Nothing here depends on Textual or pyte: standard library only.
"""
from __future__ import annotations

import argparse
import errno
import fcntl
import os
import pty
import selectors
import signal
import socket
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

from benchlib.i18n import _

KEEP = 1 << 20            # bytes of output replayed to a client that connects
TERM = "xterm-256color"


def paths(folder: Path) -> tuple[Path, Path]:
    return folder / "terminal.sock", folder / "terminal.pid"


def message(kind: bytes, content: bytes) -> bytes:
    return kind + struct.pack(">I", len(content)) + content


# --- daemon -----------------------------------------------------------------------------

def _size(fd: int, lines: int, columns: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", lines, columns, 0, 0))


def _restart_drawing(fd: int) -> None:
    """Makes the foreground program redraw (SIGWINCH), even at the same size."""
    try:
        os.killpg(os.tcgetpgrp(fd), signal.SIGWINCH)
    except OSError:
        pass


def daemon(folder: Path, cwd: Path, command: list[str] | None = None) -> int:
    sock_path, pid_path = paths(folder)
    command = command or [os.environ.get("SHELL", "/bin/bash"), "-l"]
    pid, master = pty.fork()
    if pid == 0:   # the shell
        os.chdir(cwd)
        env = dict(os.environ, TERM=TERM, COLORTERM="truecolor", BENCH_TERMINAL="1")
        for v in ("BENCH_EVENTS", "BENCH_STOP", "BENCH_LEVEL"):
            env.pop(v, None)
        os.execvpe(command[0], command, env)
    _size(master, 24, 80)
    # SIGTERM: go through the finally (socket removed, shell told by SIGHUP).
    signal.signal(signal.SIGTERM, lambda *_args: sys.exit(0))
    sock_path.unlink(missing_ok=True)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    os.chmod(sock_path, 0o600)
    server.listen(4)
    pid_path.write_text(str(os.getpid()))
    sel = selectors.DefaultSelector()
    sel.register(master, selectors.EVENT_READ, "pty")
    sel.register(server, selectors.EVENT_READ, "server")
    keep_chars = bytearray()
    clients: dict[socket.socket, bytearray] = {}   # client -> bytes received and not yet read

    def close(c: socket.socket) -> None:
        sel.unregister(c)
        clients.pop(c, None)
        c.close()

    try:
        while True:
            for key, _events in sel.select():
                if key.data == "server":
                    c, _addr = server.accept()
                    c.setblocking(True)
                    try:
                        c.sendall(bytes(keep_chars))
                    except OSError:
                        c.close()
                        continue
                    clients[c] = bytearray()
                    sel.register(c, selectors.EVENT_READ, "client")
                elif key.data == "pty":
                    try:
                        body_data = os.read(master, 65536)
                    except OSError as exc:   # EIO: the shell has ended
                        if exc.errno != errno.EIO:
                            raise
                        body_data = b""
                    if not body_data:
                        return 0
                    keep_chars += body_data
                    if len(keep_chars) > KEEP:
                        del keep_chars[:len(keep_chars) - KEEP]
                    for c in list(clients):
                        try:
                            c.sendall(body_data)
                        except OSError:
                            close(c)
                else:
                    c = key.fileobj
                    try:
                        received_text = c.recv(65536)
                    except OSError:
                        received_text = b""
                    if not received_text:
                        close(c)
                        continue
                    buffer = clients[c]
                    buffer += received_text
                    while len(buffer) >= 5:
                        n = struct.unpack(">I", buffer[1:5])[0]
                        if len(buffer) < 5 + n:
                            break
                        kind, content = bytes(buffer[:1]), bytes(buffer[5:5 + n])
                        del buffer[:5 + n]
                        if kind == b"i":
                            os.write(master, content)
                        elif kind == b"r":
                            try:
                                lines, columns = map(int, content.split())
                            except ValueError:
                                continue
                            _size(master, max(2, lines), max(10, columns))
                            _restart_drawing(master)
    finally:
        for c in list(clients):
            c.close()
        server.close()
        sock_path.unlink(missing_ok=True)
        if pid_path.exists() and pid_path.read_text().strip() == str(os.getpid()):
            pid_path.unlink()
        try:
            os.kill(pid, signal.SIGHUP)
            os.waitpid(pid, 0)
        except OSError:
            pass


# --- dashboard side ----------------------------------------------------------------------

def alive(folder: Path) -> bool:
    sock_path, pid_path = paths(folder)
    try:
        os.kill(int(pid_path.read_text().strip()), 0)
    except (OSError, ValueError):
        return False
    return sock_path.exists()


_launched: list[subprocess.Popen] = []   # daemons launched: detached, never waited for


def ensure(folder: Path, cwd: Path, command: list[str] | None = None,
            delay: float = 5) -> None:
    """Starts the daemon if it is not running, detached from the dashboard (its own
    session), and waits for its socket."""
    if alive(folder):
        return
    argv = [sys.executable, "-m", "benchlib.terminal_session", "--folder", str(folder),
            "--cwd", str(cwd)]
    if command:
        argv += ["--", *command]
    root = Path(__file__).resolve().parent.parent
    env = {k: v for k, v in os.environ.items()
           if k not in ("BENCH_EVENTS", "BENCH_STOP", "BENCH_LEVEL")}
    _launched.append(subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True))
    deadline = time.monotonic() + delay
    while time.monotonic() < deadline:
        if alive(folder):
            return
        time.sleep(0.05)
    raise OSError(_("the terminal daemon did not start"))


class Client:
    """Connection to the session: read() returns the available output (b"": session over)."""

    def __init__(self, folder: Path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(str(paths(folder)[0]))

    def fileno(self) -> int:
        return self.sock.fileno()

    def read(self, n: int = 65536) -> bytes:
        try:
            return self.sock.recv(n)
        except OSError:
            return b""

    def type_text(self, body_data: bytes) -> None:
        self.sock.sendall(message(b"i", body_data))

    def resize(self, lines: int, columns: int) -> None:
        self.sock.sendall(message(b"r", f"{lines} {columns}".encode()))

    def close(self) -> None:
        self.sock.close()


def main() -> int:
    p = argparse.ArgumentParser(description=_("session daemon for the dashboard terminal"))
    p.add_argument("--folder", type=Path, required=True)
    p.add_argument("--cwd", type=Path, default=Path.cwd())
    p.add_argument("command", nargs="*", help=_("program to run (default: $SHELL -l)"))
    a = p.parse_args()
    return daemon(a.folder.resolve(), a.cwd.resolve(), a.command or None)


if __name__ == "__main__":
    sys.exit(main())
