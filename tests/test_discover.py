"""Discovery (benchlib/discover.py): fit, families, sources, once-only reporting. No
network: canned answers."""
import unittest
from datetime import datetime, timezone

from benchlib import discover

TODAY = datetime(2026, 12, 14, tzinfo=timezone.utc)
MACHINE = {"min_bits": 4, "dense_max_gb": 12, "moe_max_gb": 28, "min_params_b": 3}

MODELS = [
    {"id": "new/Fresh-15B-A2B", "createdAt": "2026-12-10T00:00:00Z", "likes": 40,
     "tags": ["moe"], "safetensors": {"total": 15e9}},
    {"id": "q/Known-35B-A3B-QAT-GGUF", "createdAt": "2026-12-11T00:00:00Z", "likes": 50,
     "tags": ["gguf"], "cardData": {"base_model": "Org/Known-35B-A3B"}},
    {"id": "big/Huge-120B", "createdAt": "2026-12-10T00:00:00Z", "likes": 900,
     "safetensors": {"total": 120e9}},
    {"id": "tiny/Small-1B", "createdAt": "2026-12-10T00:00:00Z", "likes": 900,
     "safetensors": {"total": 1e9}},
    {"id": "x/Model-9B-Uncensored", "createdAt": "2026-12-10T00:00:00Z", "likes": 900,
     "safetensors": {"total": 9e9}},
    {"id": "old/Old-8B", "createdAt": "2026-01-01T00:00:00Z", "likes": 900,
     "safetensors": {"total": 8e9}},
    {"id": "few/Few-8B", "createdAt": "2026-12-12T00:00:00Z", "likes": 2,
     "safetensors": {"total": 8e9}},
]

RSS = """<?xml version="1.0"?><rss><channel>
<item><title>New GGUF quant of X</title><link>https://r/1</link><guid>g1</guid></item>
<item><title>My cat</title><link>https://r/2</link><guid>g2</guid></item>
</channel></rss>"""

ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><id>a1</id><title>MoE engine released</title><link href="https://a/1"/>
<updated>2026-12-13T00:00:00Z</updated></entry></feed>"""


def fetch(url, headers):
    if "api/models?" in url:
        return MODELS
    if "api/models/Org/Known-35B-A3B" in url:
        return {"id": "Org/Known-35B-A3B", "cardData": {}}
    if "search/repositories" in url:
        return {"items": [
            {"full_name": "e/fast", "description": "CUDA engine", "html_url": "https://g/e",
             "stargazers_count": 300, "created_at": "2026-12-01T00", "license": {"spdx_id": "MIT"}},
            {"full_name": "m/metal", "description": "Engine for Apple Silicon", "html_url": "https://g/m",
             "stargazers_count": 200, "created_at": "2026-12-01T00", "license": None}]}
    raise AssertionError(url)


DATA = {
    "machine": MACHINE,
    "discover": {
        "models": {"source": "hf-models", "sort": "trendingScore", "days": 21, "min_likes": 20,
                   "known": ["Org/Known-35B-A3B"]},
        "engines": {"source": "github-search", "queries": ["engine"], "exclude": ["apple silicon"]},
        "feed": {"source": "feed", "url": "https://r/.rss", "keywords": ["gguf", "moe"]},
    },
}


class TestDiscover(unittest.TestCase):
    def test_fit(self):
        self.assertTrue(discover.fit(MACHINE, 15, True)[0])          # ~8 GB MoE
        self.assertFalse(discover.fit(MACHINE, 35, False)[0])        # ~19 GB dense
        self.assertTrue(discover.fit(MACHINE, 35, True)[0])          # ~19 GB MoE <= 28
        self.assertFalse(discover.fit(MACHINE, 1, False)[0])         # too small
        self.assertTrue(discover.fit(MACHINE, None, False)[0])       # unknown: kept

    def test_params_and_moe_from_name(self):
        self.assertEqual(discover.params_of({"id": "a/Foo-35B-A3B-GGUF"}), 35.0)
        self.assertTrue(discover.is_moe({"id": "a/Foo-35B-A3B-GGUF"}))
        self.assertFalse(discover.is_moe({"id": "a/Foo-9B"}))

    def test_check(self):
        with self.assertRaises(discover.DiscoverError):
            discover.check({"discover": {"x": {"source": "twitter"}}})
        with self.assertRaises(discover.DiscoverError):
            discover.check({"discover": {"x": {"source": "feed"}}})

    def test_run_classifies_and_reports_once(self):
        state = {}
        texts = {"https://r/.rss": RSS}
        finds, errors = discover.run(DATA, state, fetch, lambda u, h: texts[u], today=TODAY)
        self.assertEqual(errors, {})
        by_id = {f.id: f for f in finds}
        self.assertNotIn("old/Old-8B", by_id)                   # older than `days`
        self.assertNotIn("few/Few-8B", by_id)                   # under min_likes
        self.assertEqual(by_id["new/Fresh-15B-A2B"].kind, "new-family")
        self.assertEqual(by_id["new/Fresh-15B-A2B"].verdict, "candidate")
        q = by_id["q/Known-35B-A3B-QAT-GGUF"]
        self.assertEqual((q.kind, q.family, q.moe, q.verdict),
                         ("derivative", "Org/Known-35B-A3B", True, "candidate"))
        self.assertEqual(by_id["big/Huge-120B"].verdict, "set-aside")
        self.assertEqual(by_id["tiny/Small-1B"].verdict, "set-aside")
        self.assertIn("uncensored", by_id["x/Model-9B-Uncensored"].why)
        self.assertEqual(by_id["e/fast"].verdict, "candidate")
        self.assertEqual(by_id["m/metal"].verdict, "set-aside")
        self.assertIn("g1", by_id)
        self.assertNotIn("g2", by_id)                            # no keyword
        lines = "\n".join(discover.report_lines(finds, errors))
        self.assertIn("new/Fresh-15B-A2B", lines)
        self.assertIn("e/fast", lines)
        # Second run: nothing new.
        again, _ = discover.run(DATA, state, fetch, lambda u, h: texts[u], today=TODAY)
        self.assertEqual(again, [])

    def test_atom_and_errors(self):
        state = {}
        data = {"machine": MACHINE, "discover": {
            "a": {"source": "feed", "url": "u", "keywords": ["moe"]},
            "b": {"source": "feed", "url": "broken"}}}

        def text(url, headers):
            if url == "broken":
                raise OSError("429")
            return ATOM
        finds, errors = discover.run(data, state, fetch, text, today=TODAY)
        self.assertEqual([f.id for f in finds], ["a1"])
        self.assertEqual(list(errors), ["b"])


if __name__ == "__main__":
    unittest.main()
