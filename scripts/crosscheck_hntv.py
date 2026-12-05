#!/usr/bin/env python3
"""用河南广播网（官方）的「当前节目」抽查 cnrtv 节目表的准确性。"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "adapters"))
import hntv as HN  # noqa: E402

TZ = timezone(timedelta(hours=8))
SITE = ROOT / "site"
CHANNELS = Path(os.environ.get("CNRTINFOS_PATH", str(Path(__file__).resolve().parent.parent.parent / "cnrtinfos"))) / "dist" / "cnrtinfos.json"


def norm(s: str) -> str:
    s = re.sub(r"《|》|【|】|\(|\)|（|）| |重播[:：]?", "", s or "")
    s = re.sub(r"-\d{4}-\d+$", "", s)
    return s.strip().lower()


def loose(s: str) -> str:
    """频道名宽松化：去掉台名里的类别词，便于跨源匹配。"""
    s = re.sub(r"[\s·・\-—_()（）]", "", s or "")
    for w in ("人民广播电台", "广播电台", "广播", "电台", "频率",
              "交通", "综合", "新闻", "音乐", "文艺", "之声"):
        s = s.replace(w, "")
    return s.lower()


def similar(a: str, b: str) -> float:
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio()


def main() -> int:
    big = json.loads(CHANNELS.read_text(encoding="utf-8"))
    radio = [c for c in big["channels"] if c.get("mediaType") == "radio"]
    by_name = {}
    for c in radio:
        for name in [c["name"], *(c.get("aliases") or [])]:
            by_name.setdefault(norm(name), c["id"])
    rows = []
    for group in (1, 2, 3, 4):
        try:
            rows.extend(HN.call(f"/getAuth/live/class/program/{group}"))
        except Exception:
            continue
    today = datetime.now(TZ).date().isoformat()
    checked = matched = same = partial = 0
    misses = []
    for item in rows:
        name, slot, now = item.get("name"), item.get("time"), item.get("live")
        if not (name and slot and now):
            continue
        cid = by_name.get(norm(name))
        if not cid:
            for key, val in by_name.items():
                if loose(key) and loose(key) == loose(name):
                    cid = val
                    break
        if not cid:
            continue
        frag = SITE / "d" / today / f"{cid}.json"
        if not frag.exists():
            continue
        checked += 1
        try:
            sh, eh = slot.split("-")[:2]
            start = datetime.fromisoformat(f"{today}T{sh.strip()}:00+08:00")
        except Exception:
            continue
        progs = json.loads(frag.read_text(encoding="utf-8"))["programmes"]
        hit = None
        for p in progs:
            s = datetime.fromisoformat(p["s"]); e = datetime.fromisoformat(p["e"])
            if s <= start < e:
                hit = p["title"]
                break
        if hit is None:
            misses.append((name, now, "no-slot"))
            continue
        matched += 1
        a, b = norm(now), norm(hit)
        score = similar(a, b)
        if a == b or score >= 0.9:
            same += 1
        elif a in b or b in a or score >= 0.7:
            partial += 1
        else:
            misses.append((name, now, hit, round(score, 2)))
    print(f"官方有当前节目且能对上的频道: {checked}")
    print(f"cnrtv 有对应时段: {matched}")
    print(f"  完全一致: {same}")
    print(f"  部分一致: {partial}")
    print(f"  不一致: {len(misses)}")
    for m in misses[:10]:
        print("   ", m)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())