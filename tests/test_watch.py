"""Tool watch (benchlib/watch.py): sources, changes, seen, report. No network: the
fetch function is replaced by canned answers."""
import io
from datetime import datetime
import tempfile
import unittest
import urllib.error
from pathlib import Path

from benchlib import watch

LIST = """
[defaults]
interval_hours = 12
trial_profile = "essai"

[item.engine]
source = "github"
repo = "o/engine"
status = "adopted"
version = "v1"
llama_swap = ["model-a"]

[item.notags]
source = "github"
repo = "o/notags"

[item.bare]
source = "github"
repo = "o/bare"

[item.pinned]
source = "hf"
repo = "o/pinned"
version = "abcdef12"

[item.cli]
source = "npm"
package = "@s/cli"
status = "dropped"
reason = "no PHP"
revisit_if = ["PHP support"]

[item.lib]
source = "pypi"
package = "lib"

[item.weights]
source = "hf"
repo = "o/weights"

[item.quants]
source = "hf-author"
author = "q"
match = "GGUF"
"""


def write(text: str) -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "watch.toml").write_text(text)
    return d / "watch.toml"


class Fake:
    """Answers by URL prefix; values may be changed between two checks."""

    def __init__(self):
        self.release = {"tag_name": "v2", "published_at": "2026-12-10T00:00:00Z",
                        "html_url": "https://g/r", "body": "Faster MoE."}
        self.npm = "0.2.0"
        self.pypi = "1.0"
        self.sha = "abcdef1234567890"
        self.models = [{"id": "q/A-GGUF", "createdAt": "2026-12-11"}, {"id": "q/B-fp16"}]
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append(url)
        if "o/notags/releases" in url:
            raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO())
        if "o/notags/tags" in url:
            return [{"name": "t9"}]
        if "o/bare/releases" in url:
            raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO())
        if "o/bare/tags" in url:
            return []
        if "o/bare/commits" in url:
            return [{"sha": "0123456789abcdef", "commit": {"message": "Fix",
                                                           "committer": {"date": "2026-12-01T0"}}}]
        if "releases/latest" in url:
            return self.release
        if "registry.npmjs.org" in url:
            return {"dist-tags": {"latest": self.npm}, "time": {self.npm: "2026-12-11T1"}}
        if "pypi.org" in url:
            return {"info": {"version": self.pypi}, "releases": {}}
        if "/api/models/" in url:
            return {"sha": self.sha, "lastModified": "2026-12-12T00"}
        if "/api/models?" in url:
            return self.models
        raise AssertionError(url)


class TestWatch(unittest.TestCase):
    def setUp(self):
        self.data = watch.load(write(LIST))
        self.state = {"checked": None, "items": {}}
        self.fake = Fake()

    def check(self):
        return watch.update(self.data, self.state, self.fake, now=lambda: "2026-12-14T10:00:00+00:00")

    def test_load_checks_items(self):
        with self.assertRaises(watch.WatchError):
            watch.load(write('[item.x]\nsource = "ftp"\n'))
        with self.assertRaises(watch.WatchError):
            watch.load(write('[item.x]\nsource = "npm"\n'))
        with self.assertRaises(watch.WatchError):
            watch.load(write('[item.x]\nsource = "npm"\npackage = "p"\nstatus = "maybe"\n'))
        self.assertTrue(watch.load(Path(tempfile.mkdtemp()) / "none.toml")["_missing"])

    def test_first_check_is_a_baseline_except_version_in_use(self):
        changes, errors = self.check()
        self.assertEqual(errors, {})
        # engine: v1 in use, v2 published -> change; the others: baseline.
        self.assertEqual([c.name for c in changes], ["engine"])
        self.assertEqual(self.state["items"]["notags"]["seen"], "t9")
        self.assertEqual(self.state["items"]["bare"]["seen"], "0123456789ab")   # last commit
        self.assertEqual(self.state["items"]["pinned"]["seen"], "abcdef12")    # prefix: same
        self.assertEqual(self.state["items"]["weights"]["seen"], "abcdef123456")
        self.assertEqual(self.state["items"]["quants"]["seen"], ["q/A-GGUF"])   # match

    def test_changes_until_seen(self):
        self.check()
        self.fake.npm = "0.3.0"
        self.fake.models.insert(0, {"id": "q/C-GGUF", "createdAt": "2026-12-14"})
        changes, _ = self.check()
        self.assertEqual(sorted(c.name for c in changes), ["cli", "engine", "quants"])
        quants = next(c for c in changes if c.name == "quants")
        self.assertEqual(quants.new_names, ["q/C-GGUF"])
        self.assertEqual(sorted(watch.pending(self.data, self.state)), ["cli", "engine", "quants"])
        self.assertEqual(watch.mark_seen(self.state, ["cli", "quants"]), ["cli", "quants"])
        changes, _ = self.check()
        self.assertEqual([c.name for c in changes], ["engine"])
        watch.mark_seen(self.state, None)
        self.assertEqual(self.check()[0], [])

    def test_errors_do_not_stop_the_check(self):
        def broken(url, headers):
            if "pypi" in url:
                raise urllib.error.URLError("down")
            return self.fake(url, headers)
        changes, errors = watch.update(self.data, self.state, broken)
        self.assertEqual(list(errors), ["lib"])
        self.assertIn("error", self.state["items"]["lib"])
        self.assertEqual([c.name for c in changes], ["engine"])

    def test_report_proposes_trials_and_conditions(self):
        self.check()
        self.fake.npm = "0.3.0"
        changes, errors = self.check()
        text = watch.report(self.data, changes, {"lib": "down"}, "2026-12-14")
        self.assertIn('tools/submit.py "./bench.py run --profile essai --model model-a"', text)
        self.assertIn("PHP support", text)
        self.assertIn("no PHP", text)
        self.assertIn("Faster MoE.", text)
        self.assertIn("- lib: down", text)

    def test_same(self):
        self.assertTrue(watch.same("abcdef123456", "abcdef12"))
        self.assertFalse(watch.same("abcdef123456", "abcdef99"))
        self.assertFalse(watch.same("v0.2.30", "v0.2.3"))     # not hashes: exact only
        self.assertFalse(watch.same("v1", None))

    def test_due(self):
        self.assertTrue(watch.due(self.data, self.state))
        self.state["checked"] = "2026-12-14T10:00:00+00:00"
        t = datetime.fromisoformat(self.state["checked"]).timestamp()
        self.assertFalse(watch.due(self.data, self.state, now=t + 11 * 3600))
        self.assertTrue(watch.due(self.data, self.state, now=t + 12 * 3600))

    def test_state_and_report_files(self):
        folder = Path(tempfile.mkdtemp())
        changes, errors = self.check()
        watch.save_state(self.state, folder)
        self.assertEqual(watch.load_state(folder)["checked"], self.state["checked"])
        path = watch.write_report("x", changes, errors, self.state["checked"], folder)
        self.assertEqual(path.name, "20261214100000.md")
        self.assertTrue(path.with_suffix(".json").exists())

    def test_example_file_is_valid(self):
        data = watch.load(watch.EXAMPLE_FILE)
        self.assertGreater(len(data["item"]), 3)


if __name__ == "__main__":
    unittest.main()
