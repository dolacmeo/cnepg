#!/usr/bin/env python3
"""根 site/ 契约字段的离线单测（E-6）：build_unified.py 产出的 index.json / ch/ 与 docs/data-contract.md §4 / §6 一致。

不联网、不读真实名录：注册表、各源产物与台标索引全部打桩，产物写临时目录。
运行：python scripts/test_site_contract.py
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import build_unified as BU  # noqa: E402
import site_common as SC  # noqa: E402


class SiteContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cnepg-site-"))
        # 台标：不打桩会去 CDN 取 logos-*.json；这里固定为空表 + 空的本地目录
        self._orig = (SC._PATHS, SC._LOGO_NUMBERS)
        SC._PATHS = SimpleNamespace(logo_dir=self.tmp / "logos", cdn="", ref="20261206")
        SC._LOGO_NUMBERS = set()
        (self.tmp / "logos").mkdir(parents=True, exist_ok=True)
        self._orig_out = BU.OUT
        self._orig_root = BU.ROOT
        self._orig_funcs = (BU.ANCHOR, BU.load_map, BU.load_cnr, BU.load_cntv, BU.load_csztv, BU.load_tvmao,
                            BU.load_priority, BU.load_rule_sources, BU.load_rule_data)
        BU.ROOT = self.tmp
        BU.OUT = self.tmp / "site"
        BU.ANCHOR = SimpleNamespace(load_registry=lambda _p: {"channels": [
            {"id": "cctv1.cn", "number": "0000000001", "name": "CCTV-1 综合", "aliases": ["CCTV1"],
             "mediaType": "tv", "level": "central", "status": "active",
             "region": {"province": "中央", "gb": "000000"},
             "frequencies": [{"band": "satellite", "value": "3808 H 27500", "city": None}]},
        ]})
        now = BU.NOW
        start = (now - timedelta(hours=1)).isoformat(timespec="seconds")
        stop = (now + timedelta(hours=1)).isoformat(timespec="seconds")
        BU.load_map = lambda: {}
        BU.load_cnr = lambda _ch: {}
        BU.load_cntv = lambda: {"cctv1.cn": [{"s": start, "e": stop, "title": "新闻联播"}],
                                "cctv9.cn": [{"s": start, "e": stop, "title": "纪录"}]}
        BU.load_csztv = lambda: {}
        BU.load_tvmao = lambda: {}
        BU.load_priority = lambda: {"cntv-zh": 1}
        BU.load_rule_sources = lambda _p: ({}, set(), set())
        BU.load_rule_data = lambda _r, _f, _d: ({}, {})

    def tearDown(self):
        SC._PATHS, SC._LOGO_NUMBERS = self._orig
        BU.OUT = self._orig_out
        BU.ROOT = self._orig_root
        (BU.ANCHOR, BU.load_map, BU.load_cnr, BU.load_cntv, BU.load_csztv, BU.load_tvmao,
         BU.load_priority, BU.load_rule_sources, BU.load_rule_data) = self._orig_funcs

    def run_main(self) -> dict:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(BU.main(), 0)
        return json.loads(out.getvalue())

    def test_index_and_channel_carry_contract_fields(self):
        self.run_main()
        site = self.tmp / "site"
        idx = json.loads((site / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(idx["schema"], "cnepg/site/v1")
        self.assertIn("window", idx, "§4：index.json 需要 window")
        self.assertEqual(idx["window"]["D"], BU.NOW.date().isoformat())
        self.assertIn("coverage", idx, "§4：coverage 的 registryChannels / channelsWithProgrammes 分开呈现")
        self.assertEqual(idx["coverage"]["registryChannels"], 1)
        self.assertEqual(idx["coverage"]["channelsWithProgrammes"], len(idx["channels"]))
        ch = idx["channels"][0]
        for key in ("id", "number", "name", "mediaType", "level", "province", "gb", "logo", "logoCdn", "now", "next"):
            self.assertIn(key, ch, f"§4：index.json 频道缺 {key}")
        self.assertEqual(ch["gb"], "000000")
        self.assertIsNotNone(ch["now"], "now 由生成端按当前时刻计算")
        self.assertEqual(ch["now"]["title"], "新闻联播")
        self.assertIsNone(ch["next"])

        detail = json.loads((site / "ch" / "cctv1.cn.json").read_text(encoding="utf-8"))
        for key in ("schema", "id", "number", "name", "aliases", "mediaType", "level", "status", "province",
                    "gb", "logo", "logoCdn", "frequencies", "days"):
            self.assertIn(key, detail, f"§6：ch/<id>.json 缺 {key}")
        self.assertEqual(detail["status"], "active")
        self.assertEqual(detail["frequencies"][0]["band"], "satellite")
        self.assertIn("source", detail["days"][0], "§6：days[] 需要每日主源")
        self.assertEqual(detail["days"][0]["source"], "cntv-zh")
        self.assertEqual(detail["days"][0]["count"], 1)

        frag = json.loads((site / "d" / detail["days"][0]["date"] / "cctv1.cn.json").read_text(encoding="utf-8"))
        self.assertEqual(frag["schema"], "cnepg/programmes/v1")


if __name__ == "__main__":
    unittest.main(verbosity=1)
