#!/usr/bin/env python3
"""G2-09 验收：正常 site 通过；故意破坏任一字段必须非零退出。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_quality as Q  # noqa: E402


def make_site(root: Path):
    (root / "d" / "2026-12-04").mkdir(parents=True)
    (root / "ch").mkdir()
    doc = {"schema": "cnepg/programmes/v1", "id": "x.cn", "date": "2026-12-04", "timezone": "Asia/Shanghai", "source": "t",
           "programmes": [{"s": "2026-12-04T00:00:00+08:00", "e": "2026-12-04T01:00:00+08:00", "title": "A"},
                          {"s": "2026-12-04T01:00:00+08:00", "e": "2026-12-04T02:00:00+08:00", "title": "B"}]}
    (root / "d" / "2026-12-04" / "x.cn.json").write_text(json.dumps(doc), encoding="utf-8")
    (root / "ch" / "x.cn.json").write_text("{}", encoding="utf-8")
    (root / "manifest.json").write_text(json.dumps({"coverage": {"channelsWithProgrammes": 1}}), encoding="utf-8")
    (root / "index.json").write_text(json.dumps({"channels": [{"id": "x.cn"}]}), encoding="utf-8")
    return doc


class GateTest(unittest.TestCase):
    def run_gate(self, mutate=None):
        tmp = Path(tempfile.mkdtemp())
        try:
            doc = make_site(tmp)
            if mutate:
                mutate(tmp, doc)
                (tmp / "d" / "2026-12-04" / "x.cn.json").write_text(json.dumps(doc), encoding="utf-8")
            fails, _ = Q.check_site(tmp, 25 * Q.MIB, 500)
            return fails
        finally:
            shutil.rmtree(tmp)

    def test_clean_passes(self):
        self.assertEqual(self.run_gate(), [])

    def test_overlap_fails(self):
        def mut(tmp, doc):
            doc["programmes"][1]["s"] = "2026-12-04T00:30:00+08:00"
        self.assertTrue(any(f.startswith("A3") for f in self.run_gate(mut)))

    def test_bad_time_fails(self):
        def mut(tmp, doc):
            doc["programmes"][0]["e"] = "2026-12-04T00:00:00+08:00"
        self.assertTrue(any(f.startswith("A4") for f in self.run_gate(mut)))

    def test_empty_title_fails(self):
        def mut(tmp, doc):
            doc["programmes"][0]["title"] = "  "
        self.assertTrue(any(f.startswith("A5") for f in self.run_gate(mut)))

    def test_count_mismatch_fails(self):
        def mut(tmp, doc):
            (tmp / "manifest.json").write_text(json.dumps({"coverage": {"channelsWithProgrammes": 2}}), encoding="utf-8")
        self.assertTrue(any(f.startswith("A8") for f in self.run_gate(mut)))

    def test_bad_offset_fails(self):
        def mut(tmp, doc):
            doc["programmes"][0]["s"] = "2026-12-04T00:00:00Z"
        self.assertTrue(any(f.startswith("A2") for f in self.run_gate(mut)))


if __name__ == "__main__":
    unittest.main()
