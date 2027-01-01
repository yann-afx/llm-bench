"""Checks run in the sandbox, and what the model is told about them (benchlib/gates.py)."""
import tempfile
import unittest
from pathlib import Path

from benchlib import gates


class RunGates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.tmp.name) / "work"
        self.cwd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_stops_at_first_failure(self):
        res = gates.run_gates([{"name": "a", "cmd": "true"},
                               {"name": "b", "cmd": "echo broken; false"},
                               {"name": "c", "cmd": "true"}], self.cwd, {})
        self.assertEqual([(r.name, r.status) for r in res], [("a", "pass"), ("b", "fail")])
        self.assertEqual(res[1].output, "broken")
        self.assertFalse(gates.all_pass(res))

    def test_missing_binary_is_skipped_and_does_not_pass(self):
        res = gates.run_gates([{"name": "a", "cmd": "false", "requires": ["no-such-binary-xyz"]}],
                              self.cwd, {})
        self.assertEqual(res[0].status, "skipped")
        self.assertFalse(gates.all_pass(res))

    def test_empty_gate_list_does_not_pass(self):
        self.assertFalse(gates.all_pass([]))

    def test_substitutions_are_shell_quoted(self):
        res = gates.run_gates([{"name": "a", "cmd": "test {target} = 'a b.php'"}],
                              self.cwd, {"target": "a b.php"})
        self.assertEqual(res[0].status, "pass")

    def test_sandbox_tmpdir(self):
        res = gates.run_gates([{"name": "a", "cmd": 'echo "$TMPDIR"; false'}], self.cwd, {})
        self.assertEqual(res[0].output, str(self.cwd.parent / "tmp"))


class Feedback(unittest.TestCase):
    def test_hidden_check_reveals_only_its_failure(self):
        res = [gates.GateResult("syntax", "pass", ""),
               gates.GateResult("behaviour", "fail", "assert total(2) === 4 failed", feedback=False)]
        text = gates.feedback_text(res)
        self.assertNotIn("assert", text)
        self.assertIn("[behaviour] The expected behaviour is not met.", text)

    def test_hidden_check_gives_symptoms_without_the_test(self):
        out = ("FAIL: admin can open the version\nFAIL: no PHP fatal error: PHP Fatal error:  boom in "
               "/home/u/.sandbox/x-1/work/a.php:3\nFAIL: page loads in /home/u/bench/checks/secret.php\n"
               "$client->get('version', 12)\nFAIL: admin can open the version\n")
        self.assertEqual(gates.symptoms(out), ["admin can open the version", "page loads in (test script)"])
        text = gates.feedback_text([gates.GateResult("behaviour", "fail", out, feedback=False)])
        self.assertIn("do not work:\n- admin can open the version\n", text)
        self.assertIn("- PHP Fatal error: boom in a.php on line 3", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("$client", text)

    def test_visible_check_gives_its_output(self):
        res = [gates.GateResult("php-lint", "fail", "Parse error on line 3")]
        self.assertEqual(gates.feedback_text(res), "[php-lint]\nParse error on line 3")

    def test_fatal_php_errors_without_test_paths(self):
        out = ("PHP Fatal error:  Uncaught Error: Call to undefined function foo() in "
               "/home/u/bench/.sandbox/legacy-x/work/src/Cart.php:12\n"
               "PHP Fatal error:  boom in /home/u/bench/checks/legacy-total.php on line 4\n")
        self.assertEqual(gates.php_errors(out), [
            "PHP Fatal error: Uncaught Error: Call to undefined function foo() in src/Cart.php on line 12",
            "PHP Fatal error: boom",
        ])
        res = [gates.GateResult("behaviour", "fail", out, feedback=False)]
        text = gates.feedback_text(res)
        self.assertIn("- PHP Fatal error: boom", text)
        self.assertNotIn("checks/", text)


if __name__ == "__main__":
    unittest.main()
