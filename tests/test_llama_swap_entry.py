"""tools/llama-swap-entry.py: text edits of the llama-swap configuration."""
import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("llama_swap_entry",
                                              ROOT_DIR / "tools" / "llama-swap-entry.py")
lse = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lse)

CONFIG = """\
# my config
healthCheckTimeout: 600

models:
  # first model
  "a":
    cmd: >
      llama-server --port ${PORT}
      -m /m/a.gguf

  # second model, with a comment inside
  b:
    cmd: /opt/b --port ${PORT}
    # checked at start
    checkEndpoint: /v1/models

groups:
  g:
    members: ["a", "b"]
"""

try:
    import yaml  # noqa: F401
    WITH_YAML = True
except ImportError:
    WITH_YAML = False


class Entries(unittest.TestCase):
    def test_list(self):
        found, removal, _ = lse.entries(CONFIG.splitlines())
        self.assertEqual(list(found), ["a", "b"])
        self.assertEqual(removal, "  ")
        i, j = found["b"]
        self.assertEqual(CONFIG.splitlines()[j - 1].strip(), "checkEndpoint: /v1/models")

    def test_add_before_next_top_key(self):
        out = lse.change(CONFIG, "add", "c", ["cmd: >", "  /opt/c --port ${PORT}"])
        self.assertIn('  "c":\n    cmd: >\n      /opt/c --port ${PORT}\n\ngroups:', out)
        if WITH_YAML:
            self.assertIsNotNone(lse.check(CONFIG, out, "add", "c"))

    def test_modify_keeps_comments_and_others(self):
        out = lse.change(CONFIG, "edit", "a", ["cmd: /new --port ${PORT}"])
        self.assertIn("  # first model\n  \"a\":\n    cmd: /new --port ${PORT}\n\n  # second", out)
        self.assertIn("    # checked at start", out)

    def test_remove(self):
        out = lse.change(CONFIG, "remove", "b", None)
        self.assertNotIn("/opt/b", out)
        self.assertIn("groups:", out)
        self.assertIn("-m /m/a.gguf", out)

    def test_refusals(self):
        with self.assertRaises(lse.Refusal):
            lse.change(CONFIG, "add", "a", ["cmd: x"])
        with self.assertRaises(lse.Refusal):
            lse.change(CONFIG, "remove", "zz", None)
        with self.assertRaises(lse.Refusal):
            lse.change("x: 1\n", "add", "a", ["cmd: x"])

    def test_fragment_whole_entry_or_body(self):
        whole = '    "c":\n      cmd: /opt/c\n      ttl: 60\n'
        self.assertEqual(lse.fragment_body(whole, "c"), ["cmd: /opt/c", "ttl: 60"])
        self.assertEqual(lse.fragment_body("cmd: /opt/c\n", "c"), ["cmd: /opt/c"])

    @unittest.skipUnless(WITH_YAML, "PyYAML missing")
    def test_check_refuses_entry_without_cmd(self):
        out = lse.change(CONFIG, "edit", "a", ["ttl: 5"])
        with self.assertRaises(lse.Refusal):
            lse.check(CONFIG, out, "edit", "a")


class Line(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.config = self.tmp / "llama-swap.yaml"
        self.config.write_text(CONFIG)
        for name, val in (("ROOT_DIR", self.tmp), ("DASHBOARD", self.tmp / ".dashboard")):
            p = mock.patch.object(lse, name, val)
            p.start()
            self.addCleanup(p.stop)

    def launch(self, *args):
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["x", *args, "--config", str(self.config),
                                             "--wait", "0"]), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            return lse.main(), output.getvalue()

    def test_add_writes_and_saves(self):
        code, _ = self.launch("add", "c", "--cmd", "/opt/c --port ${PORT}",
                              "--check-endpoint", "/health")
        self.assertEqual(code, 0)
        self.assertIn("checkEndpoint: /health", self.config.read_text())
        self.assertEqual(len(list((self.tmp / "archives").glob("*.yaml"))), 1)
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])   # atomic write: no temp file left

    def test_dry_run_writes_nothing(self):
        code, output = self.launch("remove", "b", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("-    cmd: /opt/b", output)
        self.assertEqual(self.config.read_text(), CONFIG)

    def test_missing_model_file(self):
        code, output = self.launch("add", "c", "--cmd", "x", "--model-file",
                                   str(self.tmp / "absent.gguf"))
        self.assertEqual(code, 1)
        self.assertEqual(self.config.read_text(), CONFIG)

    def test_refused_while_dashboard_open(self):
        (self.tmp / ".dashboard").mkdir()
        (self.tmp / ".dashboard" / "dashboard.pid").write_text(str(lse.os.getpid()))
        with mock.patch.dict(lse.os.environ, {}, clear=False):
            lse.os.environ.pop("BENCH_EVENTS", None)
            code, output = self.launch("remove", "b")
        self.assertEqual(code, 1)
        self.assertIn("--gpu", output)
        self.assertEqual(self.config.read_text(), CONFIG)


if __name__ == "__main__":
    unittest.main()
