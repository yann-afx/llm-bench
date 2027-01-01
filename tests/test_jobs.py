"""The dashboard queue (benchlib/jobs.py): order, positions, submissions, batches, persistence.
GPU commands never start here (gpu_ready is false), so no process is launched."""
import json
import tempfile
import unittest
from pathlib import Path

from benchlib import jobs
from benchlib.jobs import STOPPED, WAITING, FAILED, Jobs


def cmd(name: str) -> str:
    return f"./bench.py run --model {name}"


class Queue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.q = Jobs(self.folder, gpu_ready=lambda: False)

    def tearDown(self):
        self.tmp.cleanup()

    def order(self, q=None) -> list[str]:
        return [t.command.split()[-1] for t in (q or self.q).items if t.state == WAITING]

    def test_gpu_commands_wait_in_order(self):
        for n in "abc":
            self.q.add(cmd(n))
        self.assertEqual(self.order(), ["a", "b", "c"])
        self.assertTrue(all(t.gpu for t in self.q.items))

    def test_insert_at_position(self):
        for n in "abc":
            self.q.add(cmd(n))
        self.q.add(cmd("X"), position=1)
        self.q.add(cmd("Y"), position=3)
        self.q.add(cmd("Z"), position=99)
        self.assertEqual(self.order(), ["X", "a", "Y", "b", "c", "Z"])

    def test_submission_with_position_keeps_its_internal_order(self):
        for n in "abc":
            self.q.add(cmd(n))
        inbox = self.folder / "requests"
        inbox.mkdir()
        (inbox / "d1.pos2.cmd").write_text(f"id1\t{cmd('P')}\nid2\t{cmd('Q')}\n")
        (inbox / "d2.cmd").write_text(f"id3\t{cmd('R')}\n")
        first_items = self.q.poll_requests()
        self.assertEqual([t.id for t in first_items], ["id1", "id3"])
        self.assertEqual(self.order(), ["a", "P", "Q", "b", "c", "R"])
        self.assertEqual(list(inbox.glob("*.cmd")), [])
        p, q = (t for t in self.q.items if t.id in ("id1", "id2"))
        self.assertIs(q.after, p)
        self.assertEqual(p.batch_id, q.batch_id)

    def test_gpu_flag_of_a_submission(self):
        inbox = self.folder / "requests"
        inbox.mkdir()
        (inbox / "d.cmd").write_text("g1\t./bench.py selftest\tgpu\nn1\tls\n")
        self.q.poll_requests()
        g, n = (next(t for t in self.q.items if t.id == i) for i in ("g1", "n1"))
        self.assertEqual(g.command, "./bench.py selftest")
        self.assertTrue(g.gpu)
        self.assertEqual(g.state, WAITING)          # waits for the GPU, never starts here
        self.assertFalse(n.gpu)
        again = Jobs(self.folder, gpu_ready=lambda: False)   # kept across sessions
        self.assertTrue(next(t for t in again.items if t.id == "g1").gpu)

    def test_cancel_order_removes_waiting_job_and_rest_of_its_batch(self):
        inbox = self.folder / "requests"
        inbox.mkdir()
        (inbox / "d.cmd").write_text(f"a1\t{cmd('a')}\na2\t{cmd('b')}\n")
        self.q.add(cmd("c"), tid="c1")
        self.q.poll_requests()
        (inbox / "x.cancel").write_text("a1\nunknown\n")
        self.q.poll_requests()
        self.q.advance_queue()
        states = {t.id: t.state for t in self.q.items}
        self.assertEqual((states["a1"], states["a2"], states["c1"]), (STOPPED, STOPPED, WAITING))
        self.assertEqual(list(inbox.iterdir()), [])
        self.assertNotIn("a1", (self.folder / "queue.json").read_text())

    def test_capabilities_announced(self):
        c = json.loads((self.folder / "capabilities.json").read_text())
        self.assertEqual(set(c["capabilities"]), {"position", "gpu", "orders"})

    def test_submissions_read_in_natural_order(self):
        inbox = self.folder / "requests"
        inbox.mkdir()
        for k in (10, 9, 2):
            (inbox / f"x-c{k}.cmd").write_text(f"c{k}\t{cmd(f'm{k}')}\n")
        self.q.poll_requests()
        self.assertEqual(self.order(), ["m2", "m9", "m10"])

    def test_failed_command_cancels_the_rest_of_its_batch(self):
        batch = self.q.add_batch([cmd("a"), cmd("b"), cmd("c")])
        batch[0].state = FAILED
        self.q.advance_queue()
        self.assertEqual([t.state for t in batch[1:]], [STOPPED, STOPPED])

    def test_queue_survives_a_restart(self):
        self.q.add(cmd("a"))
        self.q.add_batch([cmd("b"), cmd("c")])
        self.q.add(cmd("d"), position=1)
        saved = json.loads((self.folder / "queue.json").read_text())
        self.assertEqual([e["command"].split()[-1] for e in saved], ["d", "a", "b", "c"])
        again = Jobs(self.folder, gpu_ready=lambda: False)
        self.assertEqual(self.order(again), ["d", "a", "b", "c"])
        b, c = again.items[2], again.items[3]
        self.assertIs(c.after, b)

    def test_gpu_detection(self):
        self.assertTrue(jobs.USES_GPU.search("./understanding/evaluate.py --model x"))
        self.assertTrue(jobs.uses_gpu("./bench.py run --profile smoke"))
        self.assertFalse(jobs.USES_GPU.search("./bench.py report"))


