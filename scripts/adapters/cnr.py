#!/usr/bin/env python3
"""中国广播网（cnr.cn/jmb）周表 → 带日期的节目单（官方源）。

页面结构：表格，每行「时段 + 周一..周日 7 列 + 播出形式」，
部分行用 rowspan 合并，所以按锚点数判断：7 个锚 → 逐日；否则取首个锚铺满全周。
"""
from __future__ import annotations

import json
import re
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASE = "https://www.cnr.cn/jmb/"
TZ = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
OUT = Path(__file__).resolve().parent.parent.parent / "tmp" / "cnr-weekly.json"


def fetch(url: str) -> str:
    raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=25).read()
    for enc in ("gb18030", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def channels() -> dict[str, str]:
    h = fetch(BASE)
    out = {}
    for href, title in re.findall(r'href="(erji/[^"]+)"[^>]*>([^<]{2,60})', h):
        out[href] = title.strip()
    return out


def parse(html: str):
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        span = re.search(r"(\d{1,2}:\d{2})\s*[-－—–~～至]\s*(\d{1,2}:\d{2})", tr)
        if not span:
            continue
        # 该站 HTML 的 <a> 常常没有闭合标签，所以只取开标签后到下一个 '<' 之间的文本
        anchors = [re.sub(r"<[^>]+>", "", m).strip()
                   for m in re.findall(r"<a[^>]*>([^<]{1,40})", tr)]
        anchors = [a for a in anchors if a]
        if not anchors:
            # 有些页面是纯文本单元格：取时段之后到下一个单元格之前的文字
            tail = re.sub(r"<[^>]+>", " ", tr[span.end():])
            tail = re.sub(r"\s+", " ", tail).strip(" |")
            if tail:
                anchors = [tail[:40]]
        if not anchors:
            continue
        rows.append({"start": span.group(1), "end": span.group(2),
                     "titles": anchors})
    return rows


def parse_text(html: str):
    """回退：纯文本时间表（全角冒号，可能只有开始时间）。"""
    body = html[html.find("<body"):] if "<body" in html else html
    text = re.sub(r"<[^>]+>", " ", body)
    text = text.replace("：", ":").replace("－", "-").replace("—", "-").replace("～", "~")
    text = re.sub(r"\s+", " ", text)
    tokens = list(re.finditer(r"(\d{1,2}:\d{2})(?:\s*[-~至]\s*(\d{1,2}:\d{2}))?", text))
    items = []
    for i, m in enumerate(tokens):
        start = m.group(1)
        end = m.group(2)
        tail_start = m.end()
        tail_end = tokens[i + 1].start() if i + 1 < len(tokens) else min(len(text), tail_start + 40)
        title = re.sub(r"[|｜]", " ", text[tail_start:tail_end]).strip(" -~")
        title = re.sub(r"\s+", " ", title)[:40].strip()
        if not title or len(title) < 2:
            continue
        if not end:
            nxt = tokens[i + 1].group(1) if i + 1 < len(tokens) else None
            end = nxt or start
        items.append({"start": start, "end": end, "titles": [title]})
    # 收尾：补全结束时间；合并被行内时间打断的标题碎片
    def mins(t):
        h, m = t.split(":")
        return int(h) * 60 + int(m)
    for i, it in enumerate(items):
        if mins(it["end"]) <= mins(it["start"]):
            nxt = next((x["start"] for x in items[i + 1:] if mins(x["start"]) > mins(it["start"])), None)
            it["end"] = nxt or it["start"]
    merged = []
    for it in items:
        if merged and merged[-1]["titles"][0].endswith("（"):
            merged[-1]["titles"][0] += it["titles"][0].replace("）", "")
            merged[-1]["end"] = it["end"]
        elif mins(it["end"]) > mins(it["start"]):
            merged.append(it)
    return merged


def to_dated(rows, monday: date):
    out = []
    for row in rows:
        titles = row["titles"]
        for i in range(7):
            title = titles[i] if len(titles) >= 7 else titles[0]
            day = monday + timedelta(days=i)
            sh, sm = row["start"].split(":")
            eh, em = row["end"].split(":")
            sh, sm, eh, em = int(sh), int(sm), int(eh), int(em)
            if sh > 23 or eh > 24:
                continue
            s = datetime(day.year, day.month, day.day, sh, sm, tzinfo=TZ)
            e = datetime(day.year, day.month, day.day, 0, em, tzinfo=TZ) if eh == 24 else \
                datetime(day.year, day.month, day.day, eh, em, tzinfo=TZ)
            if e <= s:
                e += timedelta(days=1)
            out.append({"s": s.isoformat(), "e": e.isoformat(), "title": title})
    return out


def main():
    today = datetime.now(TZ).date()
    monday = today - timedelta(days=today.isoweekday() - 1)
    result = {}
    for href, title in channels().items():
        try:
            rows = parse(fetch(BASE + href))
        except Exception:
            continue
        if not rows:
            rows = parse_text(fetch(BASE + href))
        if rows:
            result[href] = {"title": title, "rows": len(rows),
                            "programmes": to_dated(rows, monday)}
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print("channels parsed:", len(result))
    for k, v in list(result.items())[:5]:
        print(f"  {k:<22} {v['title'][:22]:<24} rows={v['rows']} progs={len(v['programmes'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())