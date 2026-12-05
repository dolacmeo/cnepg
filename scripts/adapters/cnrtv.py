#!/usr/bin/env python3
"""CNRTV（电台之家）适配器原型：把 /epg<N>.html 的周表解析成带日期的节目单。

页面结构：7 个 <li> 对应周一..周日，每个是 <table class="ax-table">，
每行 <td>HH:MM-HH:MM</td><td>节目名</td><td>主播</td>。
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASE = "https://cnrtv.cn/"
TZ = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
CACHE = Path(__file__).resolve().parent.parent.parent / "tmp" / "cnrtv-cache"


def fetch(path: str) -> str:
    CACHE.mkdir(parents=True, exist_ok=True)
    key = CACHE / (re.sub(r"[^0-9a-zA-Z]+", "_", path) + ".html")
    if key.exists() and key.stat().st_size > 1000:
        return key.read_text(encoding="utf-8")
    req = urllib.request.Request(BASE + path.lstrip("/"), headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    text = None
    for enc in ("utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    text = text or raw.decode("utf-8", "replace")
    key.write_text(text, encoding="utf-8")
    time.sleep(0.4)
    return text


def stations(max_media: int = 230) -> dict[str, str]:
    """枚举台号 -> 台名。

    首页只链接 32 个省级页，但 media 编号空间实际到 ~218（含大量地级市台），
    所以这里直接按编号扫描，而不是只跟首页链接。
    """
    index = fetch("")
    linked = {int(m) for m in re.findall(r"/media(\d+)\.html", index)}
    out: dict[str, str] = {}
    for m in range(1, max_media + 1):
        try:
            page = fetch(f"/media{m}.html")
        except Exception:
            continue
        if "节目" not in page[:2000]:
            continue
        for eid, name in re.findall(r'href="/epg(\d+)\.html"[^>]*title="([^"]+)"', page):
            out.setdefault(eid, name.strip())
    return out


ROW = re.compile(r"<tr><td>\s*(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})\s*</td>\s*<td>(.*?)</td>\s*<td>(.*?)</td>", re.S)


def clean(cell: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", cell)).strip()


def parse_week(html: str) -> list[list[dict]]:
    """返回 7 天，每天是该天的档位列表。"""
    body = html.split('class="ax-tab-body', 1)
    if len(body) < 2:
        return []
    body = body[1]
    blocks = re.findall(r"<li>(.*?)</li>", body, re.S)
    if not blocks:
        blocks = [body]
    days = []
    for block in blocks[:7]:
        rows = []
        for start, end, title, host in ROW.findall(block):
            rows.append({"start": start, "end": end, "title": clean(title), "host": clean(host)})
        days.append(rows)
    return days


def to_programmes(days: list[list[dict]], monday: date) -> list[dict]:
    out = []
    for offset, rows in enumerate(days):
        day = monday + timedelta(days=offset)
        for row in rows:
            sh, sm = row["start"].split(":")
            eh, em = row["end"].split(":")
            start = datetime(day.year, day.month, day.day, int(sh), int(sm), tzinfo=TZ)
            end = datetime(day.year, day.month, day.day, int(eh), int(em), tzinfo=TZ)
            if end <= start:
                end += timedelta(days=1)
            out.append({"s": start.isoformat(), "e": end.isoformat(), "title": row["title"],
                        "host": row["host"]})
    return out


def main() -> int:
    which = sys.argv[1] if len(sys.argv) > 1 else None
    all_st = stations()
    print(f"stations: {len(all_st)}")
    today = datetime.now(TZ).date()
    monday = today - timedelta(days=today.isoweekday() - 1)
    targets = [which] if which else list(all_st)[:3]
    for eid in targets:
        html = fetch(f"/epg{eid}.html")
        days = parse_week(html)
        progs = to_programmes(days, monday)
        name = all_st.get(eid, eid)
        per_day = [len(d) for d in days]
        print(f"epg{eid} {name[:22]:<24} days={len(days)} perDay={per_day} programmes={len(progs)}")
        if progs:
            print("   sample:", json.dumps(progs[0], ensure_ascii=False)[:150])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())