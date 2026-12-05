#!/usr/bin/env python3
"""央视网（CNTV）电视节目单适配器。

映射取自本仓库 rules/upstream-channels.tsv（upstream site_id -> 本地 channel_id，自锚点仓库 git 历史找回），
接口：https://api.cntv.cn/epg/getEpgInfoByChannelNew?serviceId=tvcctv&c=<site_id>&d=<YYYYMMDD>
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
from collector.paths import resolve_rules_root  # noqa: E402  规则根目录（CNEPG_RULES_DIR，默认 <仓库根>/rules/）
MAP = resolve_rules_root(ROOT) / "upstream-channels.tsv"  # 锚点仓库已移除 epg/，映射在 cnepg 维护
OUT = ROOT / "tmp" / "cntv-tv.json"
API = "https://api.cntv.cn/epg/getEpgInfoByChannelNew"
TZ = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"


def load_map():
    rows = []
    for line in MAP.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 6:
            continue
        rows.append({"site_id": parts[1], "channel_id": parts[4]})
    return rows


def fetch(site_id: str, day: str):
    url = f"{API}?serviceId=tvcctv&c={site_id}&d={day}"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def main() -> int:
    rows = load_map()
    print("mapping rows:", len(rows))
    today = datetime.now(TZ).date()
    days = [(today + timedelta(days=i)).strftime("%Y%m%d") for i in range(3)]
    result = {}
    ok = 0
    for row in rows:
        progs = []
        for day in days:
            try:
                doc = fetch(row["site_id"], day)
            except Exception:
                continue
            items = ((doc.get("data") or {}).get(row["site_id"]) or {}).get("list") or []
            for it in items:
                try:
                    s, e = int(it["startTime"]), int(it["endTime"])
                except (KeyError, TypeError, ValueError):
                    continue
                title = (it.get("title") or "").strip()
                if title and e > s:
                    progs.append({"s": datetime.fromtimestamp(s, TZ).isoformat(),
                                  "e": datetime.fromtimestamp(e, TZ).isoformat(),
                                  "title": title})
            time.sleep(0.15)
        if progs:
            progs.sort(key=lambda x: x["s"])
            result.setdefault(row["channel_id"], []).extend(progs)
            ok += 1
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    total = sum(len(v) for v in result.values())
    print(f"channels with data: {ok}  programmes: {total}  -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())