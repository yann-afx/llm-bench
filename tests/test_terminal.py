"""benchlib.terminal: keys and colours of the dashboard's terminal (needs pyte)."""
import unittest

try:
    from benchlib import terminal
except ImportError:   # pyte or Textual missing
    terminal = None


@unittest.skipIf(terminal is None, "pyte or Textual missing")
class Keys(unittest.TestCase):
    def test_keys(self):
        s = terminal.sequence
        self.assertEqual(s("a", "a", False), "a")
        self.assertEqual(s("enter", "\r", False), "\r")
        self.assertEqual(s("ctrl+c", "\x03", False), "\x03")
        self.assertEqual(s("ctrl+c", None, False), "\x03")
        self.assertEqual(s("up", None, False), "\x1b[A")
        self.assertEqual(s("up", None, True), "\x1bOA")          # application mode
        self.assertEqual(s("ctrl+left", None, False), "\x1b[1;5D")
        self.assertEqual(s("shift+tab", None, False), "\x1b[Z")
        self.assertEqual(s("alt+b", None, False), "\x1bb")
        self.assertEqual(s("pageup", None, False), "\x1b[5~")
        self.assertEqual(s("escape", "\x1b", False), "\x1b")

    def test_colours(self):
        c = terminal.color
        self.assertIsNone(c("default"))
        self.assertEqual(c("red"), "red")
        self.assertEqual(c("brightred"), "bright_red")
        self.assertEqual(c("50c878"), "#50c878")
        self.assertEqual(c("brown"), "yellow")


@unittest.skipIf(terminal is None, "pyte or Textual missing")
class Sequences(unittest.TestCase):
    """What pyte 0.8 lacks and Claude Code's full-screen renderer uses."""

    def term_screen(self, columns=10, lines=4):
        e = terminal.TerminalScreen(columns, lines, lambda b: None)
        return e, terminal.TerminalStream(e)

    def test_filter(self):
        f = terminal.apply_filter
        self.assertEqual(f(b"a\x1b[>4mb"), (b"ab", b""))
        self.assertEqual(f(b"a\x1b[>0q\x1b[1mb"), (b"a\x1b[1mb", b""))
        self.assertEqual(f(b"a\x1b[>"), (b"a", b"\x1b[>"))     # cut: kept for the next read
        self.assertEqual(f(b"a\x1b"), (b"a", b"\x1b"))
        self.assertEqual(f(b"\x1b[?25l"), (b"\x1b[?25l", b""))

    def test_no_underline_from_modify_other_keys(self):
        e, f = self.term_screen()
        f.feed(terminal.apply_filter(b"\x1b[>4mx")[0])
        self.assertFalse(e.buffer[0][0].underscore)

    def test_scroll_region(self):
        e, f = self.term_screen()
        f.feed(b"\x1b[1;1Ha\x1b[2;1Hb\x1b[3;1Hc\x1b[4;1Hd")
        f.feed(b"\x1b[2;3r\x1b[1S\x1b[r")          # rows 2-3 scroll up by one
        self.assertEqual([l.rstrip() for l in e.display], ["a", "c", "", "d"])
        f.feed(b"\x1b[1;4r\x1b[2T\x1b[r")          # whole screen down by two
        self.assertEqual([l.rstrip() for l in e.display], ["", "", "a", "c"])

    def test_reset_margins(self):
        """CSI r gives the whole screen back to scrolling (pyte kept the old bottom)."""
        e, f = self.term_screen()
        f.feed(b"\x1b[1;2r\x1b[r")
        self.assertIsNone(e.margins)
        f.feed(b"\x1b[H\x1b[3Bx")               # cursor down is no longer stopped at row 2
        self.assertEqual(e.display[3].rstrip(), "x")
        f.feed(b"\x1b[2r")                       # top only: down to the last row
        self.assertEqual(tuple(e.margins), (1, 3))

    def test_alternate_screen(self):
        e, f = self.term_screen()
        f.feed(b"shell$")
        f.feed(b"\x1b[?1049h\x1b[2J\x1b[Hfull")
        self.assertTrue(e.alternate)
        self.assertEqual(e.display[0].rstrip(), "full")
        f.feed(b"\x1b[?1049l")
        self.assertFalse(e.alternate)
        self.assertEqual(e.display[0].rstrip(), "shell$")
        self.assertEqual(e.cursor.x, 6)


@unittest.skipIf(terminal is None, "pyte or Textual missing")
class FullScreen(unittest.TestCase):
    """F10 shows the terminal alone, F10 again or F1 (to the list) brings the layout back."""

    def test_toggle(self):
        import asyncio, tempfile
        from pathlib import Path
        import dashboard

        async def scenario(folder):
            app = dashboard.Dashboard(folder=folder, start_llamaswap=False, terminal=False)
            async with app.run_test(size=(240, 60)) as pilot:
                await pilot.pause(0.3)
                term_screen, frame = app.query_one("#screen-grid"), app.query_one("#terminal-frame")
                normal = frame.size
                await pilot.press("f10"); await pilot.pause(0.2)
                self.assertTrue(term_screen.has_class("full"))
                self.assertFalse(app.query_one("#left").display)
                self.assertEqual(frame.outer_size.width, 240)
                self.assertGreater(frame.size.height, normal.height)
                self.assertEqual(app.focused.id, "terminal")
                await pilot.press("f10"); await pilot.pause(0.2)
                self.assertFalse(term_screen.has_class("full"))
                self.assertEqual(frame.size, normal)
                await pilot.press("f10"); await pilot.pause(0.2)
                await pilot.press("f1"); await pilot.pause(0.2)
                self.assertFalse(term_screen.has_class("full"))
                self.assertEqual(app.focused.id, "list")

        with tempfile.TemporaryDirectory() as d:
            asyncio.run(scenario(Path(d) / ".dashboard"))


if __name__ == "__main__":
    unittest.main()
