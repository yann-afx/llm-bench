"""tools/batch-summary.py: summary of dashboard jobs from their logs and results files."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("batch_summary", ROOT_DIR / "tools" / "batch-summary.py")
bl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bl)


class Summary(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        p = mock.patch.object(bl, "ROOT_DIR", self.tmp)
        p.start()
        self.addCleanup(p.stop)
        res = self.tmp / "results" / "m1" / "x.jsonl"
        res.parent.mkdir(parents=True)
        res.write_text("\n".join(json.dumps(d) for d in [
            {"task": "a", "passed": True, "first_pass": True, "wall_s": 10,
             "completion_tokens": 100, "gen_tps": [50.0], "prefill_tps": [900.0]},
            {"task": "b", "passed": False, "first_pass": False, "failure": "truncated",
             "wall_s": 30, "completion_tokens": 300, "gen_tps": [40.0, 30.0],
             "prefill_tps": [800.0]},
        ]) + "\n")
        self.log = self.tmp / "j1.log"
        self.log.write_text("$ ./bench.py run --model m1 --runs 1  # --model: note\n"
                                "results in results/m1/x.jsonl\n"
                                "# exit code 0, done, duration 60.0 s\n")

    def test_job_and_measures(self):
        t = bl.read_job(self.log)
        self.assertEqual((t["tool"], t["model"], t["state"], t["duration_s"]),
                         ("bench", "m1", "done", 60.0))
        m = t["measure"]
        self.assertEqual((m["n"], m["passed"], m["first_try"]), (2, 1, 1))
        self.assertEqual(m["failures"], {"truncated": 1})
        self.assertEqual(m["gen_tps"], 40.0)
        self.assertEqual(m["generated_per_wall_s"], 10.0)

    def test_not_started(self):
        t = bl.read_job(self.tmp / "absent.log")
        self.assertEqual(t["state"], "waiting")
        self.assertIsNone(t["results"])


if __name__ == "__main__":
    unittest.main()
