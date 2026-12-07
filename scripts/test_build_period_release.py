#!/usr/bin/env python3
"""build_period_release.py / release_tags.py / publish_bundle_branch.to_internal_layout 的离线单测（不联网、不访问 GitHub）。

覆盖：周期日期与标签计算（周标签 = 周一，如 2026-12-05 所在周 → w20261130）、缺日选择与标注、XMLTV 合并去重、
site tar 合并、清理规则、对外布局 → 内部布局还原。运行：python scripts/test_build_period_release.py
"""
from __future__ import annotations

import contextlib
import gzip
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.pop("GITHUB_TOKEN", None)

import build_period_release as bpr  # noqa: E402
from publish_bundle_branch import to_internal_layout, to_public_layout, verify_checksums  # noqa: E402
from release_tags import days_between, parse_legacy, parse_tag, period_range, plan_prune, tag  # noqa: E402
from validate_xmltv import validate  # noqa: E402


def xmltv(channels: dict[str, str], progs: list[tuple[str, str, str]]) -> bytes:
    """构造一份最小 XMLTV：channels = {id: 显示名}，progs = [(channel, start, stop)]。"""
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<tv generator-info-name="cnepg-test" source-info-url="https://example.test">']
    for cid, name in channels.items():
        out.append(f'  <channel id="{cid}"><display-name>{name}</display-name></channel>')
    for cid, start, stop in progs:
        out.append(f'  <programme start="{start} +0800" stop="{stop} +0800" channel="{cid}"><title>{cid} {start[8:10]}:{start[10:12]}</title></programme>')
    out.append("</tv>")
    return "\n".join(out).encode("utf-8")


def site_tar(path: Path, c_ids: list[str], days: list[str], marker: str) -> Path:
    """构造一份对外布局 site tar：c/<id>.json、d/<day>/<id>.json、a.json、s.json，内容都带 marker。"""
    with tarfile.open(path, "w:gz") as tf:
        def add(name: str, text: str):
            data = text.encode("utf-8")
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        for cid in c_ids:
            add(f"c/{cid}.json", json.dumps({"id": cid, "from": marker}))
            for d in days:
                add(f"d/{d}/{cid}.json", json.dumps({"id": cid, "date": d, "from": marker}))
        add("a.json", json.dumps({"channels": [], "from": marker}))
        add("s.json", json.dumps({"from": marker}))
    return path


class TagTests(unittest.TestCase):
    def test_week_tag_is_monday(self):
        # 覆盖 2026-11-30（一）至 2026-12-06（日）的一周，标签是 w20261130，不是 w20261201
        for d in (date(2026, 12, 5), date(2026, 11, 30), date(2026, 12, 6), date(2026, 12, 1)):
            self.assertEqual(tag("w", d), "w20261130", d)
        self.assertEqual(period_range("w", date(2026, 12, 5)), (date(2026, 11, 30), date(2026, 12, 6)))

    def test_month_and_year_tags(self):
        self.assertEqual(tag("m", date(2026, 12, 15)), "m20261201")
        self.assertEqual(period_range("m", date(2026, 12, 15)), (date(2026, 12, 1), date(2026, 12, 31)))
        self.assertEqual(period_range("m", date(2024, 2, 10)), (date(2024, 2, 1), date(2024, 2, 29)))   # 闰年
        self.assertEqual(tag("y", date(2026, 7, 1)), "y20260101")
        self.assertEqual(period_range("y", date(2026, 7, 1)), (date(2026, 1, 1), date(2026, 12, 31)))
        self.assertEqual(tag("d", date(2026, 12, 5)), "d20261205")
        self.assertEqual(len(list(days_between(*period_range("y", date(2024, 1, 1))))), 366)

    def test_parse_tags_and_legacy(self):
        self.assertEqual(parse_tag("w20261130"), ("w", date(2026, 11, 30)))
        self.assertIsNone(parse_tag("latest"))
        self.assertIsNone(parse_tag("x20261130"))
        self.assertEqual(parse_legacy("bundle-2026-12-05"), ("d", date(2026, 12, 5)))
        self.assertEqual(parse_legacy("archive-2026-12"), ("m", date(2026, 12, 1)))
        self.assertIsNone(parse_legacy("d20261205"))

    def test_default_date_for_schedules(self):
        now = datetime(2026, 12, 7, 0, 10)       # 周一 00:10 触发 → 刚结束的一周 = 11-30 … 12-06
        self.assertEqual(period_range("w", bpr.default_date("w", now)), (date(2026, 11, 30), date(2026, 12, 6)))
        self.assertEqual(period_range("m", bpr.default_date("m", datetime(2027, 1, 1, 0, 20))), (date(2026, 12, 1), date(2026, 12, 31)))
        self.assertEqual(period_range("y", bpr.default_date("y", datetime(2027, 1, 1, 0, 30))), (date(2026, 1, 1), date(2026, 12, 31)))

    def test_normalize_kind(self):
        self.assertEqual(bpr.normalize_kind("week"), "w")
        self.assertEqual(bpr.normalize_kind("month"), "m")
        self.assertEqual(bpr.normalize_kind("y"), "y")
        with self.assertRaises(ValueError):
            bpr.normalize_kind("daily")


