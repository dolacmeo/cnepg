#!/usr/bin/env python3
"""build_bundle.py 的离线单测（E-10）：未来日分片（D+1 … D+6）只增文件，不改归档窗口。

不联网、不读真实名录：SITE / DIST / WINDOW / 注册表全部打桩，产物写临时目录。
运行：python scripts/test_build_bundle.py
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import build_bundle as BU  # noqa: E402
import site_common as SC  # noqa: E402

D = "2026-12-05"
WINDOW = {"faces": {"publishableTiers": ["official"],
                   "sourceTier": {"cntv-zh": "official", "tvmao-zh": "commercial", "only-zh": "official"},
                   "overrides": {}},
          "idempotency": {"rule": "同一输入两次生成除 generatedAt 外字节一致"}}
REGISTRY = [{"id": "cctv1.cn", "number": "0000000001", "name": "CCTV-1 综合", "aliases": ["CCTV1"],
            "mediaType": "tv", "level": "central", "status": "active",
            "region": {"province": "中央", "gb": "000000"}, "frequencies": []},
           {"id": "tvsrc.cn", "number": "0000000002", "name": "商业源频道", "aliases": [],
            "mediaType": "tv", "level": "central", "status": "active",
            "region": {"province": "中央", "gb": "000000"}, "frequencies": []},
           {"id": "onlyfuture.cn", "number": "0000000003", "name": "只有未来日", "aliases": [],
            "mediaType": "tv", "level": "central", "status": "active",
            "region": {"province": "中央", "gb": "000000"}, "frequencies": []}]


def prog(date: str, hour: int, title: str, source: str = "cntv-zh") -> dict:
    return {"schema": "cnepg/programmes/v1", "id": "cctv1.cn", "date": date, "timezone": "Asia/Shanghai",
            "source": source, "programmes": [
                {"s": f"{date}T{hour:02d}:00:00+08:00", "e": f"{date}T{hour + 1:02d}:00:00+08:00", "title": title}]}


class BuildBundleFutureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cnepg-bundle-"))
        self.site = self.tmp / "site"
        self.dist = self.tmp / "dist"
        (self.site / "d").mkdir(parents=True)
        (self.site / "manifest.json").write_text(json.dumps({"schema": "cnepg/site/v1",
                                                            "generatedAt": "2026-12-05T02:00:00+08:00"}), encoding="utf-8")
        self.window = self.tmp / "window.json"
        self.window.write_text(json.dumps(WINDOW), encoding="utf-8")
        # 窗口两天：cctv1 有数据；tvsrc 是商业源（非公开面）；未来日 12-06 … 12-11；12-12 超出 D+6
        self.write_day("2026-12-04", "cctv1.cn", ["朝闻天下"], "cntv-zh", 6)
        self.write_day("2026-12-05", "cctv1.cn", ["新闻联播", "天气预报"], "cntv-zh", 19)
        self.write_day("2026-12-05", "tvsrc.cn", ["商业节目"], "tvmao-zh", 8)
        for k in range(1, 7):
            day = f"2026-12-{5 + k:02d}"
            self.write_day(day, "cctv1.cn", [f"未来{k}"], "cntv-zh", 9)
        self.write_day("2026-12-12", "cctv1.cn", ["太远"], "cntv-zh", 9)
        self.write_day("2026-12-07", "onlyfuture.cn", ["只有未来"], "only-zh", 9)
        (self.site / "all.json").write_text(json.dumps({"schema": "cnepg/search/v1", "count": 3, "items": []}),
                                            encoding="utf-8")
        self._orig = (BU.SITE, BU.DIST, BU.ROOT, BU.WINDOW, BU.A, BU.PATHS, SC._PATHS, SC._LOGO_NUMBERS)
        BU.SITE, BU.DIST, BU.ROOT = self.site, self.dist, self.tmp
        BU.WINDOW = self.window
        BU.PATHS = self.tmp
        BU.A = SimpleNamespace(load_registry=lambda _p: {"channels": REGISTRY})
        SC._PATHS = SimpleNamespace(logo_dir=self.tmp / "logos", cdn="", ref="20261206")
        SC._LOGO_NUMBERS = set()
        (self.tmp / "logos").mkdir()
        self.bundle = self.dist / "bundle" / D

    def tearDown(self):
        BU.SITE, BU.DIST, BU.ROOT, BU.WINDOW, BU.A, BU.PATHS, SC._PATHS, SC._LOGO_NUMBERS = self._orig

    def write_day(self, day: str, cid: str, titles, source: str, hour: int) -> None:
        ddir = self.site / "d" / day
        ddir.mkdir(parents=True, exist_ok=True)
        payload = {"schema": "cnepg/programmes/v1", "id": cid, "date": day, "timezone": "Asia/Shanghai",
                   "source": source,
                   "programmes": [{"s": f"{day}T{hour + i:02d}:00:00+08:00",
                                   "e": f"{day}T{hour + i + 1:02d}:00:00+08:00", "title": t} for i, t in enumerate(titles)]}
        (ddir / f"{cid}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def run_main(self, *argv: str) -> dict:
        out = io.StringIO()
        old = sys.argv
        sys.argv = ["build_bundle.py", "--date", D, *argv]
        try:
            with contextlib.redirect_stdout(out):
                rc = BU.main()
        finally:
            sys.argv = old
        self.assertEqual(rc, 0, out.getvalue())
        text = out.getvalue()
        start = text.find("{")
        self.assertGreaterEqual(start, 0, text)
        return json.loads(text[start:])

    def test_future_shards_added_but_window_unchanged(self):
        summary = self.run_main()
        self.assertTrue(summary["bundle"].endswith(D))
        manifest = json.loads((self.bundle / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["window"], ["2026-12-04", "2026-12-05"], "归档窗口不变")
        self.assertEqual(manifest["futureDays"], [f"2026-12-{5 + k:02d}" for k in range(1, 7)],
                         "D+1 … D+6 有分片的日期")
        # 窗口分片 + 未来日分片都存在
        for day in ("2026-12-04", "2026-12-05", "2026-12-06", "2026-12-11"):
            self.assertTrue((self.bundle / "site" / "d" / day / "cctv1.cn.json").is_file(), day)
        self.assertFalse((self.bundle / "site" / "d" / "2026-12-12").exists(), "超出 D+6 不带")
        self.assertFalse((self.bundle / "site" / "d" / "2026-12-07" / "onlyfuture.cn.json").exists(),
                         "未来日频道也必须在窗口里有数据（与 ch/ 对齐）")
        self.assertFalse((self.bundle / "site" / "d" / "2026-12-05" / "tvsrc.cn.json").exists(),
                         "非 publishable 源不进公开面")
        # ch.days：两天窗口 + 六个未来日，未来日带 future: true
        ch = json.loads((self.bundle / "site" / "ch" / "cctv1.cn.json").read_text(encoding="utf-8"))
        self.assertEqual(len(ch["days"]), 8)
        for entry in ch["days"][2:]:
            self.assertTrue(entry["future"])
            self.assertEqual(entry["count"], 1)
            self.assertEqual(entry["source"], "cntv-zh")
        self.assertEqual(ch["days"][-1]["date"], "2026-12-11")
        # index.json 的 window / days 仍是窗口两天
        idx = json.loads((self.bundle / "site" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(idx["window"]["days"], ["2026-12-04", "2026-12-05"])
        self.assertEqual(idx["days"], ["2026-12-04", "2026-12-05"])
        self.assertEqual(idx["coverage"]["channelsWithProgrammes"], 1)
        self.assertEqual(len(idx["channels"]), 1)
        # coverage 只统计窗口（未来日不改变 attempted / publishable / bySource）
        cov = json.loads((self.bundle / "coverage.json").read_text(encoding="utf-8"))
        self.assertEqual(cov["attempted"], 3)
        self.assertEqual(cov["publishable"], 1)
        self.assertEqual(cov["bySourceProgrammes"], {"cntv-zh": 3, "tvmao-zh": 1})
        self.assertEqual(cov["collectionOnly"], ["tvsrc.cn"])

    def test_future_shards_are_in_checksums(self):
        self.run_main()
        sums = json.loads((self.bundle / "checksums.json").read_text(encoding="utf-8"))
        for day in ("2026-12-06", "2026-12-11"):
            self.assertIn(f"site/d/{day}/cctv1.cn.json", sums["files"])
        self.assertNotIn("site/d/2026-12-12/cctv1.cn.json", sums["files"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
