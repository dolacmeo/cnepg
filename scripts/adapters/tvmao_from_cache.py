#!/usr/bin/env python3
"""从 tvmao 缓存目录增量构建节目单（可在抓取中断后使用）。"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "adapters"))
import tvmao_tv as T  # noqa: E402

TZ = timezone(timedelta(hours=8))
CACHE = ROOT / "tmp" / "tvmao-cache"
MAP = ROOT / "tmp" / "tvmao-map.json"
OUT = ROOT / "tmp" / "tvmao-tv.json"


def main() -> int:
    mapping = json.loads(MAP.read_text(encoding="utf-8"))
    today = datetime.now(TZ).date()
    slug2cid = {v: k for k, v in mapping.items()}
    by_slug = {}
    for f in CACHE.glob("*.html"):
        m = re.match(r"(.+)-w(\d+)\.html$", f.name)
        if not m:
            continue
        slug = m.group(1).replace("_", "/")
        by_slug.setdefault(slug, {})[int(m.group(2))] = f
    print(f"cached slugs: {len(by_slug)}")
    result = {}
    for slug, pages in by_slug.items():
        cid = slug2cid.get(slug)
        if not cid:
            continue
        progs = []
        for w, f in sorted(pages.items()):
            day = None
            for i in range(14):
                cand = today + timedelta(days=i)
                if T.week_index(cand, today) == w:
                    day = cand
                    break
            if day is None:
                continue
            html = f.read_text(encoding="utf-8")
            progs.extend(T.parse_day(html, day))
        if progs:
            progs.sort(key=lambda x: x["s"])
            result[cid] = progs
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"channels: {len(result)}  programmes: {sum(len(v) for v in result.values())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())