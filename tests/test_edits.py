"""How model answers are turned into file contents (benchlib/edits.py)."""
import unittest

from benchlib import edits

ORIGINAL = "<?php\nfunction total($a) {\n    return $a;\n}\n\nfunction other() {\n    return 1;\n}\n"


def block(search: str, replace: str) -> str:
    return f"<<<<<<< SEARCH\n{search}=======\n{replace}>>>>>>> REPLACE\n"


class ExtractWhole(unittest.TestCase):
    def test_takes_the_longest_fence(self):
        text = "Here:\n```php\n<?php echo 1;\n```\nand a note\n```\nx\n```"
        self.assertEqual(edits.extract_whole(text).content, "<?php echo 1;\n")

    def test_without_fence_takes_the_whole_text(self):
        self.assertEqual(edits.extract_whole("\n\nconst a = 1;\n").content, "const a = 1;\n")

    def test_empty_answer_is_an_error(self):
        res = edits.extract_whole("```\n   \n```")
        self.assertIsNone(res.content)
        self.assertEqual(res.error, "empty answer")


class ApplyBlocks(unittest.TestCase):
    def test_exact_block(self):
        res = edits.apply_blocks(ORIGINAL, block("    return $a;\n", "    return $a * 2;\n"))
        self.assertEqual((res.blocks, res.exact, res.fuzzy, res.failed), (1, 1, 0, 0))
        self.assertIn("return $a * 2;", res.content)
        self.assertTrue(res.clean)

    def test_several_blocks_in_order(self):
        text = (block("    return $a;\n", "    return 0;\n")
                + "some prose between blocks\n"
                + block("    return 1;\n", "    return 2;\n"))
        res = edits.apply_blocks(ORIGINAL, text)
        self.assertEqual(res.exact, 2)
        self.assertIn("return 0;", res.content)
        self.assertIn("return 2;", res.content)

    def test_whitespace_differences_fall_back_to_fuzzy(self):
        res = edits.apply_blocks(ORIGINAL, block("  return   $a;\n", "    return -$a;\n"))
        self.assertEqual((res.exact, res.fuzzy), (0, 1))
        self.assertIn("return -$a;", res.content)
        self.assertFalse(res.clean)

    def test_fuzzy_keeps_words_apart(self):
        res = edits.apply_blocks("a b\n", block("ab\n", "c\n"))
        self.assertEqual(res.failed, 1)
        self.assertIsNone(res.content)

    def test_missing_search_fails_and_names_it(self):
        res = edits.apply_blocks(ORIGINAL, block("    return $b;\n", "x\n"))
        self.assertIsNone(res.content)
        self.assertEqual(res.failed, 1)
        self.assertEqual(res.not_found, ["return $b;"])
        self.assertEqual(res.error, "1 block(s) not found in the file")

    def test_empty_search_fails(self):
        res = edits.apply_blocks(ORIGINAL, block("\n", "x\n"))
        self.assertEqual(res.failed, 1)
        self.assertIsNone(res.content)

    def test_ambiguous_search_takes_first_occurrence(self):
        res = edits.apply_blocks("x\ny\nx\n", block("x\n", "z\n"))
        self.assertEqual(res.ambiguous, 1)
        self.assertEqual(res.content, "z\ny\nx\n")
        self.assertFalse(res.clean)

    def test_no_block_at_all(self):
        res = edits.apply_blocks(ORIGINAL, "I changed the function.")
        self.assertEqual(res.blocks, 0)
        self.assertEqual(res.error, "no SEARCH/REPLACE block found")

    def test_markers_with_extra_characters(self):
        text = "<<<<<<<< SEARCH file.php\n    return 1;\n========\n    return 3;\n>>>>>>>> REPLACE\n"
        res = edits.apply_blocks(ORIGINAL, text)
        self.assertEqual(res.exact, 1)
        self.assertIn("return 3;", res.content)


if __name__ == "__main__":
    unittest.main()


def block(search: str, replace: str) -> str:
    return f"<<<<<<< SEARCH\n{search}=======\n{replace}>>>>>>> REPLACE\n"


class ApplyFiles(unittest.TestCase):
    FILES = {"a.php": "one\ntwo\nthree\n", "lib/b.php": "x\n"}

    def apply(self, text: str) -> edits.EditResult:
        return edits.apply_files(text, self.FILES.get)

    def test_blocks_and_whole_file_in_several_files(self):
        res = self.apply("Changes:\n\n**a.php**\n```php\n" + block("two\n", "TWO\n")
                         + "```\n\n`lib/b.php`\n```\ny\n```\n")
        self.assertIsNone(res.error)
        self.assertEqual(res.files, {"a.php": "one\nTWO\nthree\n", "lib/b.php": "y\n"})
        self.assertTrue(res.clean)

    def test_two_parts_on_one_file_apply_in_order(self):
        res = self.apply("a.php\n" + block("one\n", "1\n") + "\nFile: a.php\n" + block("1\n", "first\n"))
        self.assertEqual(res.files["a.php"], "first\ntwo\nthree\n")

    def test_path_lines_inside_blocks_or_fences_are_content(self):
        res = self.apply("a.php\n" + block("two\n", "lib/b.php\n"))
        self.assertEqual(res.files, {"a.php": "one\nlib/b.php\nthree\n"})

    def test_blocks_without_path_are_an_error(self):
        self.assertIn("without a file path", self.apply(block("two\n", "2\n")).error)

    def test_blocks_on_a_missing_file_are_an_error(self):
        self.assertIn("file not found", self.apply("c.php\n" + block("a\n", "b\n")).error)

    def test_new_file_in_full_is_allowed(self):
        self.assertEqual(self.apply("new/c.php\n```\n<?php\n```\n").files, {"new/c.php": "<?php\n"})

    def test_path_outside_the_project_is_refused(self):
        self.assertIn("outside", self.apply("../x.php\n```\nx\n```\n").error)

    def test_block_not_found_names_the_file(self):
        res = self.apply("a.php\n" + block("four\n", "4\n"))
        self.assertIsNone(res.content)
        self.assertEqual(res.not_found, ["a.php: four"])
