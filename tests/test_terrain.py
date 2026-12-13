"""Private terrains (terrains/NAME): scaffold, task loading, selftest."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from benchlib import runner, terrain


class PrivateTerrain(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.terrains = self.tmp / "terrains"
        self.project = self.tmp / "project"
        (self.project / ".git").mkdir(parents=True)
        (self.project / ".git" / "HEAD").write_text("ref: x\n")
        (self.project / "src").mkdir()
        (self.project / "src" / "price.py").write_text("def price(x):\n    return x\n")
        (self.project / "node_modules").mkdir()
        patches = [mock.patch.object(runner, "TERRAINS", self.terrains),
                   mock.patch.object(terrain, "TERRAINS", self.terrains)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_scaffold(self):
        dest = terrain.new("demo", self.project, ["node_modules"])
        app = dest / "fixtures" / "demo" / "app"
        self.assertTrue((app / "src" / "price.py").exists())
        self.assertFalse((app / ".git").exists())
        self.assertFalse((app / "node_modules").exists())
        for f in ("fixtures/demo/fixture.toml", "tasks/demo/TASK.toml.example",
                  "understanding/questions-demo.toml", "README.md"):
            self.assertTrue((dest / f).exists(), f)
        self.assertEqual([t for t in runner.load_tasks() if t.base == dest], [])  # example ignored
        with self.assertRaisesRegex(ValueError, "already exists"):
            terrain.new("demo", self.project, [])
        with self.assertRaisesRegex(ValueError, "lower-case"):
            terrain.new("Bad Name", self.project, [])

    def test_task_of_a_terrain_passes_selftest(self):
        dest = terrain.new("demo", self.project, [])
        (dest / "tasks" / "demo" / "demo-vat.toml").write_text('''
id = "demo-vat"
fixture = "demo"
mode = "whole"
target = "src/price.py"
check = "checks/demo-vat.py"
prompt = "price() must add 20 % VAT."

[[gates]]
name = "behaviour"
cmd = "python3 {terrain}/checks/demo-vat.py"
feedback = false
''')
        (dest / "checks" / "demo-vat.py").write_text(
            "import sys\nsys.path.insert(0, 'src')\nfrom price import price\n"
            "sys.exit(0 if price(100) == 120 else 1)\n")
        (dest / "solutions" / "demo-vat.txt").write_text(
            "```python\ndef price(x):\n    return x * 120 // 100\n```\n")
        tasks = [t for t in runner.load_tasks() if t.id == "demo-vat"]
        self.assertEqual(len(tasks), 1)
        task = tasks[0]
        self.assertEqual((task.family, task.base), ("demo", dest))
        self.assertEqual(task.solution, dest / "solutions" / "demo-vat.txt")
        ok, message = runner.selftest_task(task)
        self.assertTrue(ok, message)
        self.assertIn(("demo", 1, dest), terrain.terrains())

    def test_duplicate_id_is_refused(self):
        dest = terrain.new("demo", self.project, [])
        builtin = runner.load_tasks()[0]
        (dest / "tasks" / "demo" / "dup.toml").write_text(
            f'id = "{builtin.id}"\nfixture = "demo"\nmode = "whole"\ntarget = "a"\nprompt = "x"\n')
        with self.assertRaisesRegex(ValueError, "already used"):
            runner.load_tasks()


if __name__ == "__main__":
    unittest.main()