class SourceSelectionTests(unittest.TestCase):
    def test_latest_covering_release_wins(self):
        avail = {date(2026, 12, 1): "d20261201", date(2026, 12, 2): "d20261202"}
        # 覆盖 12-01 的最新日版是 d20261202（窗口 12-01、12-02），其次才是 d20261201
        self.assertEqual(bpr.select_source(date(2026, 12, 1), avail), "d20261202")
        self.assertEqual(bpr.select_source(date(2026, 12, 2), avail), "d20261202")     # 没有 d20261203 → 退回 d20261202
        self.assertIsNone(bpr.select_source(date(2026, 12, 3), avail))                  # 缺日

    def test_missing_days_are_reported(self):
        days = list(days_between(date(2026, 11, 30), date(2026, 12, 6)))
        avail = {date(2026, 12, 1): "d20261201", date(2026, 12, 5): "d20261205"}
        plan = {d: bpr.select_source(d, avail) for d in days}
        missing = [d.isoformat() for d, s in plan.items() if s is None]
        # 11-30 由 d20261201（窗口 11-30、12-01）覆盖，12-04 由 d20261205 覆盖；12-02/12-03/12-06 没有任何日版覆盖
        self.assertEqual(missing, ["2026-12-02", "2026-12-03", "2026-12-06"])
        self.assertEqual(plan[date(2026, 12, 1)], "d20261201")     # 12-01 由 d20261201 自己覆盖（没有 d20261202）


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cnepg-period-"))
        self.days = [date(2026, 12, 1), date(2026, 12, 2)]

    def test_merge_prefers_latest_release_and_dedupes(self):
        # 日版 A（d20261202，窗口 12-01/12-02）与日版 B（d20261203，窗口 12-02/12-03）：
        # 12-02 两份都有同频道同开始时间 → 以后发布的 B 为准；12-01 只来自 A；B 独有频道 ch2 要并入；未被引用的 ch3 不输出
        a = xmltv({"ch1": "一", "ch3": "三"}, [("ch1", "20261201090000", "20261201100000"),
                                                ("ch1", "20261202100000", "20261202110000"),
                                                ("ch1", "20261202233000", "20261203003000")])
        b = xmltv({"ch1": "一", "ch2": "二"}, [("ch1", "20261202100000", "20261202103000"),
                                                ("ch2", "20261202080000", "20261202090000"),
                                                ("ch2", "20261203080000", "20261203090000")])
        docs = {"d20261202": a, "d20261203": b}
        plan = {date(2026, 12, 1): "d20261202", date(2026, 12, 2): "d20261203"}
        out = self.tmp / "e-20261201-20261202.xml.gz"
        stats = bpr.merge_xmltv(self.days, lambda d: (plan[d], docs[plan[d]]), out)
        text = gzip.decompress(out.read_bytes()).decode("utf-8")
        self.assertEqual(stats["programmes"], 3)                    # 12-01 ×1（A）+ 12-02 ×2（B：ch1 10:00、ch2 08:00）
        self.assertEqual(stats["overlapsDropped"], 0)
        self.assertEqual(stats["channels"], 2)                      # ch1、ch2；ch3 没有节目，不输出
        self.assertEqual(text.count("<programme "), 3)
        self.assertNotIn("<channel id=\"ch3\"", text)
        self.assertIn("<channel id=\"ch2\"", text)
        self.assertEqual(text.count('start="20261202100000'), 1)
        self.assertNotIn("20261202233000", text)                    # A 的 23:30 档属于 12-02，但 12-02 整日以 B 为准
        self.assertTrue(text.index("<channel ") < text.index("<programme "))
        self.assertTrue(validate(out)[0].startswith("OK"))

    def test_merge_drops_cross_day_overlap(self):
        a = xmltv({"ch1": "一"}, [("ch1", "20261201233000", "20261202003000")])
        b = xmltv({"ch1": "一"}, [("ch1", "20261202000000", "20261202010000")])
        plan = {date(2026, 12, 1): "d20261202", date(2026, 12, 2): "d20261203"}
        docs = {"d20261202": a, "d20261203": b}
        stats = bpr.merge_xmltv(self.days, lambda d: (plan[d], docs[plan[d]]), self.tmp / "x.xml.gz")
        self.assertEqual((stats["programmes"], stats["overlapsDropped"]), (1, 1))
        self.assertTrue(validate(self.tmp / "x.xml.gz")[0].startswith("OK"))

    def test_merge_marks_missing_days(self):
        a = xmltv({"ch1": "一"}, [("ch1", "20261201090000", "20261201100000")])
        stats = bpr.merge_xmltv(self.days, lambda d: ("d20261202", a) if d == date(2026, 12, 1) else None, self.tmp / "y.xml.gz")
        self.assertEqual(stats["missingDays"], ["2026-12-02"])
        self.assertEqual(stats["daysUsed"], ["2026-12-01"])

    def test_merge_site(self):
        t1 = site_tar(self.tmp / "site-20261202.tar.gz", ["ch1"], ["2026-12-01", "2026-12-02"], "A")
        t2 = site_tar(self.tmp / "site-20261203.tar.gz", ["ch1", "ch2"], ["2026-12-02", "2026-12-03"], "B")
        tars = {"d20261202": t1, "d20261203": t2}
        plan = {date(2026, 12, 1): "d20261202", date(2026, 12, 2): "d20261203"}
        out = self.tmp / "s-20261201-20261202.tar.gz"
        stats = bpr.merge_site(self.days, lambda d: (plan[d], tars[plan[d]]) if d in plan else None, out)
        got = {}
        with tarfile.open(out) as tf:
            for m in tf.getmembers():
                got[m.name] = json.loads(tf.extractfile(m).read())["from"]
        self.assertEqual(sorted(got), ["a.json", "c/ch1.json", "c/ch2.json", "d/2026-12-01/ch1.json", "d/2026-12-02/ch1.json", "d/2026-12-02/ch2.json", "s.json"])
        self.assertEqual(got["d/2026-12-01/ch1.json"], "A")        # 该日只有 A 覆盖
        self.assertEqual(got["d/2026-12-02/ch1.json"], "B")        # 同日以后发布的日版为准
        self.assertEqual(got["c/ch1.json"], "B")                   # c/、a.json、s.json 取最新日
        self.assertEqual(got["a.json"], "B")
        self.assertEqual(stats["files"], 7)


