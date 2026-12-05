#!/usr/bin/env python3
"""苏州广播电视总台官网「节目时间表」（官方源，电视 5 个频道）。

页面：https://www.csztv.cn/dspd/jmsjb/index.shtml
结构：#tablist1 下 5 个 div.tablist（一套…5套），每个含 7 张表（星期一…星期日），
表内每行 <td>7:00</td><td>苏州新闻</td>，**只有开始时间**，结束时间取下一档开始。
"""
from __future__ import annotations

import json
import re
import ssl
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
OUT = ROOT / "tmp" / "csztv-tv.json"
URL = "https://www.csztv.cn/dspd/jmsjb/index.shtml"
TZ = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

# 频道顺序 -> 规范 channel_id（按苏州广电公开排序：新闻综合、社会经济、文化生活、影视娱乐、生活资讯）
CHANNELS = ["szxwzhpd.cn", "szshjjpd.cn", "szwhshpd.cn", "szdyylxxpd.cn", "szshzxpd.cn"]
WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def fetch():
    req = urllib.request.Request(URL, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=25, context=CTX) as r:
        raw = r.read(1500000)
    return raw.decode("utf-8", "replace")


def main():
    html = fetch()
    tabs = re.split(r'<div class="tablist"', html)[1:]
    print("频道块:", len(tabs))
    today = datetime.now(TZ).date()
    monday = today - timedelta(days=today.isoweekday() - 1)
    result = {}
    for idx, block in enumerate(tabs[: len(CHANNELS)]):
        cid = CHANNELS[idx]
        tables = re.findall(r"<table.*?</table>", block, re.S)
        progs = []
        for tb in tables:
            th = re.search(r"<th[^>]*>\s*(星期[一二三四五六日])\s*</th>", tb)
            if not th:
                continue
            day = monday + timedelta(days=WEEKDAYS.index(th.group(1)))
            rows = re.findall(r'<td[^>]*>\s*(\d{1,2}:\d{2})\s*</td>\s*<td[^>]*>([^<]*)</td>', tb)
            slots = []
            for t, title in rows:
                hh, mm = map(int, t.split(":"))
                title = re.sub(r"\s+|&nbsp;", "", title)
                if title:
                    slots.append((datetime(day.year, day.month, day.day, hh % 24, mm, tzinfo=TZ), title))
            for i, (start, title) in enumerate(slots):
                end = slots[i + 1][0] if i + 1 < len(slots) else start + timedelta(minutes=30)
                if end <= start:
                    end = start + timedelta(minutes=30)
                progs.append({"s": start.isoformat(), "e": end.isoformat(), "title": title})
        if progs:
            progs.sort(key=lambda x: x["s"])
            result[cid] = progs
            print(f"  {cid}: {len(progs)} 档")
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print("channels:", len(result), "programmes:", sum(len(v) for v in result.values()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())