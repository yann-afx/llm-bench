"""Understanding questions (understanding/evaluate.py): pause from the dashboard, then resume."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_runner import FakeServer

ROOT = Path(__file__).resolve().parent.parent
PROJECT = ROOT / "fixtures" / "legacy-maison"
QUESTIONS = """
[[question]]
id = "total"
type = "location"
question = "Where is the total of an order computed?"
expected = ["models/Order.php"]

[[question]]
id = "lines"
type = "location"
question = "Where are the lines of an order stored?"
expected = ["models/OrderLine.php"]
"""


class PauseAndResume(unittest.TestCase):
    def run_evaluate(self, url, extra, env_extra):
        env = dict(os.environ, BENCH_STREAM="0", **env_extra)
        env.pop("BENCH_EVENTS", None)
        return subprocess.run(
            [sys.executable, str(ROOT / "understanding" / "evaluate.py"), "--project", str(PROJECT),
             "--questions", str(self.questions), "--maps", "commented", "--model", "fake",
             "--base-url", url, *extra],
            capture_output=True, text=True, env=env, cwd=ROOT, timeout=120)

    def test_pause_then_resume(self):
        tmp = Path(tempfile.mkdtemp())
        self.questions = tmp / "questions.toml"
        self.questions.write_text(QUESTIONS)
        stop = tmp / "job.stop"
        stop.touch()                                   # pause requested before the 1st question
        server = FakeServer(["ok"])                     # only the loading call
        try:
            out = self.run_evaluate(server.url, [], {"BENCH_STOP": str(stop)})
        finally:
            server.close()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("--resume", out.stdout)
        results = Path(out.stdout.split("results (partial): ")[1].split()[0])
        self.addCleanup(lambda: results.parent.rmdir() if not any(results.parent.iterdir()) else None)
        self.addCleanup(results.unlink)
        self.assertEqual(results.read_text(), "")

        server = FakeServer(["ok", "FILES: models/Order.php", "FILES: models/OrderLine.php"])
        try:
            out = self.run_evaluate(server.url, ["--resume", str(results)], {})
        finally:
            server.close()
        self.assertEqual(out.returncode, 0, out.stderr)
        records = [json.loads(l) for l in results.read_text().splitlines()]
        self.assertEqual([r["id"] for r in records], ["total", "lines"])
        self.assertTrue(all(r["recall"] == 1.0 for r in records))

        server = FakeServer(["ok"])                     # nothing left to ask
        try:
            out = self.run_evaluate(server.url, ["--resume", str(results)], {})
        finally:
            server.close()
        self.assertIn("2 question(s) already asked", out.stdout)
        self.assertEqual(len(results.read_text().splitlines()), 2)

    def test_whole_project_shows_the_code_and_does_not_score_templates(self):
        project = Path(tempfile.mkdtemp())
        (project / "a.php").write_text("<?php echo 'hello from a';")
        (project / "page.html").write_text("<p>template</p>")
        (project / "jquery.js").write_text("library")
        self.questions = project / "questions.toml"
        self.questions.write_text('[[question]]\nid = "a"\ntype = "location"\n'
                                  'question = "Where?"\nexpected = ["a.php"]\n')
        server = FakeServer(["ok", "FILES: a.php, page.html"])
        try:
            out = self.run_evaluate(server.url, ["--project", str(project), "--maps", "whole"], {})
            sent = server.requests[1]["messages"]
        finally:
            server.close()
        self.assertEqual(out.returncode, 0, out.stderr)
        results = Path(out.stdout.split("results: ")[1].split()[0])
        self.addCleanup(lambda: results.parent.rmdir() if not any(results.parent.iterdir()) else None)
        self.addCleanup(results.unlink)
        self.assertIn("full source", sent[0]["content"])
        self.assertIn("=== a.php ===\n<?php echo 'hello from a';", sent[1]["content"])
        self.assertIn("=== page.html ===", sent[1]["content"])
        self.assertNotIn("jquery", sent[1]["content"])
        rec = json.loads(results.read_text())
        self.assertEqual((rec["recall"], rec["precision"], rec["wrong"]), (1.0, 1.0, []))
        self.assertEqual(rec["cited"], ["a.php", "page.html"])

        # With score_all_files, the same template counts as wrongly cited.
        self.questions.write_text("score_all_files = true\n" + self.questions.read_text())
        server = FakeServer(["ok", "FILES: a.php, page.html"])
        try:
            out = self.run_evaluate(server.url, ["--project", str(project), "--maps", "whole"], {})
        finally:
            server.close()
        second = Path(out.stdout.split("results: ")[1].split()[0])
        rec = json.loads(second.read_text().splitlines()[-1])
        if second != results:
            self.addCleanup(second.unlink)
        self.assertEqual((rec["recall"], rec["wrong"]), (1.0, ["page.html"]))


if __name__ == "__main__":
    unittest.main()