class PruneTests(unittest.TestCase):
    def test_keep_counts_per_kind(self):
        tags = ["latest", "y20250101", "y20240101", "v1.0"]
        tags += [f"d202612{d:02d}" for d in range(1, 11)]           # 10 个日版 → 保留最近 7 个
        tags += [f"w2026{m:02d}01" for m in range(1, 7)]                # 6 个月… 这里当作周版标签 w2026MM01 → 保留 4 个
        tags += [f"m2025{m:02d}01" for m in range(1, 13)] + ["m20260101"]   # 13 个月版 → 保留 12 个
        delete = plan_prune(tags)
        self.assertEqual([t for t in delete if t.startswith("d")], [f"d202612{d:02d}" for d in range(1, 4)])
        self.assertEqual([t for t in delete if t.startswith("w")], ["w20260101", "w20260201"])
        self.assertEqual([t for t in delete if t.startswith("m")], ["m20250101"])
        self.assertNotIn("latest", delete)
        self.assertNotIn("y20240101", delete)                       # 年版长期保留
        self.assertNotIn("v1.0", delete)                            # 未知命名不动

    def test_legacy_tags(self):
        # 新标签已存在 → 旧的是重复，删；日版旧标签早于保留窗口 → 删；月封存旧标签无新标签 → 保留等改名
        tags = ["latest", "d20261205", "bundle-2026-12-05", "bundle-2026-12-01", "archive-2026-11", "m20261101", "archive-2026-12"]
        tags += [f"d202612{d:02d}" for d in range(6, 12)]           # 保留窗口 12-05 … 12-11
        delete = plan_prune(tags)
        self.assertIn("bundle-2026-12-05", delete)
        self.assertIn("bundle-2026-12-01", delete)
        self.assertIn("archive-2026-11", delete)
        self.assertNotIn("archive-2026-12", delete)
        self.assertNotIn("latest", delete)


