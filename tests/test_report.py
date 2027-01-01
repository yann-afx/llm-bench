"""Report aggregation (benchlib/report.py): trap tasks of every base, results set
aside in "_" folders, duplicate configuration/task/run/seed keys. No model, no network."""
import json
import tempfile
import unittest
from pathlib import Path

from benchlib import report


def write_task(base: Path, family: str, task_id: str, trap: str | None = None) -> None:
    folder = base / "tasks" / family
    folder.mkdir(parents=True, exist_ok=True)
    text = f'id = "{task_id}"\n'
    if trap:
        text += f'trap = "{trap}"\n'
    (folder / f"{task_id}.toml").write_text(text)


def write_results(root: Path, folder: str, name: str, records: list[dict]) -> None:
    d = root / folder
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text("".join(json.dumps(r) + "\n" for r in records))


def record(task: str, run: int = 0, seed: int = 1, model: str = "m") -> dict:
    return {"family": "f", "task": task, "model": model, "run": run, "seed": seed,
            "passed": True, "first_pass": True, "attempts": 1, "clean_edit": None,
            "gen_tps": [], "prefill_tps": [], "wall_s": 1.0, "attempt_log": []}


class Traps(unittest.TestCase):
    def test_traps_of_bench_and_private_terrain(self):
        with tempfile.TemporaryDirectory() as tmp:
            bench = Path(tmp) / "bench"
            terrain = Path(tmp) / "terrains" / "t"
            write_task(bench, "public", "t-public", "reason public")
            write_task(terrain, "prive", "t-prive", "raison privee")
            write_task(terrain, "prive", "t-sans-piege")
            ids = report.traps([bench, terrain])
            self.assertEqual(ids, {"t-public": "reason public", "t-prive": "raison privee"})

    def test_no_trap_anywhere(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            write_task(base, "f", "t1")
            self.assertEqual(report.traps([base]), {})


class LoadRecords(unittest.TestCase):
    def test_underscore_folders_excluded_and_provenance_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_results(root, "model-a", "run1.jsonl", [record("t1")])
            write_results(root, "_ecartes", "old.jsonl", [record("t1")])
            write_results(root, "autre-outil", "x.jsonl", [{"foo": 1}])   # autre format
            records = report.load_records(root)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["_file"], "model-a/run1.jsonl")

    def test_other_tool_summaries_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_results(root, "watch", "rapport.jsonl", [{"change": "x"}])
            self.assertEqual(report.load_records(root), [])


class Duplicates(unittest.TestCase):
    def test_same_day_two_files_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_results(root, "m", "20261213-060543.jsonl", [record("t1", run=0, seed=1)])
            write_results(root, "m", "20261213-072229.jsonl", [record("t1", run=0, seed=1)])
            write_results(root, "m", "20261214-060543.jsonl", [record("t1", run=0, seed=1)])  # autre jour
            write_results(root, "m", "20261213-080000.jsonl", [record("t1", run=1, seed=1)])  # run différent
            write_results(root, "m", "20261213-090000.jsonl", [record("t1", run=0, seed=2)])  # graine différente
            dup = report.duplicates(report.load_records(root))
            self.assertEqual(len(dup), 1)
            self.assertIn("t1", dup[0])
            self.assertIn("run 0", dup[0])
            self.assertIn("20261213", dup[0])

    def test_repeated_campaigns_on_different_days_are_normal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_results(root, "m", "20261213-060543.jsonl", [record("t1")])
            write_results(root, "m", "20261214-060543.jsonl", [record("t1")])
            write_results(root, "m", "20261215-060543.jsonl", [record("t1")])
            self.assertEqual(report.duplicates(report.load_records(root)), [])

    def test_distinct_keys_same_day_are_not_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_results(root, "m", "20261213-060543.jsonl", [record("t1", run=0, seed=1),
                                                               record("t2", run=0, seed=1)])
            self.assertEqual(report.duplicates(report.load_records(root)), [])

    def test_warning_appears_in_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_results(root, "m", "20261213-060543.jsonl", [record("t1")])
            write_results(root, "m", "20261213-072229.jsonl", [record("t1")])
            text = report.build(report.load_records(root), markdown=False)
            self.assertIn("counted twice", text)


if __name__ == "__main__":
    unittest.main()
