#!/usr/bin/env python3
"""验收：merge_channel（单源直通 / 缺口补位 / 同档冲突 / 主源完整 / 重叠裁剪 / 缺口保留）、
compute_corrections 三类差异、bump_revision append-only、parse_priority。运行：python scripts/test_merge_sources.py"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import merge_sources as M  # noqa: E402

DAY = "2026-12-04"
PRI = {"cnr-cn": 1, "cntv-zh": 2, "csztv-cn": 2, "tvmao-zh": 3, "cnrtv-cn": 8}


def T(hhmm: str, day: str = DAY) -> str:
    h, m = hhmm.split(":")
    if h == "24":
        day = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        h = "00"
    return f"{day}T{h}:{m}:00+08:00"


def P(s, e, title, day=DAY):
    return {"s": T(s, day), "e": T(e, day), "title": title}


def shape(progs):
    """(起点, 终点, padded) 列表，跨零点的终点记作 24:00，便于断言。"""
    return [(p["s"][11:16], p["e"][11:16] if p["e"][:10] == DAY else "24:00", p.get("padded")) for p in progs]


class MergeChannelTest(unittest.TestCase):
    def test_single_source_passthrough(self):
        rows = [P("08:00", "09:00", "A"), P("09:00", "10:00", "B"), P("10:00", "11:00", "C")]
        other_day = [P("08:00", "09:00", "别日的档", day="2026-12-05")]
        progs, conflicts, pads = M.merge_channel(DAY, {"cntv-zh": rows + other_day}, PRI)
        self.assertEqual(progs, rows)  # 原样直通，且只含该日
        self.assertEqual((conflicts, pads), ([], []))
        self.assertEqual(M.primary_source(DAY, {"cntv-zh": rows}, PRI), "cntv-zh")

    def test_primary_gap_padded_by_secondary(self):
        primary = [P("06:00", "08:00", "早间"), P("12:00", "14:00", "午间")]
        secondary = [P("06:00", "08:00", "早间"), P("08:00", "10:00", "B"), P("10:00", "12:00", "C"),
                     P("12:00", "14:00", "午间"), P("14:00", "16:00", "D")]
        progs, conflicts, pads = M.merge_channel(DAY, {"cntv-zh": primary, "tvmao-zh": secondary}, PRI, channel_id="cctv1.cn")
        self.assertEqual(shape(progs), [("06:00", "08:00", None), ("08:00", "10:00", "tvmao-zh"),
                                        ("10:00", "12:00", "tvmao-zh"), ("12:00", "14:00", None),
                                        ("14:00", "16:00", "tvmao-zh")])
        self.assertEqual(conflicts, [])  # 同起点同标题不算冲突
        self.assertEqual([(p["s"][11:16], p["e"][11:16], p["source"]) for p in pads],
                         [("08:00", "10:00", "tvmao-zh"), ("10:00", "12:00", "tvmao-zh"), ("14:00", "16:00", "tvmao-zh")])

    def test_optional_fields_pass_through(self):
        """desc / category / rating 是可选字段（契约 §5）：有则带上、无则省略，补位档同样保留。"""
        primary = [P("08:00", "09:00", "A"),
                   {**P("09:00", "10:00", "B"), "desc": "简介", "category": "新闻", "rating": "PG"},
                   {**P("10:00", "11:00", "C"), "desc": ""}]
        secondary = [{**P("11:00", "12:00", "D"), "desc": "补位简介", "category": "纪录"}]
        progs, _, _ = M.merge_channel(DAY, {"cntv-zh": primary, "tvmao-zh": secondary}, PRI)
        self.assertEqual(progs[1]["desc"], "简介")
        self.assertEqual(progs[1]["category"], "新闻")
        self.assertEqual(progs[1]["rating"], "PG")
        self.assertNotIn("desc", progs[2], "空字符串不落盘")
        self.assertEqual(progs[3]["padded"], "tvmao-zh")
        self.assertEqual(progs[3]["desc"], "补位简介")
        self.assertEqual(progs[3]["category"], "纪录")

    def test_same_start_conflict_recorded(self):
        per_source = {"cntv-zh": [P("08:00", "08:30", "新闻直播间")],
                      "tvmao-zh": [P("08:00", "08:30", "新闻"), P("09:00", "09:30", "B")]}
        progs, conflicts, _ = M.merge_channel(DAY, per_source, PRI, channel_id="cctv1.cn")
        self.assertEqual(shape(progs), [("08:00", "08:30", None), ("09:00", "09:30", "tvmao-zh")])
        self.assertEqual(conflicts, [{"channel_id": "cctv1.cn", "date": DAY, "start": T("08:00"),
                                      "winner_source": "cntv-zh", "loser_source": "tvmao-zh",
                                      "winner_title": "新闻直播间", "loser_title": "新闻"}])
        self.assertEqual(M.format_conflicts_tsv(conflicts).splitlines(),
                         ["channel_id\tdate\tstart\twinner_source\tloser_source\twinner_title\tloser_title",
                          f"cctv1.cn\t{DAY}\t{T('08:00')}\tcntv-zh\ttvmao-zh\t新闻直播间\t新闻"])
        # 优先级反转 → 胜者反转，冲突记录跟着反转
        progs2, conflicts2, _ = M.merge_channel(DAY, per_source, {"cntv-zh": 9, "tvmao-zh": 1}, channel_id="cctv1.cn")
        self.assertEqual(progs2[0]["title"], "新闻")
        self.assertEqual((conflicts2[0]["winner_source"], conflicts2[0]["loser_source"]), ("tvmao-zh", "cntv-zh"))

    def test_secondary_ignored_when_primary_complete(self):
        primary = [P("00:00", "06:00", "A"), P("06:00", "12:00", "B"), P("12:00", "18:00", "C"), P("18:00", "24:00", "D")]
        secondary = [P("00:00", "06:00", "A'"), P("03:00", "04:00", "X"), P("06:00", "12:00", "B"),
                     P("12:00", "18:00", "C"), P("18:00", "24:00", "D"), P("20:00", "21:00", "Y")]
        progs, conflicts, pads = M.merge_channel(DAY, {"cntv-zh": primary, "tvmao-zh": secondary}, PRI)
        self.assertEqual(progs, primary)  # 次源完全不进时间轴
        self.assertEqual(pads, [])
        self.assertEqual([(c["winner_title"], c["loser_title"]) for c in conflicts], [("A", "A'")])  # 但冲突不静默

    def test_overlap_clipping(self):
        # 主源内部重叠：前档裁到后档开始；同起点重复：前者丢弃（沿用现有规则）
        rows = [P("08:00", "09:00", "A"), P("08:30", "09:30", "B"), P("10:00", "11:00", "C"), P("10:00", "10:30", "C2")]
        progs, conflicts, pads = M.merge_channel(DAY, {"cnrtv-cn": rows}, PRI)
        self.assertEqual([(p["s"][11:16], p["e"][11:16], p["title"]) for p in progs],
                         [("08:00", "08:30", "A"), ("08:30", "09:30", "B"), ("10:00", "10:30", "C2")])
        self.assertEqual((conflicts, pads), ([], []))
        # 补进来的档裁到主源下一档开始
        progs, _, _ = M.merge_channel(DAY, {"cntv-zh": [P("10:00", "11:00", "主")], "tvmao-zh": [P("09:00", "10:30", "补")]}, PRI)
        self.assertEqual(shape(progs), [("09:00", "10:00", "tvmao-zh"), ("10:00", "11:00", None)])

    def test_gap_stays_gap(self):
        primary = [P("08:00", "09:00", "A"), P("12:00", "13:00", "B")]
        secondary = [P("09:30", "09:45", "S"), P("11:00", "12:30", "T")]
        progs, _, _ = M.merge_channel(DAY, {"cntv-zh": primary, "tvmao-zh": secondary}, PRI)
        self.assertEqual(shape(progs), [("08:00", "09:00", None), ("09:30", "09:45", "tvmao-zh"),
                                        ("11:00", "12:00", "tvmao-zh"), ("12:00", "13:00", None)])
        for a, b in zip(progs, progs[1:]):  # 无重叠、按 s 升序
            self.assertLessEqual(a["e"], b["s"])
        # 09:00–09:30 与 09:45–11:00 仍是缺口：没有插值、没有造节目

    def test_whole_day_from_secondary_and_three_sources(self):
        # 主源整天缺失：整天由次源提供，该日主源就是次源（无 padded）；更低的源只补次源留下的缺口
        per_source = {"cntv-zh": [], "tvmao-zh": [P("08:00", "10:00", "T1")],
                      "cnrtv-cn": [P("08:00", "10:00", "T1"), P("10:00", "12:00", "R1")]}
        self.assertEqual(M.primary_source(DAY, per_source, PRI), "tvmao-zh")
        progs, conflicts, pads = M.merge_channel(DAY, per_source, PRI)
        self.assertEqual(shape(progs), [("08:00", "10:00", None), ("10:00", "12:00", "cnrtv-cn")])
        self.assertEqual(conflicts, [])
        self.assertEqual(M.merge_channel(DAY, {"cntv-zh": []}, PRI), ([], [], []))
        self.assertIsNone(M.primary_source(DAY, {}, PRI))

    def test_fill_only_source_never_primary(self):
        # fill_only 源只补位：主源有档时补缺口；主源整天没有数据时也不单独成日
        community = [P("08:00", "09:00", "K1"), P("10:00", "12:00", "K2")]
        per_source = {"tvmao-zh": [P("08:00", "10:00", "T1"), P("12:00", "13:00", "T2")], "kuke31-xmltv": community}
        progs, conflicts, pads = M.merge_channel(DAY, per_source, PRI, fill_only={"kuke31-xmltv"})
        self.assertEqual(shape(progs), [("08:00", "10:00", None), ("10:00", "12:00", "kuke31-xmltv"), ("12:00", "13:00", None)])
        self.assertEqual(pads, [{"s": T("10:00"), "e": T("12:00"), "source": "kuke31-xmltv"}])
        self.assertEqual(M.primary_source(DAY, per_source, PRI, fill_only={"kuke31-xmltv"}), "tvmao-zh")
        # 只有 fill_only 源有数据：不产出（即便它优先级数字更小）
        only = {"kuke31-xmltv": community}
        self.assertEqual(M.merge_channel(DAY, only, {"kuke31-xmltv": 0}, fill_only={"kuke31-xmltv"}), ([], [], []))
        self.assertIsNone(M.primary_source(DAY, only, {"kuke31-xmltv": 0}, fill_only={"kuke31-xmltv"}))

    def test_unknown_source_ranks_last(self):
        per_source = {"mystery": [P("08:00", "09:00", "M")], "tvmao-zh": [P("08:00", "09:00", "T")]}
        progs, conflicts, _ = M.merge_channel(DAY, per_source, PRI)
        self.assertEqual(progs[0]["title"], "T")
        self.assertEqual(conflicts[0]["loser_source"], "mystery")


class CorrectionsTest(unittest.TestCase):
    def test_added_removed_changed(self):
        prev = [P("08:00", "09:00", "A"), P("09:00", "10:00", "B"), P("10:00", "11:00", "C")]
        new = [P("08:00", "09:00", "A2"), P("09:00", "10:30", "B"), P("11:00", "12:00", "D")]
        c = M.compute_corrections(prev, new)
        self.assertEqual(c["added"], [T("11:00")])
        self.assertEqual(c["removed"], [T("10:00")])
        self.assertEqual(c["changed"], [{"start": T("08:00"), "field": "title", "was": "A", "now": "A2"},
                                        {"start": T("09:00"), "field": "e", "was": T("10:00"), "now": T("10:30")}])

    def test_identical_and_padded_provenance(self):
        rows = [P("08:00", "09:00", "A")]
        self.assertEqual(M.compute_corrections(rows, list(rows)), {"added": [], "removed": [], "changed": []})
        new = [dict(rows[0], padded="tvmao-zh")]
        self.assertEqual(M.compute_corrections(rows, new)["changed"],
                         [{"start": T("08:00"), "field": "padded", "was": None, "now": "tvmao-zh"}])


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def make_bundle(root: Path) -> Path:
    (root / "site" / "d" / "2026-12-03").mkdir(parents=True)
    (root / "site" / "d" / "2026-12-03" / "x.cn.json").write_text('{"programmes":[]}', encoding="utf-8")
    (root / "guide-d1.xml.gz").write_bytes(b"\x1f\x8b-fake")
    (root / "corrections.json").write_bytes(b"[]")
    manifest = {"schema": "cnepg/bundle/v1", "D": "2026-12-04",
                "revisions": [{"version": 1, "at": "2026-12-04T11:30:00+08:00", "note": "first"}],
                "files": {"count": 3, "bytes": 0}}
    (root / "manifest.json").write_bytes(json.dumps(manifest).encode())
    M.recompute_checksums(root)
    return root


def snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): sha(p) for p in root.rglob("*") if p.is_file()}


class BumpRevisionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bundle = make_bundle(self.tmp / "2026-12-04")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_append_only_keeps_old_bytes(self):
        before = snapshot(self.bundle)
        old_manifest = (self.bundle / "manifest.json").read_bytes()
        corr = [{"id": "x.cn", "date": "2026-12-03", "added": [], "removed": [],
                 "changed": [{"start": T("08:00", "2026-12-03"), "field": "title", "was": "a", "now": "b"}]}]
        version = M.bump_revision(self.bundle, "re-pull D-1", corrections=corr, at="2026-12-05T03:30:00+08:00")
        self.assertEqual(version, 2)
        after = snapshot(self.bundle)
        for rel, h in before.items():  # 旧文件（除 manifest / checksums 两个索引）字节不变
            if rel not in ("manifest.json", "checksums.json"):
                self.assertEqual(after[rel], h, rel)
        self.assertEqual((self.bundle / "manifest-v1.json").read_bytes(), old_manifest)  # 旧 manifest 留有原样快照
        self.assertEqual(json.loads((self.bundle / "corrections-v2.json").read_bytes()), corr)
        manifest = json.loads((self.bundle / "manifest.json").read_bytes())
        self.assertEqual(manifest["revisions"], [{"version": 1, "at": "2026-12-04T11:30:00+08:00", "note": "first"},
                                                 {"version": 2, "at": "2026-12-05T03:30:00+08:00", "note": "re-pull D-1"}])
        payload = [p for p in self.bundle.rglob("*") if p.is_file()
                   and p.name not in ("manifest.json", "checksums.json")]
        self.assertEqual(manifest["files"], {"count": len(payload), "bytes": sum(p.stat().st_size for p in payload)})
        sums = json.loads((self.bundle / "checksums.json").read_bytes())
        self.assertEqual(set(sums["files"]), set(after) - {"checksums.json"})
        for rel in ("manifest.json", "corrections-v2.json", "guide-d1.xml.gz"):
            self.assertEqual(sums["files"][rel]["sha256"], after[rel])
        # 再追加一版：v2 的产物同样不再变化，manifest 快照按版本累积
        v2_bytes = (self.bundle / "corrections-v2.json").read_bytes()
        self.assertEqual(M.bump_revision(self.bundle, "second", at="2026-12-05T11:30:00+08:00"), 3)
        self.assertEqual((self.bundle / "corrections-v2.json").read_bytes(), v2_bytes)
        self.assertTrue((self.bundle / "manifest-v2.json").exists())
        self.assertEqual(json.loads((self.bundle / "manifest.json").read_bytes())["revisions"][-1]["version"], 3)

    def test_never_overwrites_existing_correction(self):
        (self.bundle / "corrections-v2.json").write_bytes(b"[1]")  # 上一轮残留的同名修正日志
        before = snapshot(self.bundle)
        with self.assertRaises(FileExistsError):
            M.bump_revision(self.bundle, "again")
        self.assertEqual(snapshot(self.bundle), before)  # 失败时什么都不改


class ParsePriorityTest(unittest.TestCase):
    def test_sources_then_feeds_override(self):
        sources = ["feed_id\tname\tchannel_tier\torigin\tadapter\turl\tdays\tcoverage\tpriority\tstatus",
                   "cnr-cn\t中央\tofficial\tbroadcaster\tcnr\thttps://x\t7\t14 套\t1\tpilot",
                   "cntv-zh\t央视网\tofficial\tbroadcaster\tcntv_tv\thttps://y\t3\t87\t2\tpilot",
                   "csztv-cn\t苏州\tofficial\tbroadcaster\tcsztv\thttps://z\t7\t5\t2\tpilot",
                   "cnrtv-cn\t电台之家\tcommunity\taggregator\thtml\thttps://c\t7\t1083\t8\tpilot",
                   "metro-hk\t新城\tofficial\tbroadcaster\tmetro\thttps://m\t0\t0\t4\tpending\t版权归新城\thk_mo\t说明\t0\t0\t4\tpending",
                   "bad\t坏行\tofficial\tbroadcaster\t-\t-\t0\t0\t-\tpending"]
        feeds = ["# feed_id\tsource_id\tadapter\turl\tdays\tpriority\tstatus\tnote\tmapping",
                 "# adapter  cntv 央视网节目单接口",
                 "cntv-zh\tcntv-official\tcntv\thttps://a\t3\t2\tpilot\t说明\tepg/channels.tsv",
                 "tvmao-zh\ttvmao\ttvmao\thttps://b\t7\t3\tpilot\t说明\tepg/tvmao-channels.tsv",
                 "# <feed_id>\t<source_id>\txmltv\t<url>\t3\t9\tpending\t兜底\t<map>"]
        self.assertEqual(M.parse_priority(feeds, sources),
                         {"cnr-cn": 1, "cntv-zh": 2, "csztv-cn": 2, "cnrtv-cn": 8, "metro-hk": 4, "tvmao-zh": 3})

    def test_real_registry_order(self):
        rules = Path(__file__).resolve().parent.parent / "rules"
        pri = M.parse_priority((rules / "upstream-feeds.tsv").read_text(encoding="utf-8").splitlines(),
                               (rules / "sources.tsv").read_text(encoding="utf-8").splitlines())
        for feed in ("cnr-cn", "cntv-zh", "csztv-cn", "tvmao-zh", "cnrtv-cn"):
            self.assertIsInstance(pri.get(feed), int, feed)
        self.assertLess(pri["cnr-cn"], pri["cntv-zh"])
        self.assertLess(pri["cntv-zh"], pri["tvmao-zh"])
        self.assertLess(pri["tvmao-zh"], pri["cnrtv-cn"])


if __name__ == "__main__":
    unittest.main()
