#!/usr/bin/env python3
"""抽检：把中国广播网官方周表与 site/ 里的中国之声分片逐档比对。"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "adapters"))
import cnr as C  # noqa: E402

TZ = timezone(timedelta(hours=8))


def main() -> int:
    today = datetime.now(TZ).date()
    monday = today - timedelta(days=today.isoweekday() - 1)
    official = C.to_dated(C.parse(C.fetch(C.BASE + "erji/zgzs.html")), monday)
    day = monday.isoformat()
    frag = ROOT / "site" / "d" / day / "zgzs.cn.json"
    if not frag.exists():
        print("缺分片:", frag)
        return 1
    mine = json.loads(frag.read_text(encoding="utf-8"))
    print("来源:", mine["source"], "| 官方档数:", len(official), "| 分片档数:", len(mine["programmes"]))
    by_start = {p["s"]: p["title"] for p in mine["programmes"]}
    same = 0
    total = 0
    for p in official:
        if p["s"][:10] != day:
            continue
        total += 1
        hit = by_start.get(p["s"])
        if hit and (hit[:3] in p["title"] or p["title"][:3] in hit):
            same += 1
    print("官方 %d 档，同时段且标题前 3 字一致 %d 档" % (total, same))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())