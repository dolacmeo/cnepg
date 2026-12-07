#!/usr/bin/env python3
"""刮削 CLI 契约与音乐 v2 契约的离线单测（不联网、不访问任何源）。

覆盖：
  * cnepg/music/v1 与 v2 的字段形状（v2 的 lyrics / cover{url,source,license} / sources[].license）
  * 幂等：同一输入两次运行，除 generatedAt 外字节一致
  * --json 运行报告的形状与退出码（0 成功 / 1 所有源都失败）
  * LRC 解析与封面许可取值
  * 影视（cnepg/video/v1）的合并与 run 报告
运行：python scripts/test_scrape_contract.py
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "adapters"))

import lyrics_sources as LYRICS  # noqa: E402
import scrape_music as MUSIC  # noqa: E402
import scrape_video as VIDEO  # noqa: E402


def fake_results():
    """两个假的源：itunes 带封面，netease 带同一首的另一个 id（用于 sources 合并）。"""
    return {
        "itunes": [{"kind": "track", "title": "晴天", "artists": ["周杰伦"], "album": "叶惠美",
                    "year": 2003, "provider": "itunes", "provider_id": "1", "cover": "https://img.example/cover.jpg"}],
        "netease": [{"kind": "track", "title": "晴天", "artists": ["周杰伦"], "album": "叶惠美",
                     "year": 2003, "provider": "netease", "provider_id": "2", "cover": None}],
    }


def fake_lyrics(*_a, **_kw):
    return {"format": "lrc", "synced": True,
            "lines": [{"at": 0.0, "text": "故事的小黄花"}], "source": "lrclib", "license": "none-declared"}


class LyricsTests(unittest.TestCase):
    def test_parse_lrc(self):
        text = "[00:01.50]第一行\n[00:12.00][00:20.00]重复标签\n[无标签行]\n"
        lines = LYRICS.parse_lrc(text)
        self.assertEqual([ln["at"] for ln in lines], [1.5, 12.0, 20.0])
        self.assertEqual(lines[0]["text"], "第一行")
        self.assertEqual(lines[1]["text"], lines[2]["text"])

    def test_license_vocabulary(self):
        self.assertEqual(MUSIC.S.license_of("musicbrainz"), "cc0-1.0")
        self.assertEqual(MUSIC.S.license_of("itunes"), "source-terms")
        self.assertEqual(MUSIC.S.license_of("unknown-source"), "none-declared")
        self.assertEqual(MUSIC.cover_license({"_cover_source": "coverart"}), "owner-copyright")
        self.assertEqual(MUSIC.cover_license({"_cover_source": "itunes"}), "source-terms")
        self.assertEqual(MUSIC.cover_license({}), "none-declared")


class ContractShapeTests(unittest.TestCase):
    def setUp(self):
        self.results = fake_results()
        self.items = MUSIC.merge("track", "晴天", self.results, artist="周杰伦")

    def test_v1_shape(self):
        doc = MUSIC.doc_v1("track", "晴天", self.results, {}, self.items)
        self.assertEqual(doc["schema"], "cnepg/music/v1")
        self.assertEqual(sorted(doc["providers"]), ["itunes", "netease"])
        item = doc["items"][0]
        self.assertEqual(item["title"], "晴天")
        self.assertIsInstance(item["cover"], str)
        self.assertNotIn("lyrics", item)
        self.assertEqual(set(item["sources"][0]), {"provider", "id"})

    def test_v2_shape(self):
        MUSIC.enrich("track", self.items, 5, {})
        doc = MUSIC.doc_v2("track", "晴天", self.results, {}, self.items)
        self.assertEqual(doc["schema"], "cnepg/music/v2")
        item = doc["items"][0]
        self.assertEqual(item["cover"]["url"], "https://img.example/cover.jpg")
        self.assertEqual(item["cover"]["source"], "itunes")
        self.assertEqual(item["cover"]["license"], "source-terms")
        self.assertEqual(set(item["cover"]), {"url", "source", "license"})
        self.assertEqual(item["lyrics"]["format"], "lrc")
        self.assertTrue(item["lyrics"]["synced"])
        self.assertEqual(item["lyrics"]["source"], "lrclib")
        self.assertIn("license", item["lyrics"])
        self.assertEqual({s["license"] for s in item["sources"]}, {"source-terms"})
        for s in item["sources"]:
            self.assertEqual(set(s), {"provider", "id", "license"})

    def test_v2_omits_lyrics_when_absent(self):
        # 未 enrich 时没有歌词：v2 省略该字段（不写 null）
        items = MUSIC.merge("track", "晴天", self.results, artist=None)
        doc = MUSIC.doc_v2("track", "晴天", self.results, {}, items)
        self.assertNotIn("lyrics", doc["items"][0])
        self.assertEqual(doc["items"][0]["cover"]["license"], "source-terms")

    def test_v2_without_results_has_no_lyrics(self):
        items = MUSIC.merge("track", "不存在", {}, artist=None)
        doc = MUSIC.doc_v2("track", "不存在", {}, {}, items)
        self.assertEqual(doc["items"], [])


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cnepg-scrape-"))
        self._providers = MUSIC.S.PROVIDERS
        self._lyrics = LYRICS.lyrics_for
        MUSIC.S.PROVIDERS = {"itunes": lambda q, kind="track", limit=5: fake_results()["itunes"],
                             "netease": lambda q, kind="track", limit=5: fake_results()["netease"]}
        LYRICS.lyrics_for = fake_lyrics
        MUSIC.BREAKER = MUSIC.CORE.Breaker(threshold=2, cooldown=180)
        MUSIC.LYRICS_BREAKER = MUSIC.CORE.Breaker(threshold=3, cooldown=300)

    def tearDown(self):
        MUSIC.S.PROVIDERS = self._providers
        LYRICS.lyrics_for = self._lyrics

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        old = sys.argv
        sys.argv = ["scrape_music.py", *argv]
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = MUSIC.main()
        finally:
            sys.argv = old
        return rc, out.getvalue(), err.getvalue()

    def test_json_report_and_exit_zero(self):
        rc, out, _ = self.run_main(["--kind", "track", "--q", "晴天", "--out", str(self.tmp), "--json"])
        self.assertEqual(rc, 0)
        report = json.loads(out)
        self.assertEqual(report["schema"], "cnepg/scrape/v1")
        self.assertEqual(report["tool"], "scrape_music")
        self.assertEqual(report["contract"], "v2")
        job = report["jobs"][0]
        self.assertEqual(job["schema"], "cnepg/music/v2")
        self.assertEqual(job["items"], 1)
        self.assertEqual(sorted(job["providers"]), ["itunes", "netease"])
        self.assertIn("breaker", report)
        self.assertTrue(Path(job["out"]).is_file())

    def test_idempotent_except_generated_at(self):
        argv = ["--kind", "track", "--q", "晴天", "--out", str(self.tmp), "--json", "--no-enrich"]
        self.run_main(argv)
        path = self.tmp / "music" / "track" / "晴天.json"
        first = path.read_bytes()
        self.run_main(argv)
        second = path.read_bytes()
        self.assertEqual(len(first), len(second))
        a, b = json.loads(first), json.loads(second)
        a.pop("generatedAt")
        b.pop("generatedAt")
        self.assertEqual(a, b)

    def test_exit_one_when_all_providers_fail(self):
        def boom(*_a, **_kw):
            raise OSError("network down")
        MUSIC.S.PROVIDERS = {"itunes": boom, "netease": boom}
        rc, out, _ = self.run_main(["--kind", "track", "--q", "x", "--out", str(self.tmp), "--json", "--no-enrich"])
        self.assertEqual(rc, 1)
        report = json.loads(out)
        self.assertEqual(report["jobs"][0]["providers"], [])
        self.assertIn("itunes", report["jobs"][0]["errors"])

    def test_v1_contract_still_written(self):
        rc, _, _ = self.run_main(["--kind", "track", "--q", "晴天", "--out", str(self.tmp), "--contract", "v1", "--quiet"])
        self.assertEqual(rc, 0)
        doc = json.loads((self.tmp / "music" / "track" / "晴天.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "cnepg/music/v1")
        self.assertIsInstance(doc["items"][0]["cover"], str)


    def _batch(self, text: str) -> str:
        p = Path(tempfile.mkdtemp(prefix="cnepg-batch-")) / "q.tsv"
        p.write_text(text, encoding="utf-8")
        return str(p)

    def test_batch_malformed_returns_2(self):
        # 缺 TAB 的行必须报参数错误（2），不能抛 IndexError 变成 1
        bad = self._batch("track\t晴天\n坏行没有制表符\n")
        rc, out, err = self.run_main(["--batch", bad, "--out", str(self.tmp), "--json"])
        self.assertEqual(rc, 2)
        self.assertIn("需要 kind<TAB>query", err)
        self.assertEqual(out.strip(), "", "参数错误时不输出 JSON 报告")

    def test_batch_rejects_unknown_and_traversal_kind(self):
        for line in ("../evil\tx\n", "movie\t流浪地球\n", "track\t\n"):
            rc, _out, err = self.run_main(["--batch", self._batch(line), "--out", str(self.tmp), "--json"])
            self.assertEqual(rc, 2, line)
            self.assertTrue("kind" in err or "需要 kind" in err, err)
        # 恶意 kind 没有写出任何文件
        self.assertFalse(any((self.tmp / "music").rglob("*.json")))

    def test_batch_valid_runs_both_kinds(self):
        good = self._batch("track\t晴天\nalbum\t范特西\n")
        rc, out, _ = self.run_main(["--batch", good, "--out", str(self.tmp), "--json", "--no-enrich"])
        self.assertEqual(rc, 0)
        report = json.loads(out)
        self.assertEqual([j["kind"] for j in report["jobs"]], ["track", "album"])
        self.assertTrue((self.tmp / "music" / "track" / "晴天.json").is_file())
        self.assertTrue((self.tmp / "music" / "album" / "范特西.json").is_file())


class VideoTests(unittest.TestCase):
    def test_read_batch_whitelist(self):
        p = Path(tempfile.mkdtemp(prefix="cnepg-batch-")) / "q.tsv"
        p.write_text("anime\t葬送的芙莉莲\ntrack\t晴天\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            VIDEO.read_batch(str(p), {"movie", "tv", "anime"})
        p.write_text("anime\t葬送的芙莉莲\n", encoding="utf-8")
        self.assertEqual(VIDEO.read_batch(str(p), {"movie", "tv", "anime"}), [("anime", "葬送的芙莉莲")])

    def test_merge_and_doc(self):
        results = {"bangumi": [{"kind": "anime", "title": "葬送的芙莉莲", "year": 2023, "provider": "bangumi",
                                "provider_id": "9", "cover": "https://img.example/f.jpg", "summary": "勇者一行"}]}
        items = VIDEO.merge(results, "葬送的芙莉莲")
        doc = VIDEO.build_doc("anime", "葬送的芙莉莲", results, {}, items)
        self.assertEqual(doc["schema"], "cnepg/video/v1")
        self.assertEqual(doc["items"][0]["summary"], "勇者一行")
        self.assertEqual(set(doc["items"][0]["sources"][0]), {"provider", "id"})


if __name__ == "__main__":
    unittest.main(verbosity=1)
