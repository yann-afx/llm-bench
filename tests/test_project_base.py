"""Knowledge base of a project (understanding/project_base.py): links, building, updating."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.test_runner import FakeServer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "understanding"))
import project_base  # noqa: E402

CARD = "SUMMARY: Shows the page.\n- reads nothing"


class ProjectBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project, self.base = Path(tmp.name) / "p", Path(tmp.name) / "base.json"
        (self.project / "tpl").mkdir(parents=True)
        (self.project / "a.php").write_text("<?php\nshow('tpl/page.html');\n// show('tpl/old.html');\n")
        (self.project / "tpl" / "page.html").write_text("<p>page</p><!-- old.html -->")
        (self.project / "tpl" / "old.html").write_text("<p>old</p>")

    def run_base(self, action, answers=()):
        server = FakeServer(["ok", *answers])
        try:
            out = subprocess.run(
                [sys.executable, str(ROOT / "understanding" / "project_base.py"), *action.split(),
                 "--project", str(self.project), "--base", str(self.base), "--model", "fake",
                 "--base-url", server.url], capture_output=True, text=True, cwd=ROOT, timeout=60,
                env=dict(os.environ, BENCH_STREAM="0"))
            return out, server.requests
        finally:
            server.close()

    def test_links_ignore_comments(self):
        found = project_base.links(project_base.sources(self.project))
        self.assertEqual(found, {"a.php": ["tpl/page.html"], "tpl/old.html": [], "tpl/page.html": []})

    def test_a_card_may_name_a_file_without_its_folder(self):
        code = {"a/x.php": "", "b/x.php": "", "js/one.js": ""}
        self.assertEqual(project_base.named_files(code, "one.js, ../js/one.js, x.php, b/x.php"),
                         (["js/one.js", "b/x.php"], ["x.php"]))

    def test_classes_a_file_uses_without_loading_them(self):
        code = {"doc.php": "<?php\nclass Doc extends Base {\n  function a() { new Lang(1); Cat::all(); Other::x(); }\n"
                           "  // new Hidden();\n}\n",
                "base.php": "<?php\nclass Base {}\nclass Hidden {}\n",
                "lang.php": "<?php\nclass Lang {}\n", "cat.php": "<?php\nclass Cat {}\n",
                "all.php": "<?php\nrequire_once 'cat.php';\nrequire_once('base.php');\n",
                "short.php": "<?php\nrequire_once 'doc.php';\n",
                "page.php": "<?php\nrequire_once 'all.php';\nrequire_once 'doc.php';\n$d = new Doc(); Cat::all(); lang::x();\n"}
        found = project_base.classes_to_load(code)
        self.assertEqual(found["doc.php"], ["Base", "Lang", "Cat"])
        self.assertEqual(found["page.php"], ["Lang"])     # Doc, Cat and Base are loaded
        self.assertEqual(found["short.php"], ["Base", "Lang", "Cat"])     # needed by doc.php
        self.assertEqual(found["lang.php"], [])

    def test_only_the_cards_of_changed_files_are_rewritten(self):
        out, _ = self.run_base("build files", [CARD] * 3)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        topics = [f"{t}: see a.php and gone.php" for t in project_base.TOPICS]
        out, _ = self.run_base("build topics", topics)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(self.run_base("status")[0].stdout, "")
        card = json.loads(self.base.read_text())["topics"]["data"]
        self.assertEqual((list(card["sources"]), card["unknown"]), (["a.php"], ["gone.php"]))

        # A file that no topic cites: its card only.
        (self.project / "tpl" / "page.html").write_text("<p>new</p>")
        self.assertEqual(self.run_base("status")[0].stdout.split(), ["file", "tpl/page.html"])
        out, requests = self.run_base("build files", ["SUMMARY: New page."])
        self.assertEqual(len(requests), 2)              # loading, then one card
        self.assertIn("New page.", self.run_base("show")[0].stdout)

        # A cited file: the topics are out of date too, and say so to the model.
        (self.project / "a.php").write_text("<?php\n")
        self.assertIn("topic  data", self.run_base("status")[0].stdout)
        self.assertIn("Topic: data (OUT OF DATE", self.run_base("show")[0].stdout)

    def test_unreadable_answer_leaves_no_card(self):
        out, _ = self.run_base("build files", ["no format", CARD, CARD])
        self.assertEqual(out.returncode, 1)
        self.assertEqual(sorted(json.loads(self.base.read_text())["files"]), ["tpl/old.html", "tpl/page.html"])


if __name__ == "__main__":
    unittest.main()
