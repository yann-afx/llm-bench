"""Facts added to a failed attempt (benchlib/facts.py)."""
import tempfile
import unittest
from pathlib import Path

from benchlib import facts, projecttools


class Facts(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        (root / "lang.php").write_text("<?php\nclass Language {\n    function name() {}\n}\n")
        (root / "index.php").write_text("<?php\nrequire_once 'lang.php';\n")
        (root / "alone.php").write_text("<?php\nfunction helper() {}\n")
        self.tools = projecttools.ProjectTools(root, ["alone.php", "index.php", "lang.php"])

    def tearDown(self):
        self.dir.cleanup()

    def about(self, message: str) -> str:
        return "\n".join(facts.definitions([f"PHP Fatal error: Uncaught Error: {message}"], self.tools))

    def test_missing_class_gives_its_file_and_who_loads_it(self):
        text = self.about('Class "Language" not found in a.php on line 3')
        self.assertIn("Language is defined in lang.php, line 2.", text)
        self.assertIn("- index.php:2: require_once 'lang.php';", text)
        self.assertIn("Nothing is not defined anywhere", self.about('Class "Nothing" not found'))

    def test_missing_method_and_function(self):
        self.assertIn("Language has no method title. Its methods: name (line 3)",
                      self.about("Call to undefined method Language::title()"))
        text = self.about("Call to undefined function helper()")
        self.assertIn("helper is defined in alone.php, line 2. No file loads it", text)

    def test_excerpts_show_each_place_once(self):
        error = "PHP Fatal error: x in a.php on line 7"
        out = facts.excerpts([error, error, "y in gone.php on line 1"],
                             lambda p: "\n".join(f"l{i}" for i in range(1, 21)) if p == "a.php" else None)
        self.assertEqual(len(out), 1)
        self.assertIn("> 7: l7", out[0])
        self.assertIn("  2: l2\n", out[0])
        self.assertNotIn("l13", out[0])

    def test_cards_once_per_task_and_total_size(self):
        given: set[str] = set()
        card = lambda p: "no such card: b" if p == "b" else f"card {p}"
        self.assertEqual(facts.cards(["a", "b", "a"], card, given), ["card a"])
        self.assertEqual(facts.cards(["a"], card, given), [])
        self.assertEqual(facts.text([]), "")
        self.assertNotIn("z", facts.text(["a", "z" * (facts.MAX_CHARS + 1)]))


if __name__ == "__main__":
    unittest.main()