class InternalLayoutTests(unittest.TestCase):
    def test_public_to_internal_roundtrip_verifies(self):
        tmp = Path(tempfile.mkdtemp(prefix="cnepg-layout-"))
        b = tmp / "bundle"
        (b / "site" / "ch").mkdir(parents=True)
        (b / "site" / "d" / "2026-12-04").mkdir(parents=True)
        (b / "guide-d0.xml.gz").write_bytes(gzip.compress(b"<tv/>"))
        (b / "guide-d1.xml.gz").write_bytes(gzip.compress(b"<tv/>"))
        (b / "guide-110000.xml.gz").write_bytes(gzip.compress(b"<tv/>"))
        (b / "site" / "index.json").write_text(json.dumps({"generatedAt": "x", "channels": [{"id": "a", "now": {"s": "1"}}]}))
        (b / "site" / "all.json").write_text('{"ok":1}')
        (b / "site" / "ch" / "a.json").write_text('{"id":"a"}')
        (b / "site" / "d" / "2026-12-04" / "a.json").write_text('{"id":"a","d":"2026-12-04"}')
        (b / "manifest.json").write_text('{"D":"2026-12-05"}')
        (b / "coverage.json").write_text('{"attempted":1}')
        (b / "corrections.json").write_text("[]")
        pub = tmp / "public"
        to_public_layout(b, pub)
        back = tmp / "internal"
        groups = to_internal_layout(pub, back, "2026-12-05")
        for rel in ("guide-d0.xml.gz", "guide-d1.xml.gz", "guide-110000.xml.gz", "site/index.json", "site/all.json",
                    "site/ch/a.json", "site/d/2026-12-04/a.json", "manifest.json", "coverage.json", "corrections.json", "checksums.json"):
            self.assertTrue((back / rel).exists(), rel)
        self.assertFalse((back / "e.xml").exists())
        self.assertEqual(groups.get("checksums"), 1)
        n, bad = verify_checksums(back)
        self.assertEqual(bad, [])
        self.assertEqual(n, 10)
        sums = json.loads((back / "checksums.json").read_text(encoding="utf-8"))
        self.assertEqual(sums["schema"], "cnepg/checksums/v1")
        self.assertTrue(sums["files"]["site/index.json"]["normalized"])



