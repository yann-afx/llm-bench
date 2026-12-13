"""Emulated terminal for the dashboard.

The Terminal widget displays a benchlib.terminal_session session (a shell that outlives
the dashboard): the output is interpreted by pyte (screen and history), keys are
translated into terminal sequences. Any interactive program can be run in it, including
a Claude Code session.

Keyboard: when the terminal has focus, every key goes to it, except the function keys
F1 to F12 (the dashboard's: F1 hands control back to the list) and Ctrl+Q (quit the
dashboard; the session keeps going).
Wheel: history (5,000 lines), or passed to the program if it asked for the mouse
(modes 1000/1002/1003, SGR 1006 or X10 encoding), like clicks. Paste: as "bracketed
paste" if the program asked for it (mode 2004).

Additions to pyte 0.8 (Claude Code's full-screen rendering needs them): scrolling of a
region (CSI n S / CSI n T), region reset to the whole screen by CSI r, alternate screen
(modes 1049, 1047, 47), and the CSI > ... sequences (modifyOtherKeys, terminal version)
ignored, which pyte mistook for others (CSI > 4 m became "underline").

Requires pyte (sudo apt install python3-pyte) and Textual.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pyte
from pyte import modes as mo
from rich.segment import Segment
from rich.style import Style
from textual import events
from textual.geometry import Size
from textual.message import Message
from textual.strip import Strip
from textual.widget import Widget

from benchlib import terminal_session
from benchlib.i18n import _

HISTORY = 5000
PASTE_MODE = 2004 << 5      # bracketed paste (private mode, shifted by pyte)
DECCKM = 1 << 5              # arrows in "application" mode (absent from pyte.modes)
ALTERNATE_MODES = {1049 << 5, 1047 << 5, 47 << 5}   # alternate screen
MOUSE_CLICKS, MOUSE_DRAG, MOUSE_ALL = 1000 << 5, 1002 << 5, 1003 << 5
MOUSE_SGR = 1006 << 5

# CSI with ">", "=" or "<": pyte ignores the marker and runs the sequence as another one;
# they are removed from the stream. A sequence cut at the end of a read waits for the next.
_PRIVATE_SEQ = re.compile(rb"\x1b\[[<=>][0-9;:]*[ -/]*[@-~]")
_INCOMPLETE_SEQ = re.compile(rb"\x1b(\[[0-9;:?<=>]*[ -/]*)?$")


def apply_filter(body_data: bytes) -> tuple[bytes, bytes]:
    """(bytes for pyte, remainder to keep for the next read)."""
    rest = b""
    m = _INCOMPLETE_SEQ.search(body_data)
    if m:
        body_data, rest = body_data[:m.start()], body_data[m.start():]
    return _PRIVATE_SEQ.sub(b"", body_data), rest

# Special keys -> sequences (xterm). Arrows: "application" form if DECCKM.
TOUCHES = {
    "enter": "\r", "tab": "\t", "shift+tab": "\x1b[Z", "escape": "\x1b",
    "backspace": "\x7f", "ctrl+h": "\x08", "delete": "\x1b[3~", "insert": "\x1b[2~",
    "home": "\x1b[H", "end": "\x1b[F", "pageup": "\x1b[5~", "pagedown": "\x1b[6~",
    "f2": "\x1bOQ", "f3": "\x1bOR", "f4": "\x1bOS", "f5": "\x1b[15~", "f6": "\x1b[17~",
    "f7": "\x1b[18~", "f8": "\x1b[19~", "f9": "\x1b[20~", "f10": "\x1b[21~",
    "f11": "\x1b[23~", "f12": "\x1b[24~", "alt+enter": "\x1b\r", "shift+enter": "\r",
}
ARROWS = {"up": "A", "down": "B", "right": "C", "left": "D"}
MODIFIERS = {"shift": 2, "alt": 3, "shift+alt": 4, "ctrl": 5, "shift+ctrl": 6, "ctrl+shift": 6,
          "alt+ctrl": 7, "ctrl+alt": 7}


def color(c: str) -> str | None:
    """pyte color -> Rich color (None: the theme's)."""
    if not c or c == "default":
        return None
    if len(c) == 6 and all(x in "0123456789abcdefABCDEF" for x in c):
        return "#" + c.lower()
    if c.startswith("bright"):
        return "bright_" + c[6:]
    return {"brown": "yellow"}.get(c, c)


def sequence(key: str, char: str | None, application: bool) -> str | None:
    """What the terminal sends for a Textual key; None: nothing."""
    for prefix in ("", "shift+", "alt+", "ctrl+", "shift+alt+", "ctrl+shift+", "shift+ctrl+",
                    "ctrl+alt+", "alt+ctrl+"):
        base = key[len(prefix):] if key.startswith(prefix) else None
        if base in ARROWS and prefix:
            return f"\x1b[1;{MODIFIERS[prefix[:-1]]}{ARROWS[base]}"
        if base in ARROWS:
            return ("\x1bO" if application else "\x1b[") + ARROWS[base]
    if key in TOUCHES:
        return TOUCHES[key]
    if key.startswith("alt+") and char is None and len(key) == 5:
        return "\x1b" + key[4]
    if char is not None:
        if key.startswith("alt+") and len(char) == 1:
            return "\x1b" + char
        return char
    if key.startswith("ctrl+") and len(key) == 6 and key[5].isalpha():
        return chr(ord(key[5].lower()) - 96)
    return None


class TerminalStream(pyte.ByteStream):
    """pyte stream that also knows CSI n S and CSI n T (scrolling of a region)."""
    csi = {**pyte.ByteStream.csi, "S": "scroll_up", "T": "scroll_down"}


class TerminalScreen(pyte.HistoryScreen):
    """pyte screen that answers the program's questions (cursor position, attributes),
    scrolls a region and has an alternate screen."""

    def __init__(self, columns: int, lines: int, answer):
        self._main_view = None    # main screen kept during the alternate screen
        super().__init__(columns, lines, history=HISTORY, ratio=0.5)
        self._answer = answer

    def write_process_input(self, data: str) -> None:
        self._answer(data.encode())

    def reset(self) -> None:
        self._main_view = None
        super().reset()

    @property
    def alternate(self) -> bool:
        return self._main_view is not None

    def _without_history(self) -> bool:
        """Alternate screen or partial region: what leaves the screen does not go into the
        history (a full-screen program redraws, it does not scroll)."""
        return self.alternate or (self.margins is not None
                                and self.margins != (0, self.lines - 1))

    def index(self) -> None:
        if self._without_history():
            pyte.Screen.index(self)
        else:
            super().index()

    def reverse_index(self) -> None:
        if self._without_history():
            pyte.Screen.reverse_index(self)
        else:
            super().reverse_index()

    def set_margins(self, top=None, bottom=None, **_kw) -> None:
        """DECSTBM. pyte keeps the old bottom when it is missing (CSI r, CSI 0 r): the
        region stayed reduced and everything written below piled up on its last line.
        Here, without a bottom, the region goes down to the bottom of the screen (like
        xterm)."""
        if not top and not bottom:
            self.margins = None
            self.cursor_position()
            return
        super().set_margins(top or 1, bottom or self.lines)

    def scroll_up(self, n: int = 1, **_kw) -> None:
        """CSI n S: the scrolling region moves up n lines, the cursor does not move."""
        top, bottom = self.margins or (0, self.lines - 1)
        y, x = self.cursor.y, self.cursor.x
        self.cursor.y = bottom
        for _i in range(max(1, n)):
            pyte.Screen.index(self)
        self.cursor.y, self.cursor.x = y, x

    def scroll_down(self, n: int = 1, **_kw) -> None:
        """CSI n T: the region moves down n lines."""
        top, bottom = self.margins or (0, self.lines - 1)
        y, x = self.cursor.y, self.cursor.x
        self.cursor.y = top
        for _i in range(max(1, n)):
            pyte.Screen.reverse_index(self)
        self.cursor.y, self.cursor.x = y, x

    def set_mode(self, *modes, **kwargs) -> None:
        shifted_modes = {m << 5 for m in modes} if kwargs.get("private") else set()
        if shifted_modes & ALTERNATE_MODES and not self.alternate:
            self._main_view = ({y: self.buffer[y].copy() for y in range(self.lines)},
                               self.cursor.x, self.cursor.y, self.cursor.attrs)
            self.buffer.clear()
            self.dirty.update(range(self.lines))
        super().set_mode(*modes, **kwargs)

    def reset_mode(self, *modes, **kwargs) -> None:
        shifted_modes = {m << 5 for m in modes} if kwargs.get("private") else set()
        super().reset_mode(*modes, **kwargs)
        if shifted_modes & ALTERNATE_MODES and self.alternate:
            lines, x, y, attrs = self._main_view
            self._main_view = None
            self.buffer.clear()
            for n, line in lines.items():
                if n < self.lines:
                    self.buffer[n].update(line)
            self.cursor.x = min(x, self.columns - 1)
            self.cursor.y = min(y, self.lines - 1)
            self.cursor.attrs = attrs
            self.dirty.update(range(self.lines))


class Terminal(Widget, can_focus=True):
    """The dashboard's terminal session."""

    DEFAULT_CSS = """
    Terminal { height: 1fr; width: 1fr; }
    """

    class Finished(Message):
        """The session has ended (exit) or can no longer be reached."""

    def __init__(self, folder: Path, cwd: Path, *, command: list[str] | None = None,
                 active: bool = True, id: str | None = None):
        """active=False: no session (screenshots, tests); a message instead."""
        super().__init__(id=id)
        self.folder, self.cwd, self.command = folder, cwd, command
        self.active = active
        self.term_screen = TerminalScreen(80, 24, self._send)
        self.stream = TerminalStream(self.term_screen)
        self._remainder = b""               # sequence cut at the end of a read
        self._mouse_cell = None        # last cell sent (movements)
        self.client: terminal_session.Client | None = None
        self._needs_redraw = False
        self.error = "" if active else _("terminal disabled (screenshots)")

    # --- session ---------------------------------------------------------------------
    def connect(self) -> None:
        """Connects to the session (started if needed); the end of its output redraws the screen."""
        if not self.active:
            return
        self.disconnect()
        self.term_screen.reset()
        self._remainder = b""
        if self.size.width and self.size.height:
            self.term_screen.resize(self.size.height, self.size.width)
        try:
            terminal_session.ensure(self.folder, self.cwd, self.command)
            self.client = terminal_session.Client(self.folder)
        except OSError as exc:
            self.client, self.error = None, _("terminal unavailable: {error}").format(error=exc)
            self.refresh()
            return
        self.error = ""
        asyncio.get_running_loop().add_reader(self.client.fileno(), self._read)
        # The replayed output may have been produced at other sizes, and a full-screen
        # program (Claude Code) only repaints everything if the size really changes: one
        # column less for a moment, then the real size.
        try:
            self.client.resize(max(2, self.size.height), max(10, self.size.width - 1))
        except OSError:
            pass
        self.set_timer(0.2, self._size_to_session)

    def disconnect(self) -> None:
        if self.client is not None:
            try:
                asyncio.get_running_loop().remove_reader(self.client.fileno())
            except (RuntimeError, ValueError, OSError):
                pass
            self.client.close()
            self.client = None

    def _read(self) -> None:
        body_data = self.client.read() if self.client else b""
        if not body_data:
            self.disconnect()
            self.error = _("session ended")
            self.post_message(self.Finished())
            self.refresh()
            return
        clean, self._remainder = apply_filter(self._remainder + body_data)
        self.stream.feed(clean)
        self._needs_redraw = True

    def _send(self, body_data: bytes) -> None:
        if self.client is not None:
            try:
                self.client.type_text(body_data)
            except OSError:
                pass

    def type_text(self, text: str) -> None:
        """Types text at the prompt, without Enter: nothing is run."""
        self._send(text.encode())

    def _size_to_session(self) -> None:
        l, c = max(2, self.size.height), max(10, self.size.width)
        if (self.term_screen.lines, self.term_screen.columns) != (l, c):
            self.term_screen.resize(l, c)
        if self.client is not None:
            try:
                self.client.resize(l, c)
            except OSError:
                pass

    # --- Textual ---------------------------------------------------------------------
    def on_mount(self) -> None:
        # The connection waits for the first known size (on_resize): the replayed output
        # must land in a screen of the right size, otherwise it is lost.
        self.set_interval(1 / 30, self._refresh)   # at most 30 frames per second

    def on_unmount(self) -> None:
        self.disconnect()

    def _refresh(self) -> None:
        if self._needs_redraw:
            self._needs_redraw = False
            self.refresh()

    def on_resize(self, event: events.Resize) -> None:
        if self.client is None and not self.error and self.size.width and self.size.height:
            self.term_screen.resize(self.size.height, self.size.width)
            self.connect()
            return
        self._size_to_session()

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return container.height

    def on_key(self, event: events.Key) -> None:
        if re.fullmatch(r"(shift\+|ctrl\+|alt\+)*f\d+", event.key):
            return   # function keys: the dashboard's
        seq = sequence(event.key, event.character, DECCKM in self.term_screen.mode)
        if seq is None:
            return
        event.stop()
        event.prevent_default()
        if self.term_screen.history.position < self.term_screen.history.size:   # back to the bottom
            while self.term_screen.history.position < self.term_screen.history.size:
                self.term_screen.next_page()
        self._send(seq.encode())

    def on_paste(self, event: events.Paste) -> None:
        event.stop()
        text = event.text.replace("\r\n", "\r").replace("\n", "\r")
        if PASTE_MODE in self.term_screen.mode:
            text = f"\x1b[200~{text}\x1b[201~"
        self._send(text.encode())

    # --- mouse: to the program if it asked for it, otherwise the history ------------------
    def _mouse(self) -> int:
        m = self.term_screen.mode
        return (3 if MOUSE_ALL in m else 2 if MOUSE_DRAG in m
                else 1 if MOUSE_CLICKS in m else 0)

    def _send_mouse(self, event: events.MouseEvent, button: int, release=False) -> None:
        b = button + (4 if event.shift else 0) + (8 if event.meta else 0) + \
            (16 if event.ctrl else 0)
        x, y = max(0, event.x) + 1, max(0, event.y) + 1
        if MOUSE_SGR in self.term_screen.mode:
            seq = f"\x1b[<{b};{x};{y}{'m' if release else 'M'}".encode()
        else:
            if release:
                b = 3 + (b & ~3 & ~64)
            seq = b"\x1b[M" + bytes([32 + b, min(255, 32 + x), min(255, 32 + y)])
        self._send(seq)

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.stop()
        if self._mouse():
            self._send_mouse(event, 64)
            return
        self.term_screen.prev_page()
        self.refresh()

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.stop()
        if self._mouse():
            self._send_mouse(event, 65)
            return
        self.term_screen.next_page()
        self.refresh()

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if self._mouse() and 1 <= event.button <= 3:
            event.stop()
            self._mouse_cell = (event.x, event.y)
            self._send_mouse(event, event.button - 1)

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self._mouse() and 1 <= event.button <= 3:
            event.stop()
            self._mouse_cell = None
            self._send_mouse(event, event.button - 1, release=True)

    def on_mouse_move(self, event: events.MouseMove) -> None:
        level = self._mouse()
        if level < 2 or (event.button == 0 and level < 3):
            return
        if (event.x, event.y) == self._mouse_cell:
            return
        self._mouse_cell = (event.x, event.y)
        button = event.button - 1 if 1 <= event.button <= 3 else 3
        self._send_mouse(event, 32 + button)

    def on_focus(self) -> None:
        self.refresh()

    def on_blur(self) -> None:
        self.refresh()

    def render_line(self, y: int) -> Strip:
        width = self.size.width
        if self.error and y == 0:
            return Strip([Segment(self.error[:width], Style(dim=True))])
        if y >= self.term_screen.lines:
            return Strip.blank(width)
        line = self.term_screen.buffer[y]
        cursor = (self.has_focus and not self.term_screen.cursor.hidden
                   and y == self.term_screen.cursor.y
                   and self.term_screen.history.position >= self.term_screen.history.size)
        segments: list[Segment] = []
        text, current_style = [], None
        for x in range(min(width, self.term_screen.columns)):
            ch = line[x]
            if ch.data == "" and x and line[x - 1].data:
                continue   # right half of a wide character (already two cells)
            style = Style(color=color(ch.fg), bgcolor=color(ch.bg), bold=ch.bold,
                          italic=ch.italics, underline=ch.underscore,
                          strike=ch.strikethrough,
                          reverse=ch.reverse != (cursor and x == self.term_screen.cursor.x))
            if style != current_style and text:
                segments.append(Segment("".join(text), current_style))
                text = []
            current_style = style
            text.append(ch.data or " ")
        if text:
            segments.append(Segment("".join(text), current_style))
        return Strip(segments).adjust_cell_length(width)
