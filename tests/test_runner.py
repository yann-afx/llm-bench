"""The generate → check → retry loop of one task, against a fake OpenAI server
(benchlib/runner.py). Uses the real public tasks and their real checks: needs php
and node, like the bench itself."""
import dataclasses
import json
import shutil
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from benchlib import client, projecttools, runner

# The module-level switch of client.py that turns streaming on.
STREAM_FLAG = "STREAM" if hasattr(client, "STREAM") else "FLUX"


class FakeServer:
    """Answers each /chat/completions call with the next scripted text and keeps the requests."""

    def __init__(self, answers: list[str]):
        self.answers = list(answers)
        self.requests: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                fake.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                text = fake.answers.pop(0)
                body = json.dumps({
                    "choices": [{"message": text if isinstance(text, dict) else {"content": text},
                                 "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                    "timings": {"prompt_per_second": 1000.0, "predicted_per_second": 50.0},
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def solution(task_id: str) -> str:
    return (runner.ROOT / "solutions" / f"{task_id}.txt").read_text()


def task(task_id: str) -> runner.Task:
    (t,) = runner.load_tasks(task_id=task_id)
    return t


@unittest.skipUnless(shutil.which("php") and shutil.which("node"), "php and node are needed")
class RunTask(unittest.TestCase):
    def setUp(self):
        self.stream = getattr(client, STREAM_FLAG)
        setattr(client, STREAM_FLAG, False)

    def tearDown(self):
        setattr(client, STREAM_FLAG, self.stream)

    def run_with(self, task_id: str, answers: list[str]) -> tuple[dict, FakeServer]:
        server = FakeServer(answers)
        try:
            record = runner.run_task(task(task_id), "fake-model", server.url, retries=2)
        finally:
            server.close()
        return record, server

    def test_blocks_solution_passes_first_time(self):
        record, server = self.run_with("legacy-total", [solution("legacy-total")])
        self.assertTrue(record["passed"])
        self.assertTrue(record["first_pass"])
        self.assertTrue(record["clean_edit"])
        self.assertEqual(record["attempts"], 1)
        self.assertEqual(record["attempt_log"][0]["pattern"], "passed")
        self.assertEqual((record["prompt_tokens"], record["completion_tokens"]), (100, 20))
        self.assertEqual(record["gen_tps"], [50.0])
        system, user = server.requests[0]["messages"]
        self.assertEqual(system["content"], runner.SYSTEM_BLOCKS)
        self.assertIn("File to change:", user["content"])

    def test_unusable_answer_then_solution(self):
        record, server = self.run_with("legacy-total", ["I would change the total.",
                                                        solution("legacy-total")])
        self.assertTrue(record["passed"])
        self.assertFalse(record["first_pass"])
        self.assertFalse(record["clean_edit"])
        self.assertEqual([l["pattern"] for l in record["attempt_log"]], ["format", "passed"])
        retry = server.requests[1]["messages"][-1]["content"]
        self.assertIn("Your answer is unusable: no SEARCH/REPLACE block found", retry)
        self.assertIn("applied to the original file", retry)

    def test_hidden_check_failure_never_leaks_the_check(self):
        record, server = self.run_with("front-js-format", ["```js\nexport const x = 1;\n```"] * 3)
        self.assertFalse(record["passed"])
        self.assertEqual(record["attempts"], 3)
        self.assertEqual(len(server.requests), 3)
        failed = record["failure"]
        self.assertTrue(failed)
        hidden = [g for g in task("front-js-format").gates if g.get("feedback") is False]
        check_text = task("front-js-format").check.read_text()
        for req in server.requests[1:]:
            feedback = req["messages"][-1]["content"]
            if any(g["name"] == failed for g in hidden):
                self.assertIn("The expected behaviour is not met.", feedback)
            for line in check_text.splitlines():
                if len(line.strip()) > 30:
                    self.assertNotIn(line.strip(), feedback)

    def test_whole_file_solution(self):
        record, server = self.run_with("front-js-format", [solution("front-js-format")])
        self.assertTrue(record["passed"])
        self.assertIsNone(record["clean_edit"])
        self.assertEqual(server.requests[0]["messages"][0]["content"], runner.SYSTEM_WHOLE)


def blind(task_id: str) -> runner.Task:
    """A public task turned into a blind one (mode files)."""
    return dataclasses.replace(task(task_id), mode="files")


@unittest.skipUnless(shutil.which("php") and shutil.which("node"), "php and node are needed")
class RunBlindTask(unittest.TestCase):
    def setUp(self):
        self.stream = getattr(client, STREAM_FLAG)
        setattr(client, STREAM_FLAG, False)
        self.t = blind("legacy-total")
        self.answer = f"{self.t.target}\n{solution('legacy-total')}"

    def tearDown(self):
        setattr(client, STREAM_FLAG, self.stream)

    def run_with(self, answers: list[str], project: str,
                 base: dict | None = None, **options) -> tuple[dict, FakeServer]:
        server = FakeServer(answers)
        try:
            record = runner.run_task(self.t, "fake-model", server.url, project=project, base=base,
                                     **{"retries": 1, **options})
        finally:
            server.close()
        return record, server

    def test_tree_view_hides_the_target_content(self):
        record, server = self.run_with([self.answer], "tree")
        self.assertTrue(record["passed"])
        self.assertTrue(record["found_target"])
        self.assertIn("project-tree", record["variant"])
        system, user = server.requests[0]["messages"]
        self.assertEqual(system["content"], runner.SYSTEM_FILES)
        self.assertIn(self.t.target, user["content"])
        self.assertNotIn("File to change:", user["content"])

    def test_answer_without_path_is_a_format_failure(self):
        record, _ = self.run_with([solution("legacy-total"), self.answer], "tree")
        self.assertEqual([l["pattern"] for l in record["attempt_log"]], ["format", "passed"])

    def test_checks_pass_but_target_untouched_does_not_count(self):
        # A blind task whose checks pass anyway (cmd true): an answer that changes
        # another file must not count as a success.
        self.t = dataclasses.replace(self.t, gates=[{"name": "g", "cmd": "true"}])
        answer = "autre.php\n```php\n<?php echo 1;\n```"
        record, server = self.run_with([answer, answer], "tree")
        self.assertFalse(record["passed"])
        self.assertEqual(record["failure"], "target")
        self.assertIn("did not change the target", server.requests[1]["messages"][-1]["content"])

    def test_tools_then_answer(self):
        call = f"Let me look.\n```tool\nread_file {self.t.target}\n```"
        record, server = self.run_with([call, self.answer], "tools")
        self.assertTrue(record["passed"])
        self.assertEqual(record["attempts"], 1)
        self.assertEqual([c["tool"] for c in record["tool_calls"]], ["read_file"])
        self.assertTrue(record["read_target"])
        output = server.requests[1]["messages"][-1]["content"]
        self.assertIn(f"{self.t.target}, lines 1-", output)
        self.assertIn(f"({runner.MAX_TOOL_CALLS - 1} tool call(s) left)", output)
        self.assertNotIn(self.t.target, server.requests[0]["messages"][1]["content"])

    def test_knowledge_base_in_the_prompt_and_by_card(self):
        base = {"files": {self.t.target: {"sha": "old", "summary": "Computes a total.",
                                          "points": ["- rounds late"]}},
                "topics": {name: {"text": f"About {name}.", "list": "old", "sources": {}}
                           for name in ("architecture", "data")}}
        calls = [f"```tool\nread_card {name}\n```" for name in ("data", self.t.target, "nothing")]
        record, server = self.run_with([*calls, self.answer], "tools", base)
        self.assertTrue(record["passed"])
        self.assertIn("project-base", record["variant"])
        system, user = (m["content"] for m in server.requests[0]["messages"])
        self.assertIn("read_card NAME", system)
        self.assertIn("(architecture, data)", system)
        self.assertIn("About architecture.", user)
        self.assertIn(f"## {self.t.target} (OUT OF DATE)\nComputes a total.", user)
        self.assertNotIn("About data.", user)
        self.assertTrue(user.rstrip().endswith(self.t.prompt.rstrip()))
        outputs = [r["messages"][-1]["content"] for r in server.requests[1:4]]
        self.assertIn("About data.", outputs[0])
        self.assertIn("- rounds late", outputs[1])
        self.assertIn("no such card: nothing", outputs[2])

        # Without a base, neither the tool nor its help.
        record, server = self.run_with([calls[0], self.answer], "tools")
        self.assertNotIn("read_card", server.requests[0]["messages"][0]["content"])
        self.assertIn("unknown tool", server.requests[1]["messages"][-1]["content"])

    def test_old_outputs_are_shortened_only_when_the_context_fills(self):
        class Tools:
            def run(self, call):
                return "x" * 6000
        for limit, shortened in ((50000, 0), (20000, 2)):
            explorer = runner._Explorer.__new__(runner._Explorer)
            explorer.tools, explorer.target, explorer.outputs = Tools(), "a.php", []
            explorer.record = {"tool_calls": [], "read_target": False}
            messages = [{"role": "system", "content": "s"}]
            with mock.patch.object(runner, "TOOL_CONTEXT", limit):
                for _ in range(6):
                    explorer.answer(messages, "call", projecttools.Call("read_file", ["a.php"]), 1)
            cut = [m for m in messages if m["content"].endswith("[... older output shortened ...]")]
            self.assertEqual(len(cut), shortened)

    def test_only_the_end_of_a_looping_turn_is_kept(self):
        call = f"```tool\nread_file {self.t.target}\n```\n"
        short, loop = "Let me look.\n" + call, call * 1000
        record, server = self.run_with([short, loop, self.answer], "tools")
        self.assertTrue(record["passed"])
        self.assertEqual(len(record["tool_calls"]), 2)
        sent = [m["content"] for m in server.requests[2]["messages"] if m["role"] == "assistant"]
        self.assertEqual(sent[0], short.strip())
        self.assertLess(len(sent[1]), runner.TOOL_TURN_KEPT + 100)
        self.assertTrue(sent[1].startswith("[... beginning of this turn removed ...]"))
        self.assertTrue(sent[1].endswith(call.strip()))

    def test_tool_budget_is_enforced(self):
        call = "```tool\nlist_files\n```"
        old = runner.MAX_TOOL_CALLS
        runner.MAX_TOOL_CALLS = 1
        try:
            record, server = self.run_with([call, call, call, self.answer], "tools")
        finally:
            runner.MAX_TOOL_CALLS = old
        self.assertEqual(len(record["tool_calls"]), 1)
        self.assertIn("No tool calls left", server.requests[2]["messages"][-1]["content"])
        # The third call is taken as the answer: unusable, then the retry passes.
        self.assertEqual([l["pattern"] for l in record["attempt_log"]], ["format", "passed"])


    def test_retry_help_gives_calls_and_names_a_repeated_answer(self):
        read = f"```tool\nread_file {self.t.target}\n```"
        source = (self.t.fixture.path / self.t.target).read_text()
        wrong = f"{self.t.target}\n```php\n<?php\n// wrong version\n```"
        for help_on in (True, False):
            with self.subTest(help_on=help_on), mock.patch.object(runner, "MAX_TOOL_CALLS", 1):
                answers = [read, wrong, wrong, read, self.answer] if help_on else [read, wrong, wrong]
                record, server = self.run_with(answers, "tools", retries=2 if help_on else 1,
                                               retry_help=help_on)
            first, second = (server.requests[i]["messages"][-1]["content"] for i in (2, 3)) \
                if help_on else (server.requests[2]["messages"][-1]["content"], "")
            self.assertEqual(record["attempt_log"][1]["same_as"], 1)
            self.assertNotIn("identical", first)
            if not help_on:
                self.assertNotIn("for this correction", first)
                continue
            self.assertTrue(record["passed"])
            self.assertIn("retry-help", record["variant"])
            self.assertIn(f"{runner.RETRY_CALLS} tool call(s) for this correction", first)
            self.assertIn("identical to those of attempt 1", second)
            # The tools show the original file, not the failed version.
            output = server.requests[4]["messages"][-1]["content"]
            self.assertIn(source.splitlines()[2], output)
            self.assertNotIn("wrong version", output)


    def test_php_error_of_a_hidden_check_is_sent_and_facts_on_request(self):
        # The hidden check alone: PHPStan would stop this answer first.
        self.t = dataclasses.replace(self.t, gates=[g for g in self.t.gates if g.get("feedback") is False])
        good = solution("legacy-total")
        broken = f"{self.t.target}\n" + good.replace("return (int)", "$this->nothing(); return (int)")
        for with_facts in (False, True):
            with self.subTest(with_facts=with_facts):
                record, server = self.run_with([broken, self.answer], "tools", retry_facts=with_facts)
                self.assertTrue(record["passed"])
                feedback = server.requests[1]["messages"][-1]["content"]
                self.assertIn("nothing()", feedback)
                self.assertIn(f" in {self.t.target} on line ", feedback)
                self.assertNotIn("checks/", feedback)
                self.assertTrue(record["attempt_log"][0]["php_errors"])
                self.assertEqual("Facts from the project" in feedback, with_facts)
                if with_facts:
                    self.assertIn("retry-facts", record["variant"])
                    self.assertRegex(feedback, r"(?m)^> \d+: .*\$this->nothing\(\)")
                    self.assertIn("has no method nothing. Its methods: ", feedback)


    def test_native_tools(self):
        def turn(*calls):
            return {"content": None, "reasoning_content": "Look first.", "tool_calls": [
                {"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
                for i, (n, a) in enumerate(calls)]}
        both = turn(("read_file", {"file": self.t.target}), ("list_files", {}))
        with mock.patch.object(runner, "MAX_TOOL_CALLS", 2):
            record, server = self.run_with([both, both, self.answer], "tools", native_tools=True)
        self.assertTrue(record["passed"])
        self.assertIn("native-tools", record["variant"])
        self.assertEqual([c["tool"] for c in record["tool_calls"]], ["read_file", "list_files"])
        self.assertTrue(record["read_target"])
        first, second, third = (r for r in server.requests)
        self.assertEqual(len(first["tools"]), 5)
        self.assertNotIn("```tool", first["messages"][0]["content"])
        self.assertEqual([m["role"] for m in second["messages"][2:]], ["assistant", "tool", "tool"])
        self.assertEqual([m["tool_call_id"] for m in second["messages"][3:]], ["c0", "c1"])
        self.assertEqual(second["messages"][2]["reasoning_content"], "Look first.")
        self.assertIn(f"{self.t.target}, lines 1-", second["messages"][3]["content"])
        self.assertIn("No tool calls left", third["messages"][-1]["content"])
        # Once a call has been refused, the server is told to let the model answer only.
        self.assertEqual([r.get("tool_choice") for r in server.requests], [None, None, "none"])

        # Without the option nothing is declared to the server.
        _, server = self.run_with([self.answer], "tools")
        self.assertNotIn("tools", server.requests[0])


    def test_analysis_is_asked_for_and_does_not_break_the_answer(self):
        text = f"The total ignores quantities. I will fix it.\n\n{self.answer}"
        for native in (False, True):
            record, server = self.run_with(["No idea.", text], "tools", analysis=True, native_tools=native)
            self.assertTrue(record["passed"])
            self.assertIn("analysis", record["variant"])
            system = server.requests[0]["messages"][0]["content"]
            self.assertIn("Answer with a short analysis, then your changes.", system)
            self.assertIn("answer with your analysis, then your changes", system)
            for gone in ("changes only", "only with your changes", "No explanations"):
                self.assertNotIn(gone, system)
            self.assertIn(runner.ANALYSIS_RETRY, server.requests[1]["messages"][-1]["content"])

    def test_cumulative_corrections_build_on_the_last_attempt(self):
        def edit(old, new):
            return f"{self.t.target}\n<<<<<<< SEARCH\n{old}\n=======\n{new}\n>>>>>>> REPLACE"
        first, last = "            $total += $line->unit_price;", "        return $total;"
        half = edit(first, "            $total += $line->quantity * $line->unit_price;")
        rest = edit(last, "        return (int) round($total * (100 - $this->discount_percent) / 100);")
        read = f"```tool\nread_file {self.t.target}\n```"
        record, server = self.run_with([half, half, read, rest], "tools", cumulative=True, retry_help=True,
                                       retries=2)
        self.assertEqual([l["pattern"] for l in record["attempt_log"]][1:], ["format", "passed"])
        self.assertEqual(record["attempt_log"][1]["same_as"], 1)
        kept, refused = (server.requests[i]["messages"][-1]["content"] for i in (1, 2))
        self.assertIn("Your changes are kept", kept)
        self.assertIn("with your changes applied", kept)
        self.assertIn("None of the changes of this answer were applied", refused)
        self.assertIn("$line->quantity * $line->unit_price", server.requests[3]["messages"][-1]["content"])

        # By default the second half alone is not enough: it applies to the original file.
        record, _ = self.run_with([half, rest], "tools")
        self.assertFalse(record["passed"])

    def test_an_unreadable_answer_is_asked_again_with_native_tools(self):
        bad = client.Completion(error="ValueError: server error: output that does not match the expected format")
        good = client.Completion(text=self.answer, finish_reason="stop")
        for native, passed, resent in ((True, True, 2), (False, False, 0)):
            with mock.patch.object(client, "chat", side_effect=[bad, bad, good]) as chat:
                record = runner.run_task(self.t, "m", "", project="tools", native_tools=native)
            self.assertEqual((record["passed"], record.get("resent", 0)), (passed, resent))
            self.assertEqual(len({c.kwargs["seed"] for c in chat.call_args_list}), resent + 1)


class NativeCallsInAStream(unittest.TestCase):
    def test_pieces_are_put_together(self):
        def chunk(**delta):
            return "data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n\n"
        body = (chunk(tool_calls=[{"index": 0, "id": "a", "function": {"name": "read_file", "arguments": ""}}])
                + chunk(tool_calls=[{"index": 0, "function": {"arguments": '{"file": '}}])
                + chunk(tool_calls=[{"index": 0, "function": {"arguments": '"a.php"}'}}])
                + chunk(tool_calls=[{"index": 1, "id": "b", "function": {"name": "list_files", "arguments": "{}"}}])
                + "data: [DONE]\n\n").encode()

        class Response(list):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False
        with mock.patch.object(client.urllib.request, "urlopen",
                               return_value=Response(body.splitlines(keepends=True))):
            out = client.chat("http://x/v1", "m", [], received_text=lambda *a: None)
        self.assertIsNone(out.error)
        self.assertEqual([projecttools.native_call(c) for c in out.tool_calls],
                         [projecttools.Call("read_file", ["a.php"]), projecttools.Call("list_files", [])])


class Pattern(unittest.TestCase):
    def test_old_records_without_pattern(self):
        self.assertEqual(runner.pattern({"error": "x"}), "server")
        self.assertEqual(runner.pattern({"finish_reason": "length"}), "truncated")
        self.assertEqual(runner.pattern({"edit_error": "no block"}), "format")
        self.assertEqual(runner.pattern({"gates": {"lint": "pass", "behaviour": "fail"}}), "behaviour")
        self.assertEqual(runner.pattern({"gates": {"lint": "pass"}}), "passed")


if __name__ == "__main__":
    unittest.main()
