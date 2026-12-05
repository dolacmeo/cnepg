#!/usr/bin/env python3
"""枚举 cnrtv 地区页（/s/epg/a-<id>-c-0.html），补媒体页没收录的台。"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"}
LO, HI = 1, 600


def get(url):
    try:
        raw = urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=12).read(600000)
    except Exception:
        return None
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def main():
    found = {}
    for rid in range(LO, HI + 1):
        page = get(f"https://cnrtv.cn/s/epg/a-{rid}-c-0.html")
        if not page:
            continue
        for eid, name in re.findall(r'href="/epg(\d+)\.html"[^>]*title="([^"]+)"', page):
            found.setdefault(eid, name.strip())
        time.sleep(0.15)
    pages = json.loads((ROOT / "tmp" / "cnrtv-media-all.json").read_text(encoding="utf-8"))
    known = set()
    for v in pages.values():
        known |= set(v["stations"])
    extra = {e: re.sub(r"节目预告|节目时间表|节目表$", "", n).strip()
             for e, n in found.items() if e not in known}
    (ROOT / "tmp" / "cnrtv-extra-stations.json").write_text(
        json.dumps(extra, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"region stations: {len(found)}, extra beyond media pages: {len(extra)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())