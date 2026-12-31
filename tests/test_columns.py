"""Widths of the columns of the dashboard's job table."""
import unittest

try:
    import dashboard
except ImportError:   # textual is optional
    dashboard = None


@unittest.skipIf(dashboard is None, "textual not installed")
class Columns(unittest.TestCase):
    def test_the_row_fills_the_width(self):
        for total in range(80, 320):
            cols = dashboard.widths(total)
            self.assertEqual(sum(l for _c, _t, l in cols) + len(cols) - 1, total)

    def test_no_column_shrinks_on_a_wider_screen(self):
        before = {}
        for total in range(170, 320):
            now = {c: l for c, _t, l in dashboard.widths(total)}
            for c, l in before.items():
                self.assertGreaterEqual(now[c], l, (total, c))
            before = now

    def test_model_and_progress_come_before_the_result(self):
        now = {c: l for c, _t, l in dashboard.widths(200)}
        self.assertEqual((now["model"], now["progress"]), (44, 26))

    def test_large_counts_are_whole(self):
        for width in (18, 26):
            text = dashboard.bar_and_count(12345, 12345, width).plain
            self.assertEqual(len(text), width)
            self.assertTrue(text.endswith(" 12345/12345"))


if __name__ == "__main__":
    unittest.main()
