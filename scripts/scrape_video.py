#!/usr/bin/env python3
"""视频元数据刮削：电影 / 电视剧 / 动漫。

用法：
  python scripts/scrape_video.py --kind anime --q "葬送的芙莉莲"
  python scripts/scrape_video.py --kind movie --q "流浪地球"
  python scripts/scrape_video.py --kind tv --q "dark"

产物：dist/scrape/video/<kind>/<slug>.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "adapters"))
import video_sources as S  # noqa: E402
import scrape_core as CORE  # noqa: E402

TZ = timezone(timedelta(hours=8))
OUT = ROOT / "dist" / "scrape" / "video"


def slugify(text: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text or "").strip("-")
    return (s or "unknown")[:60]


BREAKER = CORE.Breaker(threshold=2, cooldown=180)


def collect(kind: str, query: str, limit: int):
    results, errors, skipped = {}, {}, []
    for name, fn in S.PROVIDERS.items():
        if not BREAKER.allow(name):
            skipped.append(name)
            continue
        try:
            rows = fn(query, kind=kind, limit=limit)
            if rows:
                results[name] = rows
                BREAKER.ok(name)
            else:
                BREAKER.fail(name)
        except Exception as e:
            BREAKER.fail(name)
            errors[name] = f"{type(e).__name__}: {e}"[:120]
    if skipped:
        errors["_skipped_by_breaker"] = skipped
    return results, errors


def merge(results: dict, query: str):
    clusters = {}
    for provider, rows in results.items():
        for r in rows:
            key = re.sub(r"\W+", "", (r.get("title") or "").lower())
            if not key:
                continue
            c = clusters.setdefault(key, {"titles": set(), "years": set(),
                                          "covers": [], "summaries": [], "sources": []})
            if r.get("title"):
                c["titles"].add(r["title"])
            if r.get("original_title"):
                c["titles"].add(r["original_title"])
            if r.get("year"):
                c["years"].add(r["year"])
            if r.get("cover"):
                c["covers"].append(r["cover"])
            if r.get("summary"):
                c["summaries"].append(r["summary"])
            c["sources"].append({"provider": provider, "id": r.get("provider_id")})
    items = []
    for c in clusters.values():
        items.append({
            "title": sorted(c["titles"], key=len)[0] if c["titles"] else None,
            "titleVariants": sorted(c["titles"]),
            "year": min(c["years"]) if c["years"] else None,
            "cover": c["covers"][0] if c["covers"] else None,
            "summary": max(c["summaries"], key=len) if c["summaries"] else None,
            "sources": c["sources"],
            "confidence": len({s["provider"] for s in c["sources"]}),
        })
    for it in items:
        it["title"] = CORE.clean_title(it.get("title") or "")
        it["score"] = CORE.confidence(it, query)
    items.sort(key=lambda x: (-x["score"], -x["confidence"]))
    return items


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", default="movie", choices=["movie", "tv", "anime"])
    ap.add_argument("--q", required=False)
    ap.add_argument("--batch", required=False, help="TSV: kind<TAB>query")
    ap.add_argument("--limit", type=int, default=5)
    args = ap.parse_args()
    jobs = []
    if args.q:
        jobs.append((args.kind, args.q))
    if args.batch:
        for line in Path(args.batch).read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            parts = line.split("\t")
            jobs.append((parts[0], parts[1]))
    if not jobs:
        ap.error("需要 --q 或 --batch")
    for kind, q in jobs:
        results, errors = collect(kind, q, args.limit)
        items = merge(results, q)
        doc = {"schema": "cnepg/video/v1", "kind": kind, "query": q,
               "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
               "providers": sorted(results), "errors": errors, "items": items}
        path = OUT / kind / (slugify(q) + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{kind:<6} {q:<18} items={len(items):<3} "
              f"providers={','.join(doc['providers']) or '-'} -> {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())