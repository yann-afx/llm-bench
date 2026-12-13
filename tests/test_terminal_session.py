"""benchlib.terminal_session: a shell that outlives its clients (the dashboard)."""
import os
import select
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from benchlib import terminal_session as st


def read_until(client, expected: bytes, delay: float = 5) -> bytes:
    received_text = b""
    deadline = time.monotonic() + delay
    while expected not in received_text and time.monotonic() < deadline:
        if select.select([client], [], [], 0.1)[0]:
            chunk = client.read()
            if not chunk:
                break
            received_text += chunk
    return received_text


class Session(unittest.TestCase):
    def setUp(self):
        # Short: the length of a Unix socket path is limited (108 bytes).
        self.folder = Path(tempfile.mkdtemp(prefix="st"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        st.ensure(self.folder, self.folder, ["/bin/sh"])
        self.addCleanup(self.stop)

    def stop(self):
        try:
            os.kill(int((self.folder / "terminal.pid").read_text()), 15)
        except (OSError, ValueError):
            pass

    def test_survives_its_client_and_replays(self):
        c = st.Client(self.folder)
        c.type_text(b"echo bon$((20+3))jour\n")
        self.assertIn(b"bon23jour", read_until(c, b"bon23jour"))
        c.close()
        self.assertTrue(st.alive(self.folder))
        c2 = st.Client(self.folder)
        self.assertIn(b"bon23jour", read_until(c2, b"bon23jour"))   # replayed
        c2.resize(33, 99)
        c2.type_text(b"stty size\n")
        self.assertIn(b"33 99", read_until(c2, b"33 99"))
        c2.close()

    def test_ends_with_the_shell(self):
        c = st.Client(self.folder)
        c.type_text(b"exit\n")
        deadline = time.monotonic() + 5
        while st.alive(self.folder) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(st.alive(self.folder))
        self.assertFalse((self.folder / "terminal.sock").exists())
        c.close()


if __name__ == "__main__":
    unittest.main()
