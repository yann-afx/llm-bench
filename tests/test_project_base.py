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
import base_update  # noqa: E402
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

        # A file that no topic cites: its card, and the topics wait for an update, without
        # being said out of date to the model.
        (self.project / "tpl" / "page.html").write_text("<p>new</p>")
        self.assertEqual(self.run_base("status")[0].stdout.split("\n")[0].split(), ["file", "tpl/page.html"])
        self.assertNotIn("Topic: data (OUT OF DATE", self.run_base("show")[0].stdout)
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

    def topics(self):
        return json.loads(self.base.read_text())["topics"]

    def build_all(self):
        self.run_base("build files", [CARD] * 3)
        text = "# Card\n\n- `a.php` shows `tpl/page.html`\n- nothing else"
        self.run_base("build topics", [text] * 5)

    def test_update_changes_only_the_lines_asked_for(self):
        self.build_all()
        (self.project / "a.php").write_text("<?php\nfunction page() {\n  show('tpl/old.html');\n}\n")
        self.assertEqual(self.run_base("status")[0].stdout.count("topic"), 5)
        out, requests = self.run_base("update", [
            "SUMMARY: Shows the old page.", "ok",        # "ok": the model is loaded again
            "ANALYSIS: line 3 is false.\nREPLACE 3: [3] `a.php` shows `tpl/old.html` in `page()`",
            "NO CHANGE", "NO CHANGE", "NO CHANGE",
            "ANALYSIS: x\nDELETE 4\nADD AFTER 3: `page()` is new"])
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        asked = requests[3]["messages"][1]["content"]
        for expected in ("-show('tpl/page.html');", "+  show('tpl/old.html');", "Shows the old page.",
                         "[3] - `a.php` shows"):
            self.assertIn(expected, asked)
        cards = self.topics()
        self.assertEqual(cards["architecture"]["text"],
                         "# Card\n\n- `a.php` shows `tpl/old.html` in `page()`\n- nothing else")
        self.assertEqual(cards["journeys"]["text"],
                         "# Card\n\n- `a.php` shows `tpl/page.html`\n- `page()` is new")
        self.assertNotIn("updates", cards["data"])
        self.assertEqual(self.run_base("status")[0].stdout, "")

        self.assertEqual(self.run_base("undo")[0].returncode, 0)
        self.assertEqual(self.topics()["architecture"]["text"], cards["data"]["text"])
        self.assertEqual(self.run_base("status")[0].stdout.count("topic"), 5)

    def test_a_comment_or_a_space_asks_the_model_nothing(self):
        self.build_all()
        (self.project / "a.php").write_text("<?php\n// a comment\nshow('tpl/page.html');\n\n")
        out, requests = self.run_base("update")
        self.assertEqual((out.returncode, requests), (0, []), out.stdout + out.stderr)
        self.assertEqual(self.run_base("status")[0].stdout, "")

    def test_an_invented_name_is_refused_then_the_card_stays_out_of_date(self):
        self.build_all()
        (self.project / "a.php").write_text("<?php\nshow('tpl/old.html');\n")
        bad = "ANALYSIS: x\nREPLACE 3: `a.php` calls `invented()` of `gone.php`"
        out, requests = self.run_base("update", [CARD, "ok", bad, "ANALYSIS: x\nREPLACE 3: `a.php` shows `old.html`",
                                                 bad, bad, "NO CHANGE", "NO CHANGE", "NO CHANGE"])
        self.assertEqual(out.returncode, 1)
        self.assertIn("gone.php, invented", requests[4]["messages"][-1]["content"])
        self.assertEqual(self.topics()["architecture"]["text"].splitlines()[2], "- `a.php` shows `old.html`")
        self.assertEqual(self.run_base("status")[0].stdout.split(), ["topic", "data"])

    def test_a_base_older_than_update_starts_from_the_code_it_describes(self):
        self.build_all()
        base = json.loads(self.base.read_text())
        for card in base["topics"].values():
            del card["state"]
        self.base.write_text(json.dumps(base))
        self.base.with_suffix(".code.gz").unlink()
        self.assertEqual(self.run_base("update")[0].returncode, 0)     # keeps the code
        self.assertIn("state", self.topics()["data"])

        for card in base["topics"].values():
            card.pop("state", None)
        self.base.write_text(json.dumps(base))
        (self.project / "a.php").write_text("<?php\nother();\n")
        out, _ = self.run_base("update", [CARD])                       # too late: says so
        self.assertEqual(out.returncode, 1)
        self.assertIn("build topics", out.stdout)