class InternalPackageTests(unittest.TestCase):
    """周期内部布局包（E-4）：server-data-<起>-<止>.tar.gz 的合并与去重。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cnepg-internal-"))

    def _tar(self, path: Path, members: dict[str, str]) -> Path:
        with tarfile.open(path, "w:gz") as tf:
            for name, text in members.items():
                data = text.encode("utf-8")
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
        return path

    def test_merge_internal_dedupes_and_prefers_later(self):
        a = self._tar(self.tmp / "a.tar.gz", {"2026-12-01/site/d/2026-12-01/x.cn.json": "A",
                                              "2026-12-01/site/index.json": "A-index"})
        b = self._tar(self.tmp / "b.tar.gz", {"2026-12-02/site/d/2026-12-02/x.cn.json": "B",
                                              "2026-12-01/site/index.json": "B-index"})
        docs = {"d20261202": a, "d20261203": b}
        plan = {date(2026, 12, 1): "d20261202", date(2026, 12, 2): "d20261203"}
        out = self.tmp / "server-data-20261201-20261202.tar.gz"
        stats = bpr.merge_internal([date(2026, 12, 1), date(2026, 12, 2)], lambda d: (plan[d], docs[plan[d]]), out)
        got = {}
        with tarfile.open(out) as tf:
            members = tf.getmembers()
            for m in members:
                got[m.name] = tf.extractfile(m).read().decode("utf-8")
        self.assertEqual(stats["bundles"], 2)
        self.assertEqual(stats["files"], 3)
        names = [m.name for m in members]
        self.assertEqual(len(names), len(set(names)), "同一路径只出现一次")
        self.assertEqual(got["2026-12-01/site/index.json"], "B-index", "后发布的日版覆盖同名文件")
        self.assertEqual(got["2026-12-01/site/d/2026-12-01/x.cn.json"], "A")
        self.assertEqual(got["2026-12-02/site/d/2026-12-02/x.cn.json"], "B")

    def test_cli_offline_week_emits_internal_package(self):
        releases = self.tmp / "releases"

        def add_member(tf, name: str, payload: bytes) -> None:
            ti = tarfile.TarInfo(name)
            ti.size = len(payload)
            tf.addfile(ti, io.BytesIO(payload))

        def daily(compact: str, days: list[str]) -> Path:
            d = releases / ("d" + compact)
            d.mkdir(parents=True)
            rows = ['<?xml version="1.0" encoding="UTF-8"?>', "<tv>"]
            rows += ['  <programme start="%s090000 +0800" stop="%s100000 +0800" channel="x.cn"><title>t</title></programme>'
                     % (day.replace("-", ""), day.replace("-", "")) for day in days]
            rows += ["</tv>", ""]
            (d / "e.xml.gz").write_bytes(gzip.compress("\n".join(rows).encode("utf-8")))
            iso = "%s-%s-%s" % (compact[:4], compact[4:6], compact[6:])
            (d / "coverage.json").write_text(json.dumps({"D": iso, "window": days, "attempted": 1,
                                                         "withDataAnyFace": 1, "publishable": 1}), encoding="utf-8")
            (d / "manifest.json").write_text(json.dumps({"schema": "cnepg/bundle/v1", "D": iso, "sources": ["x-zh"]}),
                                             encoding="utf-8")
            with tarfile.open(d / ("site-%s.tar.gz" % compact), "w:gz") as tf:
                add_member(tf, "a.json", b"{}")
                add_member(tf, "s.json", b"{}")
                for day in days:
                    add_member(tf, "d/%s/x.cn.json" % day, json.dumps({"id": "x.cn", "date": day}).encode("utf-8"))
            with tarfile.open(d / ("server-data-%s.tar.gz" % compact), "w:gz") as tf:
                for day in days:
                    add_member(tf, "%s/site/index.json" % day, json.dumps({"channels": []}).encode("utf-8"))
                    add_member(tf, "%s/site/d/%s/x.cn.json" % (day, day), json.dumps({"id": "x.cn"}).encode("utf-8"))
                    add_member(tf, "%s/manifest.json" % day, json.dumps({"D": day}).encode("utf-8"))
                    add_member(tf, "%s/checksums.json" % day, json.dumps({"files": {}}).encode("utf-8"))
            return d

        daily("20261202", ["2026-12-01", "2026-12-02"])
        daily("20261201", ["2026-11-30", "2026-12-01"])
        out = self.tmp / "out"
        argv = ["build_period_release.py", "--kind", "week", "--date", "20261205",
                "--out", str(out), "--releases-dir", str(releases), "--skip-validate"]
        buf = io.StringIO()
        old = sys.argv
        sys.argv = argv
        try:
            with contextlib.redirect_stdout(buf):
                rc = bpr.main()
        finally:
            sys.argv = old
        self.assertEqual(rc, 0, buf.getvalue())
        internal = out / "server-data-20261130-20261206.tar.gz"
        self.assertTrue(internal.is_file(), "周版应附带内部布局包")
        with tarfile.open(internal) as tf:
            names = [m.name for m in tf.getmembers() if m.isfile()]
        self.assertTrue(any(n.startswith("2026-12-02/site/index.json") for n in names))
        self.assertTrue(any(n.startswith("2026-12-01/site/index.json") for n in names))
        self.assertEqual(len(names), len(set(names)), "合并后同名条目去重")
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["serverData"]["asset"], "server-data-20261130-20261206.tar.gz")
        self.assertEqual(manifest["serverData"]["bundles"], 2)
        sums = json.loads((out / "checksums.json").read_text(encoding="utf-8"))
        self.assertIn("server-data-20261130-20261206.tar.gz", sums["files"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
