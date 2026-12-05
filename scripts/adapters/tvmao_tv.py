#!/usr/bin/env python3
"""电视猫（tvmao）电视频道节目单适配器。

URL 形态：https://m.tvmao.com/<slug>-w<N>.html  （w1=周一 … w7=周日，w8 起为下周）
页面结构：li.epg-row + span.epg-row-time[data-time,data-endtime]
"""
from __future__ import annotations

import json
import re
import ssl
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
CACHE = ROOT / "tmp" / "tvmao-cache"
MAP = ROOT / "tmp" / "tvmao-map.json"
OUT = ROOT / "tmp" / "tvmao-tv.json"
TZ = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

ROW = re.compile(r'<li class="epg-row">(.*?)</li>', re.S)
TIME = re.compile(r'data-time="(\d{1,2}:\d{2})"')
END = re.compile(r'data-endtime="(\d{1,2}:\d{2})"')
TITLE = re.compile(r'<span class="epg-row-link">.*?<a[^>]*title="([^"]*)"', re.S)


def week_index(day, today):
    monday_today = today - timedelta(days=today.isoweekday() - 1)
    monday_day = day - timedelta(days=day.isoweekday() - 1)
    weeks = (monday_day - monday_today).days // 7
    return day.isoweekday() + 7 * weeks


def fetch(slug, w):
    CACHE.mkdir(parents=True, exist_ok=True)
    key = CACHE / (slug.replace("/", "_") + f"-w{w}.html")
    if key.exists() and key.stat().st_size > 500:
        return key.read_text(encoding="utf-8")
    url = f"https://m.tvmao.com/{slug}-w{w}.html"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://m.tvmao.com/"})
    try:
        with urllib.request.urlopen(req, timeout=20, context=CTX) as r:
            text = r.read().decode("utf-8", "replace")
    except Exception:
        text = ""
    key.write_text(text, encoding="utf-8")
    time.sleep(0.15)
    return text


def parse_day(html, day):
    out = []
    for block in ROW.findall(html):
        t, e, m = TIME.search(block), END.search(block), TITLE.search(block)
        if not t or not m:
            continue
        sh, sm = map(int, t.group(1).split(":"))
        if e:
            eh, em = map(int, e.group(1).split(":"))
        else:
            eh, em = sh, sm + 30
            eh += em // 60
            em %= 60
        start = datetime(day.year, day.month, day.day, sh, sm, tzinfo=TZ)
        end = datetime(day.year, day.month, day.day, 0, em, tzinfo=TZ) + timedelta(hours=eh % 24)
        if end <= start:
            end += timedelta(days=1)
        title = re.sub(r"\s+", "", m.group(1))
        if title:
            out.append({"s": start.isoformat(), "e": end.isoformat(), "title": title})
    return out


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    mapping = json.loads(MAP.read_text(encoding="utf-8"))
    today = datetime.now(TZ).date()
    targets = [(today + timedelta(days=i)) for i in range(days)]
    print(f"channels: {len(mapping)}  days: {days}  requests≈{len(mapping) * days}", flush=True)
    result = {}
    done = 0
    for cid, slug in mapping.items():
        progs = []
        for day in targets:
            progs.extend(parse_day(fetch(slug, week_index(day, today)), day))
        if progs:
            progs.sort(key=lambda x: x["s"])
            result[cid] = progs
        done += 1
        if done % 50 == 0:
            print(f"  {done}/{len(mapping)} channels, programmes={sum(len(v) for v in result.values())}", flush=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"channels with data: {len(result)}  programmes: {sum(len(v) for v in result.values())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())