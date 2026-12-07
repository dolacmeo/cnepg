#!/usr/bin/env python3
"""视频元数据刮削：电影 / 电视剧 / 动漫（契约 cnepg/video/v1）。

用法（完整 CLI 契约见 docs/scraping.md §5）：
  python scripts/scrape_video.py --kind anime --q "葬送的芙莉莲"
  python scripts/scrape_video.py --kind movie --q "流浪地球"
  python scripts/scrape_video.py --batch queries.tsv --json

产物：<out>/video/<kind>/<slug>.json（默认 out = dist/scrape）
退出码：0 全部 job 成功（允许「查不到」的空结果）；1 至少一个 job 的所有源都失败或写盘失败；2 参数错误。
幂等：同一输入两次运行，除 generatedAt 外字节一致。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "adapters"))
import scrape_core as CORE  # noqa: E402
import video_sources as S  # noqa: E402

TZ = timezone(timedelta(hours=8))
OUT = ROOT / "dist" / "scrape"
KINDS = ("movie", "tv", "anime")
BREAKER = CORE.Breaker(threshold=2, cooldown=180)
FIELDS = ("title", "titleVariants", "year", "cover", "summary", "sources", "confidence", "score")


def slugify(text: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text or "").strip("-")
    return (s or "unknown")[:60]


def collect(kind: str, query: str, limit: int):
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


def build_doc(kind: str, query: str, results: dict, errors: dict, items: list[dict]) -> dict:
    return {
        "schema": "cnepg/video/v1",
        "kind": kind,
        "query": query,
        "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
        "providers": sorted(results),
        "errors": errors,
        "items": [{k: it.get(k) for k in FIELDS} for it in items],
    }


def write_doc(doc: dict, out_root: Path, kind: str, query: str) -> Path:
    """原子写入（临时文件 + os.replace）；键排序与固定缩进保证同一输入字节稳定。"""
    path = out_root / "video" / kind / (slugify(query) + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return path


def read_batch(path: str, allowed: set[str] | None = None) -> list[tuple[str, str]]:
    """读 TSV（kind<TAB>query）。畸形行、未知 kind 一律抛 ValueError（由 main 转成退出码 2）。"""
    kinds = allowed or set(KINDS)
    jobs = []
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            raise ValueError(f"{path}:{lineno}: 需要 kind<TAB>query，收到 {line!r}")
        kind = parts[0]
        if kind not in kinds:
            raise ValueError(f"{path}:{lineno}: kind {kind!r} 不在 {sorted(kinds)}")
        jobs.append((kind, parts[1]))
    return jobs


def main() -> int:
    ap = argparse.ArgumentParser(description="影视元数据刮削（多源 → 合并 → 落盘）")
    ap.add_argument("--kind", default="movie", choices=["movie", "tv", "anime"])
    ap.add_argument("--q", required=False)
    ap.add_argument("--batch", required=False, help="TSV: kind<TAB>query")
    ap.add_argument("--limit", type=int, default=5, help="每个源最多取几条候选（默认 5）")
    ap.add_argument("--out", default=None, help="产物根目录（默认 dist/scrape；写入 <out>/video/<kind>/）")
    ap.add_argument("--json", action="store_true", help="stdout 只输出一份 JSON 运行报告")
    ap.add_argument("--quiet", action="store_true", help="不打印逐条摘要（错误信息仍走 stderr）")
    args = ap.parse_args()
    jobs = []
    if args.q:
        jobs.append((args.kind, args.q))
    if args.batch:
        try:
            jobs += read_batch(args.batch, set(KINDS))
        except (OSError, ValueError) as exc:
            print(f"--batch 无法使用：{exc}", file=sys.stderr)
            return 2
    if not jobs:
        ap.error("需要 --q 或 --batch")
    out_root = Path(args.out).resolve() if args.out else OUT
    started = time.time()
    report = {"schema": "cnepg/scrape/v1", "tool": "scrape_video", "contract": "v1",
              "startedAt": datetime.now(TZ).isoformat(timespec="seconds"), "out": str(out_root),
              "jobs": []}
    rc = 0
    for kind, q in jobs:
        t0 = time.time()
        results, errors = collect(kind, q, args.limit)
        items = merge(results, q)
        doc = build_doc(kind, q, results, errors, items)
        try:
            path = write_doc(doc, out_root, kind, q)
        except OSError as exc:
            print(f"写盘失败 {q}: {exc}", file=sys.stderr)
            report["jobs"].append({"kind": kind, "query": q, "error": str(exc)})
            rc = 1
            continue
        report["jobs"].append({"kind": kind, "query": q, "out": str(path), "schema": doc["schema"],
                               "items": len(doc["items"]), "providers": doc["providers"],
                               "errors": doc["errors"], "elapsedMs": round((time.time() - t0) * 1000)})
        if not results and errors:
            rc = 1
        if not args.quiet and not args.json:
            providers = ",".join(doc["providers"]) or "-"
            print(f"{kind:<6} {q:<18} items={len(doc['items']):<3} providers={providers} -> {path.name}")
    report["breaker"] = {"providers": BREAKER.state()}
    report["finishedAt"] = datetime.now(TZ).isoformat(timespec="seconds")
    report["elapsedMs"] = round((time.time() - started) * 1000)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=1))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
