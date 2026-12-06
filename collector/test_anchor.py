#!/usr/bin/env python3
"""collector/anchor.py 的离线单元测试（unittest，不联网）。

覆盖：地址拼装（标签锁定、不用 version.json 的 base）、本地检出优先、本地缺失时按 ref 从 CDN 回落并落盘缓存、
TTL 复用与 meta 记录、台标索引（logos-*.json）读取、CDN 关闭时的错误信息。
运行：python collector/test_anchor.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import anchor as A  # noqa: E402
import paths as P  # noqa: E402

REF = "20261206"
REGISTRY = {"schema": "cnrtinfos/v1", "channels": [{"id": "cctv1.cn", "number": "0000000001", "name": "CCTV-1 综合"}]}
LOGOS = {"schema": "cnrtinfos/logos/v1", "logos": {"0000000001": {"id": "cctv1.cn", "x256": "images/channels/x256/0000000001.png"}},
         "missing": ["0000000009"]}


def make_paths(base: Path, *, local: bool, cdn: str = P.DEFAULT_CDN) -> P.Paths:
    """base/repo 仓库 + base/cnrtinfos 锚点（local=True 时落一份名录与台标索引）。"""
    repo = base / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    anchor = base / "cnrtinfos"
    if local:
        (anchor / "dist").mkdir(parents=True, exist_ok=True)
        (anchor / "dist" / "cnrtinfos.json").write_text(json.dumps(REGISTRY), encoding="utf-8")
        for name in ("logos-tv.json", "logos-radio.json"):
            (anchor / "dist" / name).write_text(json.dumps(LOGOS), encoding="utf-8")
    return P.Paths(root=repo, rules_root=repo / "rules", anchor=anchor, cache_dir=None, out_dir=None,
                   ref=REF, cdn=cdn, ttl_hours=12.0)


class TestUrls(unittest.TestCase):
    def test_registry_and_logo_urls_are_tag_pinned(self):
        with tempfile.TemporaryDirectory() as t:
            p = make_paths(Path(t), local=False)
            self.assertEqual(p.registry_url, f"https://cdn.jsdelivr.net/gh/dolacmeo/cnrtinfos@{REF}/min/cnrtinfos.json")
            self.assertEqual(A.logo_url(p, "0000000001"),
                             f"https://cdn.jsdelivr.net/gh/dolacmeo/cnrtinfos@{REF}/images/channels/x256/0000000001.webp")
            self.assertNotIn("latest", p.registry_url)   # 日期标签锁定，禁止滚动标签
            self.assertEqual(p.anchor_cache.name, REF)

    def test_empty_cdn_means_local_only(self):
        with tempfile.TemporaryDirectory() as t:
            p = make_paths(Path(t), local=False, cdn="")
            self.assertEqual(p.cdn_base, "")
            self.assertFalse(p.registry_url.startswith("http") and "jsdelivr" in p.registry_url)


class TestLocalPriority(unittest.TestCase):
    def test_local_registry_wins_without_network(self):
        with tempfile.TemporaryDirectory() as t:
            p = make_paths(Path(t), local=True)
            with mock.patch.object(A, "_fetch", side_effect=AssertionError("不该联网")):
                doc = A.load_registry(p)
            self.assertEqual(doc["channels"][0]["id"], "cctv1.cn")
            self.assertEqual(A.ensure_registry(p), p.registry)

    def test_logo_numbers_from_local_index(self):
        with tempfile.TemporaryDirectory() as t:
            p = make_paths(Path(t), local=True)
            with mock.patch.object(A, "_fetch", side_effect=AssertionError("不该联网")):
                self.assertEqual(A.logo_numbers(p), {"0000000001"})


class TestCdnFallback(unittest.TestCase):
    def test_downloads_and_caches_when_local_missing(self):
        with tempfile.TemporaryDirectory() as t:
            p = make_paths(Path(t), local=False)
            payload = json.dumps(REGISTRY).encode("utf-8")
            with mock.patch.object(A, "_fetch", return_value=payload) as fetch:
                doc = A.load_registry(p)
                self.assertEqual(doc["channels"][0]["id"], "cctv1.cn")
                self.assertEqual(fetch.call_count, 1)
                cached = p.anchor_cache / "cnrtinfos.json"
                self.assertTrue(cached.is_file())
                meta = json.loads(Path(str(cached) + ".meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["url"], p.registry_url)
                # TTL 内再读不联网
                A.load_registry(p)
                self.assertEqual(fetch.call_count, 1)
                # refresh=True 强制刷新
                A.load_registry(p, refresh=True)
                self.assertEqual(fetch.call_count, 2)

    def test_cdn_off_and_no_local_raises(self):
        with tempfile.TemporaryDirectory() as t:
            p = make_paths(Path(t), local=False, cdn="")
            with self.assertRaises(A.AnchorError) as cm:
                A.load_registry(p)
            self.assertIn("CNRTINFOS_PATH", str(cm.exception))

    def test_unreachable_cdn_raises_anchor_error(self):
        with tempfile.TemporaryDirectory() as t:
            p = make_paths(Path(t), local=False)
            with mock.patch.object(A, "_fetch", side_effect=OSError("boom")):
                with self.assertRaises(A.AnchorError):
                    A.load_registry(p)

    def test_logo_index_falls_back_to_cdn(self):
        with tempfile.TemporaryDirectory() as t:
            p = make_paths(Path(t), local=False)
            with mock.patch.object(A, "_fetch", return_value=json.dumps(LOGOS).encode("utf-8")):
                self.assertEqual(A.logo_numbers(p), {"0000000001"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
