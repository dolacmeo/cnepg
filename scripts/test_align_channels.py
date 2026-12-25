#!/usr/bin/env python3
"""align_channels 的对齐约束：语言相容、沿用既有映射、读取旧表。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import align_channels as A  # noqa: E402


class TestLangs(unittest.TestCase):
    def test_unspecified_station_matches_unspecified_or_mandarin(self):
        self.assertTrue(A.langs_ok(set(), set()))
        self.assertTrue(A.langs_ok(set(), {"汉"}))
        self.assertFalse(A.langs_ok(set(), {"维语"}))
        self.assertFalse(A.langs_ok(set(), {"蒙语"}))

    def test_minority_language_station_needs_same_language(self):
        self.assertTrue(A.langs_ok({"维语"}, {"维语"}))
        self.assertFalse(A.langs_ok({"维语"}, {"哈语"}))
        self.assertFalse(A.langs_ok({"维语"}, set()))

    def test_mandarin_station_may_match_unspecified(self):
        self.assertTrue(A.langs_ok({"汉"}, set()))
        self.assertFalse(A.langs_ok({"汉"}, {"藏"}))


class TestMatching(unittest.TestCase):
    def test_load_prev_keeps_only_mapped_rows(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.tsv"
            p.write_text("eid\tname\tb\tcid\tcname\tev\tscore\tprov\n"
                         "1\tA\tb\ta.cn\tA\texact\t4\tX\n"
                         "2\tB\tb\t\t\texcluded\t0\t\n", encoding="utf-8")
            self.assertEqual(A.load_prev(p), {"1": "a.cn"})

    def test_prev_mapping_wins_equal_score(self):
        idx = A.index_of([
            {"id": "a.cn", "name": "测试新闻广播", "aliases": []},
            {"id": "b.cn", "name": "测试新闻广播", "aliases": []},
        ])
        score, keep, ev, cand = A.best_candidate("测试新闻广播", idx, prev_id="b.cn")
        self.assertEqual((score, ev, cand["id"]), (4, "exact", "b.cn"))
        self.assertEqual(keep, 1)

    def test_language_guard_skips_minority_candidate(self):
        idx = A.index_of([
            {"id": "w.cn", "name": "测试维吾尔语广播", "aliases": []},
            {"id": "h.cn", "name": "测试汉语广播", "aliases": []},
        ])
        cand = A.best_candidate("测试广播", idx)
        self.assertEqual(cand[3]["id"], "h.cn")

    def test_review_is_lowest_score(self):
        idx = A.index_of([{"id": "x.cn", "name": "测试交通旅游广播", "aliases": []}])
        cand = A.best_candidate("测试经济交通广播", idx)
        self.assertEqual((cand[0], cand[2]), (1, "review"))


if __name__ == "__main__":
    unittest.main()
