#!/usr/bin/env python3
"""G2-05 执行器离线测试（unittest，只用内联 fixture，不联网）。

覆盖：规则文件 schema 校验（jsonschema 与标准库回退两条路径）、json-path 解析、html 表格解析、跨零点、
start-only 补结束、秒级时间戳 → ISO、tvmao 周序号、xmltv 解析、cnr 7 列展开、缓存命中不重复请求、熔断、
dry-run 不落盘、offline 不联网、管线门禁。
运行：python -m unittest scripts/test_exec_rules.py -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import exec_rules as X  # noqa: E402

TZ = timezone(timedelta(hours=8))
TODAY = date(2026, 12, 4)          # 周五；所在周周一 = 2026-11-30


class DictTransport(X.Transport):
    """离线传输：remote_get 从字典取字节；fail 匹配的 url 一律抛错。"""

    def __init__(self, cache_dir, runtime, pages=None, fail=None, **kw):
        super().__init__(cache_dir, runtime, sleep=lambda _s: None, **kw)
        self.pages, self.fail, self.remote_calls = pages or {}, fail, 0

    def remote_get(self, url):
        self.remote_calls += 1
        if self.fail and self.fail in url:
            raise urllib.error.URLError("boom")
        return self.pages[url], "text/html; charset=utf-8"


def ts(y, m, d, h, mi=0):
    return int(datetime(y, m, d, h, mi, tzinfo=TZ).timestamp())


class RuleValidationTests(unittest.TestCase):
    def test_rules_pass_schema_jsonschema_or_fallback(self):
        rules, errors, validator = X.load_rules()
        self.assertEqual(errors, [])
        expected = sorted(p.stem for p in X.RULES_DIR.glob("*.yaml") if p.stem != "diff-whitelist")
        self.assertEqual(sorted(rules), expected)                 # 规则清单动态读取 rules/rules/*.yaml：后续加源不改测试
        self.assertTrue(validator.startswith("jsonschema") or validator.startswith("stdlib"))

    def test_rules_pass_stdlib_fallback_validator(self):
        schema = X.load_schema()
        for path in sorted(X.RULES_DIR.glob("*.yaml")):
            if path.stem == "diff-whitelist":
                continue
            doc = X.load_yaml(path)
            self.assertEqual(X._stdlib_validate(doc, schema, path.stem), [], path.stem)

    def test_stdlib_yaml_loader_reads_same_as_pyyaml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("pyyaml 未安装")
        from gen_sources_tsv import _stdlib_load
        for path in sorted(p for p in X.RULES_DIR.glob("*.yaml") if p.stem != "diff-whitelist"):
            feed = path.stem
            self.assertEqual(_stdlib_load(path.read_text(encoding="utf-8"), feed), yaml.safe_load(path.read_text(encoding="utf-8")), feed)

    def test_semantic_errors_are_reported(self):
        doc = {"feed_id": "x", "adapter": None, "mapping": {"method": "manual"},
               "requests": {"url": "http://x/{date}", "per": "channel-day"}, "parse": {"type": "html-regex"},
               "time": {"mode": "cross-day", "zone": "+08:00", "start": 1}, "fields": {"title": 2},
               "merge": {"priority": 1, "publishable": True}, "runtime": {}}
        path = X.RULES_DIR / "x.yaml"
        errs = X.semantic_check(doc, path)
        joined = "\n".join(errs)
        self.assertIn("需要 parse.row.regex", joined)
        self.assertIn("需要 time.end", joined)
        self.assertIn("需要 file+key_column", joined)
        self.assertIn("需要 requests.days", joined)


class ParseTests(unittest.TestCase):
    def test_json_path_parse_and_timestamp(self):
        rule = X.load_rule("cntv-zh")
        doc = {"data": {"cctv1": {"list": [
            {"startTime": ts(2026, 12, 4, 0), "endTime": ts(2026, 12, 4, 0, 55), "title": " 大湾区会客厅 "},
            {"startTime": ts(2026, 12, 4, 1), "endTime": ts(2026, 12, 4, 0, 30), "title": "e<=s 被丢弃"},
            {"startTime": "bad", "endTime": 1, "title": "坏时间戳"},
            {"startTime": ts(2026, 12, 4, 2), "endTime": ts(2026, 12, 4, 2, 30), "title": ""},
        ]}, "cctv2": {"list": [{"startTime": 1, "endTime": 2, "title": "别的键不串"}]}}}
        items = X.parse_document(rule, json.dumps(doc), "cctv1", TODAY, TODAY)
        out = X.normalize(items, rule["time"])
        self.assertEqual(out, [{"s": "2026-12-04T00:00:00+08:00", "e": "2026-12-04T00:55:00+08:00", "title": "大湾区会客厅"}])

    def test_timestamp_seconds_to_iso(self):
        tc = {"mode": "absolute", "zone": "+08:00", "unit": "s", "start": 0, "end": 0}
        out = X.normalize([X.RawItem("k", None, 0, 1800, "零点")], tc)
        self.assertEqual(out[0]["s"], "1970-01-01T08:00:00+08:00")
        self.assertEqual(out[0]["e"], "1970-01-01T08:30:00+08:00")

    def test_json_path_day_buckets_and_zero_length(self):
        """parse.days（json-path 多日桶）+ wrap_hours + drop_zero_length：喜马拉雅 getProgramSchedules 的三桶 HH:MM 钟点。"""
        rule = X.load_rule("ximalaya-radio")
        doc = {"result": {"yesterdaySchedules": [{"startTime": "23:00", "endTime": "24:00", "programName": "夜航", "listenBackUrl": "http://x/a.m3u8"}],
                          "todaySchedules": [{"startTime": "24:00", "endTime": "06:00", "programName": "清晨"},
                                             {"startTime": "07:01", "endTime": "07:01", "programName": "播放国歌"},
                                             {"startTime": "07:01", "endTime": "07:15", "programName": "新闻"}],
                          "tomorrowSchedules": [{"startTime": "00:00", "endTime": "01:00", "programName": "明日"}]}}
        items = X.parse_document(rule, json.dumps(doc), "1", None, TODAY)
        self.assertEqual(sorted({i.anchor for i in items}), [TODAY - timedelta(days=1), TODAY, TODAY + timedelta(days=1)])
        grouped = {}
        for it in items:
            grouped.setdefault((it.key, it.anchor), []).append(it)
        out = [p for g in grouped.values() for p in X.normalize(g, rule["time"])]
        self.assertEqual([(p["s"][5:16], p["e"][5:16], p["title"]) for p in out],
                         [("12-03T23:00", "12-04T00:00", "夜航"), ("12-04T00:00", "12-04T06:00", "清晨"), ("12-04T07:01", "12-04T07:15", "新闻"),
                          ("12-05T00:00", "12-05T01:00", "明日")])
        self.assertNotIn("listenBackUrl", json.dumps(out))
        bad = dict(rule["parse"], items="result.todaySchedules[]")
        self.assertIn("parse.days 只用于 json-path", "\n".join(X.semantic_check({**rule, "parse": bad}, X.RULES_DIR / "ximalaya-radio.yaml")))

    def test_html_table_cross_day(self):
        rule = X.load_rule("cnrtv-cn")
        html = ('<html><body><ul class="ax-tab-body ax-margin"><li><table><tbody>'
                '<tr><td>00:00-06:00</td><td>乐海星歌</td><td></td></tr>'
                '<tr><td>23:00-00:30</td><td><b>夜航</b> 俱乐部</td><td>主持人</td></tr>'
                '</tbody></table></li><li><table><tbody><tr><td>06:00-07:00</td><td>早安</td><td></td></tr>'
                '</tbody></table></li></ul></body></html>')
        items = X.parse_document(rule, html, "1", None, TODAY)
        out = X.normalize(items, rule["time"])
        by_day = {}
        for p in out:
            by_day.setdefault(p["s"][:10], []).append(p)
        self.assertEqual(sorted(by_day), ["2026-11-30", "2026-12-01"])   # 第 1 块=周一，第 2 块=周二
        mon = by_day["2026-11-30"]
        self.assertEqual(mon[1], {"s": "2026-11-30T23:00:00+08:00", "e": "2026-12-01T00:30:00+08:00", "title": "夜航 俱乐部"})
        self.assertEqual(by_day["2026-12-01"], [{"s": "2026-12-01T06:00:00+08:00", "e": "2026-12-01T07:00:00+08:00", "title": "早安"}])

    def test_cross_day_end_plus_one_only_when_e_le_s(self):
        rule = X.load_rule("tvmao-zh")
        tc = rule["time"]
        out = X.normalize([X.RawItem("k", TODAY, "23:30", "00:15", "深夜"), X.RawItem("k", TODAY, "10:00", "11:00", "白天")], tc)
        self.assertEqual(out[0]["e"], "2026-12-05T00:15:00+08:00")
        self.assertEqual(out[1]["e"], "2026-12-04T11:00:00+08:00")

    def test_start_only_fills_end_from_next_and_last_plus_30(self):
        rule = X.load_rule("csztv-cn")
        html = ('<div class="tablist"><table><th>星期一</th>'
                '<tr><td>7:00</td><td>苏州新闻&nbsp;</td></tr><tr><td>07:45</td><td>社会传真</td></tr><tr><td>09:00</td><td>财经</td></tr>'
                '</table><table><th>星期三</th><tr><td>20:00</td><td>直播</td></tr></table></div>'
                '<div class="tablist"><table><th>星期二</th><tr><td>12:00</td><td>中午档</td></tr></table></div>')
        items = X.parse_document(rule, html, None, None, TODAY)
        out = X.normalize(items, rule["time"])
        got = {(p["s"], p["title"]): p["e"] for p in out}
        self.assertEqual(got[("2026-11-30T07:00:00+08:00", "苏州新闻")], "2026-11-30T07:45:00+08:00")
        self.assertEqual(got[("2026-11-30T07:45:00+08:00", "社会传真")], "2026-11-30T09:00:00+08:00")
        self.assertEqual(got[("2026-11-30T09:00:00+08:00", "财经")], "2026-11-30T09:30:00+08:00")
        self.assertEqual(got[("2026-12-02T20:00:00+08:00", "直播")], "2026-12-02T20:30:00+08:00")
        keys = {(i.key) for i in items}
        self.assertEqual(keys, {"0", "1"})                          # 两个频道块按序号

    def test_tvmao_week_index_and_missing_end(self):
        self.assertEqual(X.week_index(TODAY, TODAY), 5)              # 周五
        self.assertEqual(X.week_index(date(2026, 12, 7), TODAY), 8)   # 下周一
        self.assertEqual(X.week_index(date(2026, 12, 6), TODAY), 7)
        rule = X.load_rule("tvmao-zh")
        html = ('<ul><li class="epg-row"><span class="epg-row-time" data-endtime="01:22"\n data-time="00:52">00:52</span>'
                '<span class="epg-row-link"><a title="今日说法" href="/x">今日说法</a>-2026-221</span></li>'
                '<li class="epg-row"><span class="epg-row-time" data-time="23:50">23:50</span>'
                '<span class="epg-row-link"><a title="新闻 直播 间" href="/y">x</a></span></li>'
                '<li class="epg-row"><span class="epg-row-time" data-time="12:00"></span></li></ul>')
        items = X.parse_document(rule, html, "program/CCTV-CCTV1", date(2026, 12, 4), TODAY)
        out = X.normalize(items, rule["time"])
        self.assertEqual(out, [
            {"s": "2026-12-04T00:52:00+08:00", "e": "2026-12-04T01:22:00+08:00", "title": "今日说法"},
            {"s": "2026-12-04T23:50:00+08:00", "e": "2026-12-05T00:20:00+08:00", "title": "新闻直播间"},
        ])
        plan = X.plan_requests(rule, ["program/CCTV-CCTV1"], TODAY)
        self.assertEqual(len(plan), 7)
        self.assertEqual(plan[3].url, "https://m.tvmao.com/program/CCTV-CCTV1-w8.html")

    def test_expand_weekday_columns(self):
        rule = X.load_rule("cnr-cn")
        html = ('<table><tr><td>06:30-07:00</td><td><a href="a">新闻和报纸摘要</a></td><td><a href="b">新闻进行时</a></td>'
                '<td><a href="c">节目三</a></td><td><a href="d">节目四</a></td><td><a href="e">节目五</a></td>'
                '<td><a href="f">节目六</a></td><td><a href="g">节目七</a></td><td>直播</td></tr>'
                '<tr><td>07:00-08:00</td><td><a href="h">同一档</a></td><td>播出</td></tr>'
                '<tr><td>25:00-26:00</td><td><a>坏钟点</a></td></tr></table>')
        items = X.parse_document(rule, html, "erji/x.html", None, TODAY)
        out = X.normalize(items, rule["time"])
        first_week = [p for p in out if p["title"] in ("新闻和报纸摘要", "节目七")]
        self.assertEqual([p["s"][:10] for p in first_week], ["2026-11-30", "2026-12-06"])
        same = [p for p in out if p["title"] == "同一档"]
        self.assertEqual(len(same), 7)                               # 单锚点铺满全周
        self.assertNotIn("坏钟点", {p["title"] for p in out})          # 开始小时 >23 丢弃

    def test_xmltv(self):
        rule = {"parse": {"type": "xmltv"}, "fields": {"title": "title", "desc": "desc", "category": "category"},
                "time": {"mode": "absolute", "zone": "+08:00", "unit": "xmltv", "start": "start", "end": "stop"}}
        xml = ('<?xml version="1.0"?><tv><programme start="20261204080000 +0800" stop="20261204083000 +0800" channel="cctv1.cn">'
               '<title>朝闻天下</title><desc>新闻</desc><category>新闻</category></programme>'
               '<programme start="20261204083000 +0800" channel="cctv1.cn"><title>无结束</title></programme></tv>')
        items = X.parse_document(rule, xml, None, None, TODAY)
        out = X.normalize(items, rule["time"])
        self.assertEqual(out, [{"s": "2026-12-04T08:00:00+08:00", "e": "2026-12-04T08:30:00+08:00", "title": "朝闻天下",
                                "desc": "新闻", "category": "新闻"},
                               {"s": "2026-12-04T08:30:00+08:00", "e": "2026-12-04T09:00:00+08:00", "title": "无结束"}])   # 缺 stop：最后一档 +30 分钟
        self.assertEqual(items[0].key, "cctv1.cn")

    def test_absolute_missing_end_takes_next_start(self):
        """tvb / mytvsuper 只有开始时间：结束取下一档开始，最后一档 +last_minutes；乱序的坏数据仍丢弃。"""
        rule = X.load_rule("tvb-hk")
        doc = {"data": {"list": [{"schedules": [
            {"event_datetime": "2026-12-05 06:00:00", "programme_title": "早晨", "synopsis": ""},
            {"event_datetime": "2026-12-05 07:45:00", "programme_title": "新聞"},
            {"event_datetime": "2026-12-05 09:00:00", "programme_title": "城市"}]}]}}
        items = X.parse_document(rule, json.dumps(doc), "J", TODAY, TODAY)
        out = X.normalize(items, rule["time"])
        self.assertEqual([(p["s"][11:16], p["e"][11:16], p["title"]) for p in out],
                         [("06:00", "07:45", "早晨"), ("07:45", "09:00", "新聞"), ("09:00", "09:30", "城市")])
        self.assertNotIn("desc", out[0])                                 # 空简介不输出

    def test_json_path_flattens_nested_lists_and_root_array(self):
        rule = X.load_rule("tvb-hk")
        doc = {"data": {"list": [{"schedules": [{"event_datetime": "2026-12-05 06:00:00", "programme_title": "A"},
                                             {"event_datetime": "2026-12-05 07:00:00", "programme_title": "B"}]}]}}
        self.assertEqual(len(X.parse_document(rule, json.dumps(doc), "J", TODAY, TODAY)), 2)
        rule2 = X.load_rule("mytvsuper-hk")
        doc2 = [{"network_code": "J", "item": [{"date": "2026-12-05", "epg": [{"start_datetime": "2026-12-05 06:00:00", "programme_title_tc": "A"},
                                                                           {"start_datetime": "2026-12-05 07:00:00", "programme_title_tc": "B"}]}]}]
        self.assertEqual([p["title"] for p in X.normalize(X.parse_document(rule2, json.dumps(doc2), "J", TODAY, TODAY), rule2["time"])], ["A", "B"])

    def test_per_day_plan_and_json_group_blocks(self):
        """RTHK：按天请求（一页含全部频道）+ JSON 包 HTML 的频道块 + timeRow 行 + 跨零点。"""
        rule = X.load_rule("rthk-hk")
        plan = X.plan_requests(rule, [], TODAY)
        self.assertEqual(len(plan), 8)                                    # days=8，start_offset=-1：D-1 起
        self.assertEqual([r.url for r in plan][:2], ["https://www.rthk.hk/timetable/main_timetable/20261203",
                                                     "https://www.rthk.hk/timetable/main_timetable/20261204"])   # 从 D-1 起逐日
        html31 = ('<div class="showWrap clearfix" data-id="p1"><div class="timeRow">00:00-00:30</div>'
                  '<div class="showRow"><a class="showTit" title="灣區全媒睇">x</a></div></div>'
                  '<div class="showWrap clearfix" data-id="p2"><div class="timeRow">23:30-00:00</div>'
                  '<div class="showRow"><a class="showTit" title="凝聚香港">y</a></div></div>')
        html_r1 = '<div class="showWrap"><div class="timeRow">06:00-09:00</div><a class="showTit" title="開心日">z</a></div>'
        doc = {"result": [{"name": "dtt31", "type": "tv", "data": html31}, {"name": "radio1", "type": "radio", "data": html_r1}]}
        items = X.parse_document(rule, json.dumps(doc), None, TODAY, TODAY)
        out = X.normalize(items, rule["time"])
        self.assertEqual([(p["s"], p["e"], p["title"]) for p in out if p["title"] == "灣區全媒睇"],
                         [("2026-12-04T00:00:00+08:00", "2026-12-04T00:30:00+08:00", "灣區全媒睇")])   # 锚点=请求日（测试 TODAY）
        self.assertEqual([(i.key) for i in items if i.title == "凝聚香港"], ["dtt31"])
        self.assertEqual([(p["e"]) for p in out if p["title"] == "凝聚香港"], ["2026-12-05T00:00:00+08:00"])   # 结束 00:00 归次日
        self.assertEqual(X.build_mapping(rule)[0]["dtt31"], "rthk31.cn")

    def test_pts_daypart_blocks_all_map_to_one_channel(self):
        rule = X.load_rule("pts-tw")
        day = lambda *labels: '<div class="ds-schedule-surface__week-day">' + "".join(
            f'<div class="ds-schedule-surface__week-slot"><article class="ds-week-program-block" aria-label="{lab}" data-v-x></article></div>' for lab in labels)
        html = ('<div class="ds-schedule-surface__week-grid">' + day("06:00 早安", "07:00 新聞") + day("06:00 週二早安") + '</div>'
                '<div class="ds-schedule-surface__week-grid">' + day("18:00 晚間新聞", "19:00 劇場") + day("18:00 週二晚間") + '</div>')
        items = X.parse_document(rule, html, None, None, TODAY)
        out = X.normalize(items, rule["time"])
        got = {(p["s"], p["title"]): p["e"] for p in out}
        self.assertEqual(got[("2026-11-30T06:00:00+08:00", "早安")], "2026-11-30T07:00:00+08:00")
        self.assertEqual(got[("2026-11-30T18:00:00+08:00", "晚間新聞")], "2026-11-30T19:00:00+08:00")
        self.assertEqual(got[("2026-12-01T18:00:00+08:00", "週二晚間")], "2026-12-01T18:30:00+08:00")   # 区块内最后一档 +30 分钟
        self.assertEqual(len(out), 6)
        self.assertFalse(X.build_mapping(rule)[1])                # 占位：无上游名表
        self.assertEqual(sorted(X.build_mapping(rule)[0].values()), ["pts.cn"] * 4)   # 4 个时段区块同一频道

    def test_gzip_body_is_decompressed(self):
        import gzip
        rule = X.load_rule("kuke31-xmltv")
        xml = ('<?xml version="1.0"?><tv><channel id="1"><display-name>CCTV1</display-name></channel>'
               '<programme start="20261205080000 +0800" stop="20261205083000 +0800" channel="1"><title>朝闻天下</title></programme></tv>')
        pages = {"https://raw.githubusercontent.com/kuke31/xmlgz/main/all.xml.gz": gzip.compress(xml.encode("utf-8"))}
        t = DictTransport(Path(self.tmp.name if hasattr(self, "tmp") else tempfile.mkdtemp()) / "kuke31-xmltv", X.runtime_of(rule), pages)
        r = X.run_feed(rule, TODAY, t)
        self.assertEqual(r["data"], {"cctv1.cn": [{"s": "2026-12-05T08:00:00+08:00", "e": "2026-12-05T08:30:00+08:00", "title": "朝闻天下"}]})

    def test_stdlib_validator_supports_if_then_else(self):
        schema = {"type": "object", "required": ["a"], "if": {"properties": {"a": {"type": "null"}}}, "then": {"required": ["b"]}}
        self.assertEqual(X._stdlib_validate({"a": None, "b": 1}, schema, "x"), [])
        self.assertEqual(len(X._stdlib_validate({"a": None}, schema, "x")), 1)
        self.assertEqual(X._stdlib_validate({"a": "s"}, schema, "x"), [])


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name) / "exec-cache"
        self.rule = X.load_rule("cntv-zh")
        self.pages = {}
        for key, cid in X.build_mapping(self.rule)[0].items():
            for i in range(int(self.rule["requests"]["days"])):
                d = TODAY + timedelta(days=i)
                url = f"https://api.cntv.cn/epg/getEpgInfoByChannelNew?serviceId=tvcctv&c={key}&d={d:%Y%m%d}"
                self.pages[url] = json.dumps({"data": {key: {"list": [
                    {"startTime": ts(d.year, d.month, d.day, 20), "endTime": ts(d.year, d.month, d.day, 21), "title": f"{cid} 晚间"}]}}}).encode()
        self.runtime = {**X.runtime_of(self.rule), "throttleMs": 0}

    def tearDown(self):
        self.tmp.cleanup()

    def test_cache_hit_no_refetch(self):
        t1 = DictTransport(self.cache / "cntv-zh", self.runtime, self.pages)
        r1 = X.run_feed(self.rule, TODAY, t1)
        self.assertEqual(t1.remote_calls, len(self.pages))
        self.assertEqual(r1["stats"]["miss"], len(self.pages))
        self.assertEqual(r1["data"]["cctv1.cn"][0]["title"], "cctv1.cn 晚间")
        t2 = DictTransport(self.cache / "cntv-zh", self.runtime, self.pages)
        r2 = X.run_feed(self.rule, TODAY, t2)
        self.assertEqual(t2.remote_calls, 0)
        self.assertEqual(r2["stats"]["hit"], len(self.pages))
        self.assertEqual(r2["data"], r1["data"])

    def test_ttl_expiry_refetches(self):
        t1 = DictTransport(self.cache / "cntv-zh", self.runtime, self.pages)
        X.run_feed(self.rule, TODAY, t1)
        t2 = DictTransport(self.cache / "cntv-zh", self.runtime, self.pages)
        t2.clock = lambda: t1.clock() + 10 ** 6                 # 缓存过期
        r2 = X.run_feed(self.rule, TODAY, t2)
        self.assertEqual(r2["stats"]["miss"], len(self.pages))

    def test_offline_uses_cache_and_reports_missing(self):
        t1 = DictTransport(self.cache / "cntv-zh", self.runtime, self.pages)
        X.run_feed(self.rule, TODAY, t1)
        t2 = DictTransport(self.cache / "cntv-zh", self.runtime, {}, offline=True)
        r2 = X.run_feed(self.rule, TODAY, t2)
        self.assertEqual(r2["stats"]["hit"], len(self.pages))
        t3 = DictTransport(Path(self.tmp.name) / "empty", self.runtime, {}, offline=True)
        r3 = X.run_feed(self.rule, TODAY, t3)
        self.assertEqual(r3["stats"]["offline"], len(self.pages))
        self.assertEqual(r3["data"], {})

    def test_breaker_skips_feed_after_consecutive_failures(self):
        rule = X.load_rule("cntv-zh")
        runtime = {**self.runtime, "retries": 0, "breaker": 5}
        t = DictTransport(self.cache / "cntv-zh", runtime, {}, fail="api.cntv.cn")
        r = X.run_feed(rule, TODAY, t)
        self.assertEqual(t.remote_calls, 5)
        self.assertEqual(r["stats"]["error"], 5)
        self.assertEqual(r["stats"]["skipped-breaker"], len(self.pages) - 5)
        self.assertTrue(t.breaker_open)
        self.assertEqual(r["data"], {})

    def test_retries_then_success(self):
        runtime = {**self.runtime, "retries": 3}
        t = DictTransport(self.cache / "cntv-zh", runtime, self.pages)
        state = {"n": 0}

        def flaky(url):
            state["n"] += 1
            if state["n"] <= 2:
                raise urllib.error.URLError("flaky")
            return self.pages[url], "application/json"

        t.remote_get = flaky
        r = X.run_feed(self.rule, TODAY, t)
        self.assertEqual(r["stats"]["miss"], len(self.pages))
        self.assertEqual(state["n"], len(self.pages) + 2)

    def test_dry_run_prints_plan_without_network_or_write(self):
        t = DictTransport(self.cache / "cntv-zh", self.runtime, self.pages)
        r = X.run_feed(self.rule, TODAY, t, dry_run=True)
        self.assertEqual(t.remote_calls, 0)
        self.assertEqual(r["stats"]["offline"], len(self.pages))
        self.assertEqual(r["data"], {})
        self.assertFalse((self.cache / "cntv-zh").exists())

    def test_pipeline_gate(self):
        import exec_rules as X_
        old = X_.PIPELINE_STATE
        try:
            X_.PIPELINE_STATE = Path(self.tmp.name) / "pipeline-state.json"
            self.assertEqual(X_.pipeline_gate()[0], False)
            X_.PIPELINE_STATE.write_text("{}", encoding="utf-8")
            self.assertEqual(X_.pipeline_gate()[0], False)
            X_.PIPELINE_STATE.write_text('{"ok": true}', encoding="utf-8")
            self.assertEqual(X_.pipeline_gate()[0], True)
        finally:
            X_.PIPELINE_STATE = old

    def test_write_output_shape_matches_adapters(self):
        t = DictTransport(self.cache / "cntv-zh", self.runtime, self.pages)
        r = X.run_feed(self.rule, TODAY, t)
        path = X.write_output("cntv-zh", r["data"], r["stats"], TODAY, Path(self.tmp.name) / "raw")
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(data), set(X.build_mapping(self.rule)[0].values()))
        for progs in data.values():
            for p in progs:
                self.assertEqual(set(p), {"s", "e", "title"})
                self.assertTrue(p["s"].endswith("+08:00") and p["e"] > p["s"])


class AdapterFeedTests(unittest.TestCase):
    """adapter 源（规则 adapter 非 null）：执行器提供 Transport（缓存 / 限流 / 熔断）与落盘，取数解析交给 handler。"""

    def test_adapter_handler_runs_through_transport(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "scripts" / "adapters").mkdir(parents=True)
        (root / "rules").mkdir()
        (root / "scripts" / "adapters" / "fake.py").write_text(
            "def run(ctx):\n"
            "    text = ctx.get('https://example.invalid/x')\n"
            "    cid = ctx.channel_id('A')\n"
            "    ctx.channel_id('Z')\n"
            "    return {cid: [{'s': text, 'e': '2026-12-05T01:00:00+08:00', 'title': 'T'}]} if cid and text else {}\n", encoding="utf-8")
        rule = {"feed_id": "fake-tw", "adapter": "fake", "mapping": {"method": "manual", "channels": {"A": "cts.cn"}},
                "requests": {"url": "https://example.invalid/x", "per": "feed"}}
        old_root = X.ROOT
        try:
            X.ROOT = root
            runtime = {**X.RUNTIME_DEFAULTS, "throttleMs": 0}
            t = DictTransport(root / "cache", runtime, {"https://example.invalid/x": b"2026-12-05T00:00:00+08:00"})
            r = X.run_adapter(rule, TODAY, t)
            self.assertEqual(r["data"], {"cts.cn": [{"s": "2026-12-05T00:00:00+08:00", "e": "2026-12-05T01:00:00+08:00", "title": "T"}]})
            self.assertEqual(r["stats"]["channels"], 1)
            self.assertEqual(r["stats"]["unmapped_keys"], ["Z"])
            self.assertEqual(r["stats"]["miss"], 1)
            with self.assertRaises(X.RuleError):
                X.run_adapter({**rule, "adapter": "missing"}, TODAY, t)
        finally:
            X.ROOT = old_root



class RenderTests(unittest.TestCase):
    """渲染型源（COV-05）：runtime.render 为 true 时取数走 Playwright 路径（此处用假渲染器）；点击序列进缓存键；
    媒体请求拦截；no_data_statuses 记 empty；源登记 runtime.render 透传；JSONP 剥壳；hebtv 规则解析渲染后的行。"""

    class FakeRenderTransport(X.Transport):
        """remote_get 不联网：pages 以「URL 或点击序列」为键返回 HTML；键不存在视为渲染失败。"""

        def __init__(self, cache_dir, runtime, pages, **kw):
            super().__init__(cache_dir, {**runtime, "throttleMs": 0}, sleep=lambda _s: None, **kw)
            self.pages, self.render_calls, self.closed = pages, 0, 0

        def remote_get(self, url, variant=""):
            self.render_calls += 1
            text = self.pages.get(url) if not variant else self.pages.get(variant)
            if text is None:
                raise X.RenderError("TimeoutError: boom")
            return text.encode("utf-8"), "text/html; charset=utf-8"

        def close(self):
            self.closed += 1

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_render_true_uses_render_path_and_caches_per_click_variant(self):
        url = "https://example.invalid/epg"
        runtime = {**X.RUNTIME_DEFAULTS, "render": True}
        pages = {"li[data-id='a']": "<html>a</html>", "li[data-id='b']": "<html>b</html>"}
        t = self.FakeRenderTransport(self.root / "c", runtime, pages)
        self.assertEqual((t.get(url, "li[data-id='a']").status, t.get(url, "li[data-id='b']").status), ("miss", "miss"))
        self.assertEqual(t.render_calls, 2)
        self.assertEqual((t.get(url, "li[data-id='a']").text, t.get(url, "li[data-id='b']").text), ("<html>a</html>", "<html>b</html>"))
        self.assertEqual(t.render_calls, 2)                      # 同一 URL 不同点击各自命中缓存
        metas = [json.loads(p.read_text(encoding="utf-8")) for p in (self.root / "c").glob("*.json")]
        self.assertEqual(sorted(m["renderClick"] for m in metas), ["li[data-id='a']", "li[data-id='b']"])
        t.close()
        self.assertEqual(t.closed, 1)

    def test_render_false_never_touches_playwright(self):
        url = "https://example.invalid/x"
        t = DictTransport(self.root / "c", X.RUNTIME_DEFAULTS, {url: b"<html>x</html>"})
        self.assertEqual(t.get(url).status, "miss")
        self.assertIsNone(t._pw)
        t.close()                                                 # 非渲染源：空操作

    def test_media_requests_are_blocked_but_pages_and_xml_are_not(self):
        self.assertTrue(X.is_media_request("media", "https://example.invalid/live/1000/seg.ts"))
        self.assertTrue(X.is_media_request("xhr", "https://example.invalid/live/q8RVWgs/1000/81sqfR0.m3u8"))
        self.assertTrue(X.is_media_request("xhr", "https://example.invalid/v/clip.mp4?token=1"))
        self.assertFalse(X.is_media_request("document", "https://www.hebtv.com/2/2gfwz/jmb/index.shtml"))
        self.assertFalse(X.is_media_request("xhr", "https://epg.gdtv.cn/f/1/2026-12-05.xml"))
        self.assertFalse(X.is_media_request("xhr", "https://apphhplushttps.sxrtv.com/epg/SXTV1.json"))
        self.assertFalse(X.is_media_request("image", "https://example.invalid/images/logo.png"))

    def test_click_variant_substitutes_key_date_and_offset(self):
        rule = {"runtime": {"render_click": ".tv_li[data-id='{key}'] && li[data-date='{offset}'] && a[href*='{date}']"}}
        self.assertEqual(X.click_variant(rule, "462", date(2026, 12, 6), TODAY),
                         ".tv_li[data-id='462']\nli[data-date='2']\na[href*='2026-12-06']")   # 12-06 相对 TODAY(12-04) 为 +2
        self.assertEqual(X.click_variant(rule, "462", None, TODAY), ".tv_li[data-id='462']\nli[data-date='{offset}']\na[href*='{date}']")
        self.assertEqual(X.click_variant({"runtime": {}}, "462", TODAY, TODAY), "")

    def test_plan_requests_carries_click_variant_into_cache_key(self):
        rule = X.load_rule("hebtv-cn")
        self.assertTrue(rule["runtime"]["render"])
        plan = X.plan_requests(rule, ["462"], TODAY)
        self.assertEqual(len(plan), 3)                            # days=3，start_offset=-1：D-1 / D / D+1
        self.assertEqual([p.variant.split("\n")[1] for p in plan],      # 点击序列按行存入 variant
                         [".program_data li[data-date='-1']", ".program_data li[data-date='0']", ".program_data li[data-date='1']"])
        self.assertEqual(len({p.url for p in plan}), 1)           # 同一页面
        self.assertEqual(len({X.Transport._cache_key(p.url, p.variant) for p in plan}), 3)   # 但缓存键不同
        errors = X.semantic_check({**rule, "requests": {**rule["requests"], "per": "day"}}, X.RULES_DIR / "hebtv-cn.yaml")
        self.assertTrue(any("render_click 含 {key}" in e for e in errors))   # {key} 只在 per=channel / channel-day 下有意义

    def test_no_data_status_is_empty_not_error(self):
        url = "https://example.invalid/f/2/2026-12-06.xml"

        class Http504Transport(DictTransport):
            def remote_get(self, u):
                self.remote_calls += 1
                raise urllib.error.HTTPError(u, 502, "Bad Gateway", {}, None)

        t = Http504Transport(self.root / "empty", {**X.RUNTIME_DEFAULTS, "retries": 3, "no_data_statuses": "502"}, {})
        res = t.get(url)
        self.assertEqual((res.status, res.detail), ("empty", "HTTP 502（规则声明为无数据状态）"))
        self.assertEqual((t.remote_calls, t.consecutive_failures, t.breaker_open), (1, 0, False))
        self.assertFalse((self.root / "empty").exists())          # 无数据不写缓存，下次运行会再试
        t2 = Http504Transport(self.root / "err", {**X.RUNTIME_DEFAULTS, "retries": 1}, {})
        self.assertEqual(t2.get(url).status, "error")
        self.assertEqual(t2.remote_calls, 2)

    def test_source_runtime_passes_render_through(self):
        src = self.root / "sources"
        src.mkdir()
        (src / "render-on.yaml").write_text("runtime:\n  throttleMs: 600\n  render: true\n", encoding="utf-8")
        (src / "render-off.yaml").write_text("runtime:\n  cors: false\n  render: false\n", encoding="utf-8")
        old = X.SOURCES_DIR
        try:
            X.SOURCES_DIR = src
            self.assertEqual(X._source_runtime("render-on"), {"throttleMs": 600, "render": True})
            self.assertEqual(X._source_runtime("render-off"), {"render": False})
            self.assertEqual(X._source_runtime("missing"), {})
        finally:
            X.SOURCES_DIR = old

    def test_jsonp_is_unwrapped_for_json_path(self):
        rule = {"parse": {"type": "json-path", "items": "[]", "jsonp": True}, "time": {"mode": "absolute", "unit": "iso", "zone": "+08:00", "start": "start_time", "end": "end_time"},
                "fields": {"title": "name", "desc": None, "category": None}}
        text = 'liveList.jsonpCallback([{"name":"经典电影","start_time":"2026-12-04 02:00:00","end_time":"2026-12-04 06:30:00"}]);'
        items = X.parse_json(rule, text, "SXTV1")
        self.assertEqual([(i.start, i.end, i.title) for i in items], [("2026-12-04 02:00:00", "2026-12-04 06:30:00", "经典电影")])
        self.assertEqual(X.normalize(items, rule["time"])[0]["s"], "2026-12-04T02:00:00+08:00")

    def test_hebtv_rule_parses_rendered_rows_and_isolates_failing_channels(self):
        rule = X.load_rule("hebtv-cn")
        rendered = ("<html><body><div class='program_left'><ul><li class='tv_li active' data-id='462'>河北卫视</li></ul></div>"
                    "<div class='program_right'><div class='program_data'><ul><li data-date='0' class='act'><p>12月5日</p></li></ul></div>"
                    "<div class='program_list'><ul class='ul_left'>"
                    "<li>\n<span>23:40</span>--\n<span>23:59</span>\n<p>你好京津冀</p>\n</li>"
                    "<li>\n<span>00:08</span>--\n<span>00:34</span>\n<p>城市烟火(6)</p>\n</li>"
                    "</ul></div></div></div></body></html>")
        pages = {v: rendered for v in {X.click_variant(rule, "462", TODAY + timedelta(days=o), TODAY) for o in (-1, 0, 1)}}
        t = self.FakeRenderTransport(self.root / "cache", X.runtime_of(rule), pages)
        r = X.run_feed(rule, TODAY, t)
        self.assertEqual(sorted(r["data"]), ["hbws.cn"])          # 其余频道点不到 → 只记该频道的 error
        days = [TODAY + timedelta(days=o) for o in (-1, 0, 1)]     # 每个请求日各解析出 2 档，按起点排序
        expected = [row for d in days for row in (
            (f"{d.isoformat()}T00:08:00+08:00", f"{d.isoformat()}T00:34:00+08:00", "城市烟火(6)"),
            (f"{d.isoformat()}T23:40:00+08:00", f"{d.isoformat()}T23:59:00+08:00", "你好京津冀"))]
        self.assertEqual([(p["s"], p["e"], p["title"]) for p in r["data"]["hbws.cn"]], expected)
        self.assertEqual(len(r["data"]["hbws.cn"]), 6)
        self.assertEqual((r["stats"]["error"], r["stats"]["skipped-breaker"]), (3, 9))   # 其余频道点不到：3 次失败后熔断，余下 9 个跳过
        self.assertTrue(t.breaker_open)
        self.assertEqual(r["stats"]["miss"], 3)

if __name__ == "__main__":
    unittest.main()
