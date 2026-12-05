#!/usr/bin/env python3
"""把 site/ 统一分片导出为标准 XMLTV（guide.xml）。

- 频道 id 直接用 cnrtinfos 的 channel_id；
- 时间按 XMLTV 规范写成 YYYYMMDDHHMMSS +0800；
- 同时输出频道清单与节目计数，便于下游对齐。
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
OUT = ROOT / "dist" / "guide.xml"


def xmltv_time(iso: str) -> str:
    dt = datetime.fromisoformat(iso)
    return dt.strftime("%Y%m%d%H%M%S %z")


def main() -> int:
    index = json.loads((SITE / "index.json").read_text(encoding="utf-8"))
    frags = sorted((SITE / "d").rglob("*.json"))
    programmes = defaultdict(list)
    for p in frags:
        d = json.loads(p.read_text(encoding="utf-8"))
        programmes[d["id"]].extend(d["programmes"])
    root = ET.Element("tv", {"generator-info-name": "cnepg",
                             "generator-info-url": "https://github.com/dolacmeo/cnepg",
                             "date": datetime.now().strftime("%Y%m%d%H%M%S")})
    chans = {c["id"]: c for c in index["channels"] if c["id"] in programmes}
    for cid, c in chans.items():
        ch = ET.SubElement(root, "channel", {"id": cid})
        ET.SubElement(ch, "display-name").text = c.get("name") or cid
        if c.get("number"):
            ET.SubElement(ch, "display-name").text = str(c["number"])
    total = 0
    for cid in chans:
        # 跨零点的档可能与次日 00:00 首档相撞：沿整条时间轴按同一规则裁到下一档开始
        rows = sorted(programmes[cid], key=lambda x: x["s"])
        clipped = []
        for i, r in enumerate(rows):
            if i + 1 < len(rows) and rows[i + 1]["s"] < r["e"]:
                r = {**r, "e": rows[i + 1]["s"]}
            if r["e"] > r["s"]:
                clipped.append(r)
        for prog in clipped:
            el = ET.SubElement(root, "programme", {"start": xmltv_time(prog["s"]),
                                                   "stop": xmltv_time(prog["e"]),
                                                   "channel": cid})
            ET.SubElement(el, "title").text = prog["title"]
            total += 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(root, space="  ")
    ET.ElementTree(root).write(OUT, encoding="utf-8", xml_declaration=True)
    print(f"channels: {len(chans)}  programmes: {total}  bytes: {OUT.stat().st_size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())