class Extensions(unittest.TestCase):
    """Local extensions (benchlib/extensions.py): GPU patterns and resume rules."""

    def setUp(self):
        from benchlib import extensions
        self.ext = extensions
        self.before = (list(extensions.GPU), list(extensions.RESUMES))

    def tearDown(self):
        self.ext.GPU[:], self.ext.RESUMES[:] = self.before

    def test_gpu_pattern(self):
        self.assertFalse(jobs.uses_gpu("./mytool.py --fast"))
        self.ext.GPU.append(r"mytool\.py")
        self.assertTrue(jobs.uses_gpu("./mytool.py --fast"))

    def test_resume_rule(self):
        t = jobs.Job("x-1", "./mytool.py", gpu=False)
        t.state = jobs.STOPPED
        self.ext.RESUMES.append(lambda t: "./mytool.py --next" if "mytool" in t.command else None)
        self.assertEqual(jobs.resume_command(t), "./mytool.py --next")



class ProgressPersisted(unittest.TestCase):
    """An advance event must reach infos.json while the job runs: tools/status.py reads it there."""

    def job(self, folder: str) -> jobs.Job:
        return jobs.Job(id="x", command="./tool.py", gpu=False, log=Path(folder) / "x.log")

    def infos(self, folder: str) -> dict:
        return json.loads((Path(folder) / "x.infos.json").read_text())

    def test_advance_persists_done(self):
        with tempfile.TemporaryDirectory() as d:
            t = self.job(d)
            jobs.apply(t, {"t": "start", "total": 10, "unit": "couples", "model": "m"})
            self.assertEqual(self.infos(d)["done"], 0)
            jobs.apply(t, {"t": "advance", "done": 3})
            info = self.infos(d)
            self.assertEqual((info["done"], info["total"], info["unit"], info["model"]),
                             (3, 10, "couples", "m"))
            jobs.apply(t, {"t": "advance", "done": 7})
            self.assertEqual(self.infos(d)["done"], 7)

    def test_advance_without_start_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            jobs.apply(self.job(d), {"t": "advance", "done": 3})
            self.assertFalse((Path(d) / "x.infos.json").exists())

    def test_a_new_start_resets_done(self):
        with tempfile.TemporaryDirectory() as d:
            t = self.job(d)
            jobs.apply(t, {"t": "start", "total": 10, "unit": "couples"})
            jobs.apply(t, {"t": "advance", "done": 10})
            jobs.apply(t, {"t": "start", "total": 9, "unit": "emails"})
            info = self.infos(d)
            self.assertEqual((info["done"], info["total"], info["unit"]), (0, 9, "emails"))


class OutputSentWhole(unittest.TestCase):
    """A tool that sends a text after the call: the dashboard must not invent a speed."""

    def job(self, folder: str, *events) -> jobs.Job:
        t = jobs.Job(id="x", command="./tool.py", gpu=False, log=Path(folder) / "x.log")
        for e in events:
            jobs.apply(t, e)
        return t

    def pieces(self):
        return [{"t": "stream", "kind": "answer", "text": "abc "}] * 3

    def test_text_in_one_go_has_no_speed(self):
        with tempfile.TemporaryDirectory() as d:
            t = self.job(d, {"t": "call", "title": "a"}, *self.pieces())
            self.assertIsNone(t.stream.speed())
            self.assertNotIn("tok/s", t.stream.header())

    def test_live_text_keeps_its_speed(self):
        with tempfile.TemporaryDirectory() as d:
            t = self.job(d, {"t": "call", "title": "a"}, *self.pieces())
            t.stream.first, t.stream.last, t.stream.n = 10.0, 12.0, 101
            self.assertEqual(t.stream.speed(), 50)

    def test_figures_of_the_tool_shown_and_read_back(self):
        with tempfile.TemporaryDirectory() as d:
            t = self.job(d, {"t": "call", "title": "a", "tokens": 400, "seconds": 8}, *self.pieces(),
                         {"t": "call", "title": "b", "tokens": 0}, *self.pieces())
            jobs.finish_call(t)
            again = jobs.Job(id="x", command="./tool.py", gpu=False, log=t.log)
            jobs.load_calls(again)
            for calls in (t.calls, again.calls):
                self.assertEqual(calls[0].speed(), 50)
                self.assertIn("400", calls[0].header())
                self.assertEqual(calls[1].header(), "b")


if __name__ == "__main__":
    unittest.main()
