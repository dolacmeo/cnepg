#!/usr/bin/env python3
"""G2-08：昨日回扑。T 日用新出片的 site/d/<D-1>/ 与已归档 bundle dist/bundle/<D-1>/site/d/<D-1>/ 比对，
生成修正并给归档追加新版本（append-only：corrections-v<n>.json + manifest-v<n>.json，旧文件字节不变）。

没有 D-1 归档、或 D-1 分片与归档完全一致时，不做任何事（退出 0）。
用法：python scripts/apply_corrections.py [--date T]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TZ = timezone(timedelta(hours=8))
sys.path.insert(0, str(ROOT / "scripts"))
from merge_sources import bump_revision, compute_corrections  # noqa: E402


def load_day(d: Path) -> dict:
    out = {}
    if not d.exists():
        return out
    for p in sorted(d.glob("*.json")):
        doc = json.loads(p.read_text(encoding="utf-8"))
        out[doc["id"]] = doc["programmes"]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    args = ap.parse_args()
    T = datetime.fromisoformat(args.date).date() if args.date else datetime.now(TZ).date()
    D1 = (T - timedelta(days=1)).isoformat()
    bundle = ROOT / "dist" / "bundle" / D1
    if not (bundle / "manifest.json").exists():
        print(json.dumps({"D1": D1, "skipped": "no archived bundle"}, ensure_ascii=False))
        return 0
    new = load_day(ROOT / "site" / "d" / D1)
    old = load_day(bundle / "site" / "d" / D1)
    if not new:
        print(json.dumps({"D1": D1, "skipped": "no fresh fragments"}, ensure_ascii=False))
        return 0
    total = {"added": 0, "removed": 0, "changed": 0}
    for cid in sorted(set(new) | set(old)):
        diff = compute_corrections(old.get(cid, []), new.get(cid, []))
        total["added"] += len(diff["added"])
        total["removed"] += len(diff["removed"])
        total["changed"] += len(diff["changed"])
    if not any(total.values()):
        print(json.dumps({"D1": D1, "corrections": total, "action": "none"}, ensure_ascii=False))
        return 0
    note = f"T 日回扑：+{total['added']} -{total['removed']} ~{total['changed']}"
    rev = bump_revision(bundle, note, corrections={"D": D1, "comparedAt": datetime.now(TZ).isoformat(timespec="seconds"), "totals": total})
    print(json.dumps({"D1": D1, "corrections": total, "revision": rev}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
