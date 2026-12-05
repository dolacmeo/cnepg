#!/usr/bin/env python3
"""音乐元数据刮削：多源查询 → 归一化 → 合并 → 落盘。

用法：
  python scripts/scrape_music.py --kind track --q "周杰伦 晴天"
  python scripts/scrape_music.py --kind album --q "范特西"
  python scripts/scrape_music.py --kind artist --q "周杰伦"
  python scripts/scrape_music.py --batch queries.tsv

产物：dist/scrape/music/<kind>/<slug>.json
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
import music_sources as S  # noqa: E402
import scrape_core as CORE  # noqa: E402

TZ = timezone(timedelta(hours=8))
OUT = ROOT / "dist" / "scrape" / "music"


def slugify(text: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text or "").strip("-")
    return (s or "unknown")[:60]


BREAKER = CORE.Breaker(threshold=2, cooldown=180)


def collect(kind: str, query: str, limit: int = 5):
    """串行查询；单源失败只记录，连续失败触发熔断。"""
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


def merge(kind: str, query: str, results: dict, artist: str | None = None):  # noqa: C901
    """按 (标题归一, 首位艺人归一) 聚类，多条同簇合并来源。"""
    clusters = {}
    for provider, rows in results.items():
        for r in rows:
            key = (re.sub(r"\W+", "", (r.get("title") or "").lower()),
                   re.sub(r"\W+", "", ((r.get("artists") or [""])[0] or "").lower()))
            c = clusters.setdefault(key, {"titles": set(), "artists": set(),
                                          "albums": set(), "years": set(),
                                          "covers": [], "sources": []})
            if r.get("title"):
                c["titles"].add(r["title"])
            for a in (r.get("artists") or []):
                if a:
                    c["artists"].add(a)
            if r.get("album"):
                c["albums"].add(r["album"])
            if r.get("year"):
                c["years"].add(r["year"])
            if r.get("cover"):
                c["covers"].append(r["cover"])
            c["sources"].append({"provider": provider, "id": r.get("provider_id")})
    items = []
    for key, c in clusters.items():
        items.append({
            "title": sorted(c["titles"], key=len)[0] if c["titles"] else None,
            "titleVariants": sorted(c["titles"]),
            "artists": sorted(c["artists"]),
            "album": sorted(c["albums"], key=len)[0] if c["albums"] else None,
            "year": min(c["years"]) if c["years"] else None,
            "cover": c["covers"][0] if c["covers"] else None,
            "sources": c["sources"],
            "confidence": len({s["provider"] for s in c["sources"]}),
        })
    for it in items:
        it["title"] = CORE.clean_title(it.get("title") or "")
        it["score"] = CORE.confidence(it, query, artist=artist)
    items.sort(key=lambda x: (-x["score"], -x["confidence"]))
    return items


def run(kind: str, query: str, limit: int, artist: str | None = None) -> dict:
    results, errors = collect(kind, query, limit)
    items = merge(kind, query, results, artist=artist)
    doc = {
        "schema": "cnepg/music/v1",
        "kind": kind,
        "query": query,
        "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
        "providers": sorted(results),
        "errors": errors,
        "items": items,
    }
    return doc


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", default="track", choices=["track", "album", "artist"])
    ap.add_argument("--q", required=False)
    ap.add_argument("--batch", required=False, help="TSV: kind<TAB>query")
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--artist", default=None, help="可选：用艺人名压制同名翻唱")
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
        doc = run(kind, q, args.limit, artist=args.artist)
        path = OUT / kind / (slugify(q) + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{kind:<7} {q:<20} items={len(doc['items']):<3} "
              f"providers={','.join(doc['providers']) or '-'} -> {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())