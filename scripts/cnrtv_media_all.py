#!/usr/bin/env python3
"""枚举 cnrtv 媒体页 /media<N>.html，生成 tmp/cnrtv-media-all.json。

结构（align_channels.py 的输入）：
  { "media3": { "title": "北京广播电视台 2026年广播节目时间表", "stations": { "epg123": "北京新闻广播" } } }
走 cnrtv.fetch() 的磁盘缓存，重跑只拉新页面。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "adapters"))
import cnrtv as A  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tmp" / "cnrtv-media-all.json"
MAX_MEDIA = 230
TITLE = re.compile(r"<title>(.*?)</title>", re.S)


def main() -> int:
    pages = {}
    for m in range(1, MAX_MEDIA + 1):
        try:
            page = A.fetch(f"/media{m}.html")
        except Exception:
            continue
        stations = {}
        for eid, name in re.findall(r'href="/epg(\d+)\.html"[^>]*title="([^"]+)"', page):
            stations.setdefault(eid, name.strip())
        if not stations:
            continue
        t = TITLE.search(page)
        title = re.sub(r"\s+", " ", t.group(1)).strip() if t else f"media{m}"
        pages[f"media{m}"] = {"title": title, "stations": stations}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(pages, ensure_ascii=False, indent=1), encoding="utf-8")
    total = len({e for v in pages.values() for e in v["stations"]})
    print(f"media pages: {len(pages)}  stations: {total}  -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