class Operations(unittest.TestCase):
    def test_parse(self):
        parse = base_update.parse
        self.assertEqual(parse("ANALYSIS: nothing.\nNO CHANGE"), [])
        self.assertIsNone(parse("The card is fine."))
        self.assertEqual(parse("**REPLACE 12:** a\n  - b\n- DELETE [3]\nADD AFTER 4: c"),
                         [("REPLACE", 12, "a\n  - b"), ("DELETE", 3, ""), ("ADD AFTER", 4, "c")])
        self.assertEqual(parse("ADD AFTER 4:\n[5] - a\n[6] - b"), [("ADD AFTER", 4, "- a\n- b")])

    def test_apply_refuses_what_it_cannot_do(self):
        lines = ["# T", "", "  - a", "b"]
        text, done, problems = base_update.apply(lines, [("REPLACE", 3, "- c"), ("ADD AFTER", 3, "d"),
                                                         ("DELETE", 3, ""), ("DELETE", 2, ""),
                                                         ("REPLACE", 4, "b")])
        self.assertEqual(text, "# T\n\n  - c\n  - d\nb")
        self.assertEqual(len(done), 2)
        self.assertEqual(len(problems), 1)      # DELETE 3 again; an empty line may go

    def test_a_model_that_counts_its_own_new_lines_adds_at_one_place(self):
        lines = ["a", "", "# T", "b", "c"]
        add = lambda *numbers: base_update.apply(lines, [("ADD AFTER", n, f"new{n}") for n in numbers])
        self.assertEqual(add(1, 2, 3)[0], "a\nnew1\nnew2\nnew3\n\n# T\nb\nc")
        self.assertEqual(add(4, 5)[0], "a\n\n# T\nb\nnew4\nc\nnew5")
        self.assertEqual(add(2)[0], "a\n\nnew2\n\n# T\nb\nc")

    def test_a_line_the_change_does_not_touch_is_not_lost(self):
        lines = ["# Page", "", "- `page()` loads `one.js` and `two.js`", "# End"]
        words = {"page", "one", "two", "other"}
        def losses(removed, *operations):
            done = base_update.apply(lines, list(operations))[1]
            return list(base_update.losses(lines, done, words, removed).values())
        self.assertIn("ADD AFTER 3", losses(set(), ("REPLACE", 3, "`other()`"))[0])
        self.assertEqual(losses(set(), ("REPLACE", 3, "`page()` loads `two.js`")), [])
        self.assertEqual(losses({"page", "one", "two"}, ("REPLACE", 3, "`other()`")), [])
        self.assertEqual(losses(set(), ("DELETE", 3, ""), ("ADD AFTER", 3, "`one.js`, `two.js`")), [])
        self.assertIn("heading", losses(set(), ("DELETE", 1, ""))[0])
        good = ("ADD AFTER", 3, "`other()`")
        self.assertEqual(base_update.without_losses(lines, [("REPLACE", 3, "`other()`"), good], words, set()),
                         [good])
        self.assertEqual(base_update.removed_words("=== old.php deleted ===\n--a();\n-gone();\n kept();"),
                         {"old", "php", "deleted", "gone"})

    def test_a_line_may_not_keep_a_name_the_change_removed(self):
        none = lambda line: []
        check = base_update.check
        self.assertEqual(check([], "- `old()` and `kept()`", {"old", "kept"}, {"kept"}, none)[0][:15],
                         "this line still")
        self.assertEqual(check([], "- `never()`", {"old"}, {"kept"}, none), [])     # wrong before too
        done = [{"op": "replace", "line": 1, "old": "- `never()`", "new": "- `never()` `kept`"}]
        self.assertEqual(check(done, "- `never()` `kept`", {"old"}, {"kept"}, none), [])

    def test_difference_names_the_function_and_the_renamed_file(self):
        old = {"a.php": "<?php\nfunction f() {\n" + "  x();\n" * 9 + "  y();\n}\n", "b.php": "same", "c.css": "#a {}"}
        new = {"a.php": old["a.php"].replace("y()", "z()"), "d.php": "same", "c.css": "#b {}"}
        paths = base_update.changed(old, new)
        self.assertEqual(paths, ["a.php", "d.php", "c.css", "b.php"])
        diff = base_update.difference(old, new, paths)
        self.assertIn("b.php renamed to d.php", diff)
        self.assertIn("@@ in: function f() {", diff)
        self.assertIn("-#a {}\n+#b {}", diff)


if __name__ == "__main__":
    unittest.main()
