#!/usr/bin/env python3
"""音乐元数据刮削：多源查询 → 归一化 → 合并 → 落盘。

用法（完整 CLI 契约见 docs/scraping.md §5）：
  python scripts/scrape_music.py --kind track --q "coldplay yellow"
  python scripts/scrape_music.py --kind album --q "范特西" --contract v2
  python scripts/scrape_music.py --batch queries.tsv --json

产物：<out>/music/<kind>/<slug>.json（默认 out = dist/scrape）
  --contract v1 → cnepg/music/v1（旧契约，保留一个发布周期）
  --contract v2 → cnepg/music/v2（默认；v1 基础上增 lyrics / cover{url,source,license} / sources[].license）

退出码：0 全部 job 成功（允许「查不到」的空结果）；1 至少一个 job 的所有源都失败或写盘失败；2 参数错误。
幂等：同一输入两次运行，除 generatedAt 外字节一致（键排序、固定缩进、原子替换）。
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
import lyrics_sources as LYRICS  # noqa: E402
import music_sources as S  # noqa: E402
import scrape_core as CORE  # noqa: E402

TZ = timezone(timedelta(hours=8))
OUT = ROOT / "dist" / "scrape"
KINDS = ("track", "album", "artist")
BREAKER = CORE.Breaker(threshold=2, cooldown=180)
LYRICS_BREAKER = CORE.Breaker(threshold=3, cooldown=300)

V1_FIELDS = ("title", "titleVariants", "artists", "album", "year", "cover", "sources", "confidence", "score")
V2_FIELDS = ("title", "titleVariants", "artists", "album", "year", "cover", "lyrics", "sources", "confidence", "score")


def slugify(text: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text or "").strip("-")
    return (s or "unknown")[:60]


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
                c["covers"].append({"url": r["cover"], "provider": provider})
            c["sources"].append({"provider": provider, "id": r.get("provider_id")})
    items = []
    for _key, c in clusters.items():
        cover = c["covers"][0] if c["covers"] else None
        items.append({
            "title": sorted(c["titles"], key=len)[0] if c["titles"] else None,
            "titleVariants": sorted(c["titles"]),
            "artists": sorted(c["artists"]),
            "album": sorted(c["albums"], key=len)[0] if c["albums"] else None,
            "year": min(c["years"]) if c["years"] else None,
            "cover": cover["url"] if cover else None,
            "_cover_source": cover["provider"] if cover else None,
            "sources": c["sources"],
            "confidence": len({s["provider"] for s in c["sources"]}),
        })
    for it in items:
        it["title"] = CORE.clean_title(it.get("title") or "")
        it["score"] = CORE.confidence(it, query, artist=artist)
    items.sort(key=lambda x: (-x["score"], -x["confidence"]))
    return items


def cover_license(item: dict) -> str:
    """封面 → license 取值：Cover Art Archive 的图版权归原权利人，其余按源取值。"""
    src = item.get("_cover_source")
    if not src:
        return "none-declared"
    if src == "coverart":
        return "owner-copyright"
    return S.license_of(src)


def enrich(kind: str, items: list[dict], top: int, errors: dict) -> None:
    """契约 v2 的补全：歌词（LRCLIB）与缺封面的专辑封面（Cover Art Archive）。只处理排序前 top 条。"""
    for it in items[:max(0, top)]:
        if kind == "track" and LYRICS_BREAKER.allow("lrclib"):
            try:
                got = LYRICS.lyrics_for(it.get("title") or "", (it.get("artists") or [""])[0], it.get("album") or "")
            except Exception as e:
                got = None
                LYRICS_BREAKER.fail("lrclib")
                errors["lrclib"] = f"{type(e).__name__}: {e}"[:120]
            if got:
                LYRICS_BREAKER.ok("lrclib")
                it["lyrics"] = got
        elif kind == "track":
            skipped = errors.setdefault("_skipped_by_breaker", [])
            if isinstance(skipped, list) and "lrclib" not in skipped:
                skipped.append("lrclib")
        if kind == "album" and not it.get("cover"):
            mb = next((s for s in it.get("sources") or [] if s.get("provider") == "musicbrainz"), None)
            url = S.coverart(mb.get("id")) if mb and mb.get("id") else None
            if url:
                it["cover"] = url
                it["_cover_source"] = "coverart"


def doc_v1(kind: str, query: str, results: dict, errors: dict, items: list[dict]) -> dict:
    return {
        "schema": "cnepg/music/v1",
        "kind": kind,
        "query": query,
        "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
        "providers": sorted(results),
        "errors": errors,
        "items": [{k: it.get(k) for k in V1_FIELDS} for it in items],
    }


def doc_v2(kind: str, query: str, results: dict, errors: dict, items: list[dict]) -> dict:
    out = []
    for it in items:
        row = {k: it.get(k) for k in V2_FIELDS if k not in ("cover", "sources")}
        row["cover"] = (
            {"url": it["cover"], "source": it.get("_cover_source"), "license": cover_license(it)}
            if it.get("cover") else None
        )
        # sources[].license：每个命中源带上自己的许可取值（来源与许可一一对应）
        row["sources"] = [{"provider": s.get("provider"), "id": s.get("id"),
                           "license": S.license_of(str(s.get("provider") or ""))}
                          for s in it.get("sources") or []]
        if row.get("lyrics") is None:
            row.pop("lyrics", None)   # 契约：无歌词时省略该字段，不写 null
        out.append({k: row[k] for k in V2_FIELDS if k in row})
    return {
        "schema": "cnepg/music/v2",
        "kind": kind,
        "query": query,
        "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"),
        "providers": sorted(results),
        "errors": errors,
        "items": out,
    }


def write_doc(doc: dict, out_root: Path, kind: str, query: str) -> Path:
    """原子写入（临时文件 + os.replace）；键排序与固定缩进保证同一输入字节稳定。"""
    path = out_root / "music" / kind / (slugify(query) + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return path


def read_batch(path: str, allowed: set[str] | None = None) -> list[tuple[str, str]]:
    """读 TSV（kind<TAB>query）。畸形行、未知 kind 一律抛 ValueError（由 main 转成退出码 2）。

    kind 会拼进输出目录，因此必须过白名单；缺列、空列、未知 kind 都拒绝（多余列忽略），避免滑到别的路径或半截 job。
    """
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
    ap = argparse.ArgumentParser(description="音乐元数据刮削（多源 → 合并 → 落盘）")
    ap.add_argument("--kind", default="track", choices=["track", "album", "artist"])
    ap.add_argument("--q", required=False)
    ap.add_argument("--batch", required=False, help="TSV: kind<TAB>query")
    ap.add_argument("--limit", type=int, default=5, help="每个源最多取几条候选（默认 5）")
    ap.add_argument("--artist", default=None, help="可选：用艺人名压制同名翻唱")
    ap.add_argument("--contract", choices=["v1", "v2"], default="v2",
                    help="输出契约版本（默认 v2；v1 保留一个发布周期）")
    ap.add_argument("--enrich-top", type=int, default=3,
                    help="v2 只对排序前 N 条补歌词 / 封面（默认 3，0 关闭）")
    ap.add_argument("--no-enrich", action="store_true", help="v2 也不做网络补全（只用搜索结果）")
    ap.add_argument("--out", default=None, help="产物根目录（默认 dist/scrape；写入 <out>/music/<kind>/）")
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
    report = {"schema": "cnepg/scrape/v1", "tool": "scrape_music", "contract": args.contract,
              "startedAt": datetime.now(TZ).isoformat(timespec="seconds"), "out": str(out_root),
              "jobs": []}
    rc = 0
    for kind, q in jobs:
        t0 = time.time()
        results, errors = collect(kind, q, args.limit)
        items = merge(kind, q, results, artist=args.artist)
        if args.contract == "v2" and not args.no_enrich:
            enrich(kind, items, args.enrich_top, errors)
        doc = (doc_v2 if args.contract == "v2" else doc_v1)(kind, q, results, errors, items)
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
            print(f"{kind:<7} {q:<20} items={len(doc['items']):<3} providers={providers} -> {path.name}")
    report["breaker"] = {"providers": BREAKER.state(), "lyrics": LYRICS_BREAKER.state()}
    report["finishedAt"] = datetime.now(TZ).isoformat(timespec="seconds")
    report["elapsedMs"] = round((time.time() - started) * 1000)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=1))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
