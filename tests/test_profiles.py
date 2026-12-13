"""Named profiles (benchlib/profiles.py): resolution, expansion, batches."""
import argparse
import tempfile
import unittest
from pathlib import Path

from benchlib import profiles
from benchlib.jobs import USES_GPU

FILE = """
[defaults]
max_tokens = 8192
sampling = "neutral"

[profile.base]
runs = 3
families = ["php-edit", "front"]

[profile.child]
extends = "base"
runs = 1
model = "m1"
recall = true

[profile.understand]
tool = "understanding"
project = "~/p"
questions = "q.toml"
maps = ["commente"]
reading = 3

[batch.night]
steps = ["child", { profile = "base", model = "m2", runs = 2 }]
"""


def write(text: str) -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "profiles.toml").write_text(text)
    return d / "profiles.toml"


class Resolution(unittest.TestCase):
    def setUp(self):
        self.path = write(FILE)
        self.data = profiles.load(self.path)

    def test_defaults_then_extends_then_own(self):
        v = profiles.resolve(self.data, "child")
        self.assertEqual(v["max_tokens"], 8192)                 # defaults
        self.assertEqual(v["families"], ["php-edit", "front"])  # from base
        self.assertEqual(v["runs"], 1)                          # own value wins
        self.assertEqual(v["tool"], "bench")

    def test_to_argv(self):
        argv = profiles.to_argv(profiles.resolve(self.data, "child"))
        self.assertIn("--recall", argv)
        self.assertEqual(argv[argv.index("--family") + 1], "php-edit,front")
        self.assertEqual(argv[argv.index("--sampling") + 1], "neutral")

    def test_understanding_options(self):
        argv = profiles.to_argv(profiles.resolve(self.data, "understand"))
        self.assertEqual(argv[argv.index("--project") + 1], "~/p")
        self.assertEqual(argv[argv.index("--reading") + 1], "3")

    def test_unknown_profile(self):
        with self.assertRaisesRegex(profiles.ProfileError, "unknown profile 'x'"):
            profiles.resolve(self.data, "x")


class Mistakes(unittest.TestCase):
    def test_unknown_key_reported_at_load(self):
        with self.assertRaisesRegex(profiles.ProfileError, "unknown key.*famillies"):
            profiles.load(write('[profile.a]\nfamillies = ["front"]\n'))

    def test_bench_key_in_understanding_profile(self):
        with self.assertRaisesRegex(profiles.ProfileError, "retries"):
            profiles.load(write('[profile.a]\ntool = "understanding"\nretries = 1\n'))

    def test_extends_loop(self):
        with self.assertRaisesRegex(profiles.ProfileError, "loop"):
            profiles.load(write('[profile.a]\nextends = "b"\n[profile.b]\nextends = "a"\n'))

    def test_bad_toml(self):
        with self.assertRaises(profiles.ProfileError):
            profiles.load(write("[profile.a\n"))

    def test_batch_step_with_unknown_profile(self):
        with self.assertRaisesRegex(profiles.ProfileError, "unknown profile"):
            profiles.load(write('[batch.b]\nsteps = ["nope"]\n'))


class Expansion(unittest.TestCase):
    def setUp(self):
        self.path = str(write(FILE))

    def test_typed_options_win_over_the_profile(self):
        before, rest, name = profiles.expand_argv(
            ["--profile", "child", "--profiles", self.path, "--runs", "5"], profiles.BENCH)
        self.assertEqual(name, "child")
        self.assertEqual(rest, ["--runs", "5"])
        p = argparse.ArgumentParser()
        p.add_argument("--runs", type=int)
        p.add_argument("--model")
        args, _ = p.parse_known_args(before + rest)
        self.assertEqual(args.runs, 5)        # typed after the profile: wins
        self.assertEqual(args.model, "m1")    # from the profile

    def test_equals_form(self):
        before, rest, name = profiles.expand_argv(
            [f"--profiles={self.path}", "--profile=child"], profiles.BENCH)
        self.assertEqual((name, rest), ("child", []))
        self.assertIn("--model", before)

    def test_without_profile_nothing_changes(self):
        self.assertEqual(profiles.expand_argv(["--model", "m"], profiles.BENCH),
                         ([], ["--model", "m"], None))

    def test_wrong_tool(self):
        with self.assertRaisesRegex(profiles.ProfileError, "evaluate.py"):
            profiles.expand_argv(["--profile", "understand", "--profiles", self.path],
                                 profiles.BENCH)


class Batches(unittest.TestCase):
    def test_commands_go_to_the_gpu_queue(self):
        path = write(FILE)
        data = profiles.load(path)
        commands = [profiles.command(data, n, o, str(path))
                    for n, o in profiles.batch_steps(data, "night")]
        self.assertEqual(len(commands), 2)
        self.assertIn("--profile child", commands[0])
        self.assertIn("--model m2", commands[1])
        self.assertIn("--runs 2", commands[1])
        for c in commands:
            self.assertTrue(USES_GPU.search(c), c)

    def test_shipped_example_is_valid(self):
        data = profiles.load(profiles.EXAMPLE_FILE)
        for name in data["profile"]:
            profiles.to_argv(profiles.resolve(data, name))
        for name in data.get("batch", {}):
            profiles.batch_steps(data, name)


if __name__ == "__main__":
    unittest.main()
