"""Replay real model answers (tests/golden/answers.jsonl, built by build_golden.py)
through the edit and check pipeline: every answer must get the verdict the bench gave it
when it was recorded. This is what keeps scores stable while the code is refactored.

Slow (one sandbox and the real checks per answer, about two minutes); skip it with
BENCH_FAST_TESTS=1."""
import json
import os
import shutil
import unittest
from pathlib import Path

from benchlib import gates, runner

GOLDEN = Path(__file__).resolve().parent / "golden" / "answers.jsonl"


@unittest.skipIf(os.environ.get("BENCH_FAST_TESTS") == "1", "BENCH_FAST_TESTS=1")
@unittest.skipUnless(shutil.which("php") and shutil.which("node"), "php and node are needed")
class Golden(unittest.TestCase):
    def test_recorded_answers_keep_their_verdict(self):
        answers = [json.loads(l) for l in GOLDEN.read_text().splitlines()]
        tasks = {t.id: t for t in runner.load_tasks()}
        for i, a in enumerate(answers):
            with self.subTest(n=i, task=a["task"], outcome=a["outcome"], source=a["source"]):
                task = tasks[a["task"]]
                sandbox = runner.make_task_sandbox(task)
                try:
                    target = sandbox / task.target
                    original = target.read_text() if target.exists() else None
                    edit = runner.apply_answer(task, sandbox, original, a["answer"])
                    self.assertEqual(edit.error, a["edit_error"])
                    if task.mode == "blocks":
                        self.assertEqual((edit.blocks, edit.exact, edit.fuzzy),
                                         (a["blocks"], a["exact"], a["fuzzy"]))
                    if edit.content is None:
                        continue
                    results = gates.run_gates(task.gates, sandbox, runner.subst_for(task))
                    self.assertEqual({r.name: r.status for r in results}, a["gates"])
                finally:
                    runner.drop_sandbox(sandbox)


if __name__ == "__main__":
    unittest.main()
