"""Search tools of blind tasks (benchlib/projecttools.py)."""
import tempfile
import unittest
from pathlib import Path

from benchlib import projecttools as pt

PHP = """<?php
class Document {
    public function upload($f) {
        return move($f);
    }
    private static function listAll() {}
}
function move($f) { return $f; }
$d = new Document(); $d->upload($x);
"""


class Tools(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        (root / "inc").mkdir()
        (root / "inc" / "doc.php").write_text(PHP)
        (root / "index.php").write_text("<?php\nrequire 'inc/doc.php';\n" + "x;\n" * 300)
        (root / "secret.txt").write_text("not shown")
        self.tools = pt.ProjectTools(root, ["inc/doc.php", "index.php"])

    def tearDown(self):
        self.dir.cleanup()

    def run_call(self, text: str) -> str:
        return self.tools.run(pt.parse_call(text))

    def test_find_symbol_knows_methods_and_functions(self):
        out = self.run_call("```tool\nfind_symbol upload\n```")
        self.assertEqual(out, "inc/doc.php:3: method Document::upload")
        self.assertIn("function move", self.run_call("```tool\nfind_symbol move\n```"))

    def test_callers_leave_out_definitions(self):
        out = self.run_call("```tool\ncallers upload\n```")
        self.assertEqual(out, "inc/doc.php:9: $d = new Document(); $d->upload($x);")

    def test_search_code_with_a_path_and_quotes(self):
        out = self.run_call('```tool\nsearch_code "require \'inc" index.php\n```')
        self.assertEqual(out, "index.php:2: require 'inc/doc.php';")
        self.assertIn("no file matches", self.run_call("```tool\nsearch_code x secret.txt\n```"))

    def test_read_file_is_capped_and_says_where_to_continue(self):
        out = self.run_call("```tool\nread_file index.php\n```")
        self.assertTrue(out.startswith(f"index.php, lines 1-{pt.MAX_LINES_READ} of 302:"))
        self.assertIn(f"read_file index.php {pt.MAX_LINES_READ + 1}", out)
        self.assertIn("no such file", self.run_call("```tool\nread_file secret.txt\n```"))
        self.assertIn("no such file", self.run_call("```tool\nread_file ../etc/passwd\n```"))

    def test_native_qwen_call_is_accepted(self):
        call = pt.parse_call("<tool_call>\n<function=read_file>\n<parameter=path>\ninc/doc.php\n"
                             "</parameter>\n<parameter=start_line>3</parameter>\n</function>\n</tool_call>")
        self.assertEqual((call.name, call.args), ("read_file", ["inc/doc.php", "3"]))

    def test_slips_of_the_native_form_are_accepted(self):
        for text, name, args in (
                ('<tool_call>tool\nsearch_code "file name" .\n</tool>', "search_code", ["file name", "."]),
                ("<tool_call>tool\nlist_files\n</tool>", "list_files", []),
                ("<tool_call>\n<function=read_file>\n<parameter=index.php</parameter>\n"
                 "<parameter=1</parameter>\n<parameter=250</parameter>\n</function>\n</tool_call>",
                 "read_file", ["index.php", "1", "250"]),
                ('<tool_call>\n<function=search_code>\n<parameter="time stamp" .\n</parameter>\n'
                 "</function>\n</tool_call>", "search_code", ["time stamp", "."]),
                ("<tool_call>\n<function=callers>\n<parameter=$doc->canRead</parameter>\n</function>",
                 "callers", ["$doc->canRead"]),
                ("<tool_call>\n<function=read_file>\n<parameter=index.php>\n251\n</parameter>\n"
                 "<parameter=end>\n287\n</parameter>\n</function>\n</tool_call>",
                 "read_file", ["index.php", "251", "287"]),
                ("<tool_call>\n<function=read_file>\n<parameter=a/b.php>\n</parameter>\n"
                 "<parameter=start>\n311\n</parameter>\n</function>\n</tool_call>",
                 "read_file", ["a/b.php", "311"]),
                ("<tool_call>\n<function=read_file>\n<parameter=end>9</parameter>\n"
                 "<parameter=a.php</parameter>\n</function>\n</tool_call>", "read_file", ["a.php", "", "9"]),
                ('<tool_call>\n<function=search_code>\n<parameter="function up|time\\(\n</parameter>\n'
                 "<parameter=*.php\n</parameter>\n</function>\n</tool_call>",
                 "search_code", ["function up|time\\(", "*.php"]),
                ('<tool_call>tool>\nsearch_code "a b" .\n</tool>', "search_code", ["a b", "."]),
                ('<tool_call>\n<function=search_code "a b" .\n</parameter>\n</function>\n</tool_call>',
                 "search_code", ["a b", "."]),
                ("<tool_call>\n<function=read_file>a/b.php</read_file>\n<parameter=start_line>573</parameter>\n"
                 "<parameter=end_line>700\n</parameter>\n</function>\n</tool_call>",
                 "read_file", ["a/b.php", "573", "700"]),
                ("<tool_call>\n<function=read_file\n<parameter>\n<parameter>\na.php\n</parameter>\n"
                 "</function>\n</tool_call>", "read_file", ["a.php"]),
                ("<tool_call>\n<function=read_file>\n<parameter=index.php</index.php</parameter>\n"
                 "</function>\n</tool_call>", "read_file", ["index.php"]),
                ("<tool_call>\n<function=read_file>\n<parameter=file_path>\na.php\n</parameter>\n"
                 "<parameter=start>\n5\n</parameter>\n</function>\n</tool_call>", "read_file", ["a.php", "5"]),
                ('<tool_call>\n<function=search_code>\n"a b" *.php\n</function>\n</tool_call>',
                 "search_code", ["a b", "*.php"]),
                ("<tool_call>\n<read_file>inc/a.php</read_file>", "read_file", ["inc/a.php"]),
                ("<tool_call>read_file>\n<parameter=tool>\nread_file a.php\n</parameter>\n</function>\n"
                 "</tool_call>", "read_file", ["a.php"]),
                ("<tool_call>\n<function=read_file>\n<parameter=inc/a.php 275 295\n</parameter>\n"
                 "</function>\n</tool_call>", "read_file", ["inc/a.php", "275", "295"]),
                ("<tool_call>tool read_file a.php 1 50\n```", "read_file", ["a.php", "1", "50"])):
            call = pt.parse_call(text)
            self.assertEqual((call.name, call.args, call.error), (name, args, None), text)

    def test_calls_returned_by_the_server(self):
        def call(name, arguments):
            return pt.native_call({"id": "1", "function": {"name": name, "arguments": arguments}})
        self.assertEqual(call("read_file", '{"end": 9, "file": "a.php"}').args, ["a.php", "", "9"])
        self.assertEqual(call("search_code", '{"pattern": "x", "path": null}').args, ["x"])
        self.assertEqual(call("list_files", "").args, [])
        self.assertIn("not valid JSON", self.tools.run(call("read_file", '{"file": ')))
        names = [t["function"]["name"] for t in pt.native_specs(["data"])]
        self.assertEqual(names, [*pt.NATIVE_SLOTS])
        self.assertNotIn("read_card", str(pt.native_specs()))

    def test_or_written_as_in_grep(self):
        self.assertEqual(self.tools.search_code(r"listAll\|class Doc"),
                         self.tools.search_code("listAll|class Doc"))
        self.assertIn("no matching", self.tools.search_code(r"zzz|function\|class"))

    def test_dot_is_the_whole_project(self):
        self.assertEqual(self.tools.list_files("."), self.tools.list_files())
        self.assertEqual(self.tools.search_code("function", "./"), self.tools.search_code("function"))

    def test_no_call_and_bad_calls(self):
        self.assertIsNone(pt.parse_call("index.php\n```php\n<?php\n```"))
        self.assertIn("unknown tool", self.run_call("```tool\nrm -rf x\n```"))
        self.assertIn("takes 1 to 3", self.run_call("```tool\nread_file\n```"))
        self.assertIn("invalid regular expression", self.run_call("```tool\nsearch_code (\n```"))
