#!/usr/bin/env python3
"""OPS-02 缓存治理 + OPS-03 过期清理（默认干跑，--apply 才删）。

规则来自 epg/ops.json：
  - 缓存 TTL：tmp/cnrtv-cache 26 分钟、tmp/tvmao-cache 每日（TODO 口径）
  - tmp/ 总量上限 100 MB：超限按 mtime 从旧到新删缓存文件
  - site/d/ 只保留最近 N 天（默认 7）；dist/bundle 保留 30 天；dist/collection 保留 7 天
  - 永不触碰 neverTouch 列表
用法：python scripts/cleanup.py [--apply]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "epg" / "ops.json").read_text(encoding="utf-8"))
MIB = 1024 * 1024


def plan():
    now = time.time()
    today = date.today()
    actions: list[tuple[str, str]] = []

    def stale(path: Path, ttl_min: int):
        return now - path.stat().st_mtime > ttl_min * 60

    for rel, ttl_min in CFG["cacheTtlMinutes"].items():
        d = ROOT / rel
        if not d.exists():
            continue
        for p in d.iterdir():
            if p.is_file() and stale(p, ttl_min):
                actions.append(("ttl", str(p.relative_to(ROOT))))

    tmp = ROOT / "tmp"
    if tmp.exists():
        files = [p for p in tmp.rglob("*") if p.is_file()]
        total = sum(p.stat().st_size for p in files)
        if total > CFG["tmpMaxMB"] * MIB:
            cache_files = sorted((p for p in files if "cache" in p.parts), key=lambda p: p.stat().st_mtime)
            for p in cache_files:
                if total <= CFG["tmpMaxMB"] * MIB:
                    break
                total -= p.stat().st_size
                actions.append(("cap", str(p.relative_to(ROOT))))

    keep_from = (today - timedelta(days=CFG["siteKeepDays"])).isoformat()
    for d in (ROOT / "site" / "d").glob("*"):
        if d.is_dir() and d.name < keep_from:
            actions.append(("expire", str(d.relative_to(ROOT))))
    for sub, days in (("dist/bundle", CFG["bundleKeepDays"]), ("dist/collection", CFG["collectionKeepDays"])):
        d0 = ROOT / sub
        if not d0.exists():
            continue
        cut = (today - timedelta(days=days)).isoformat()
        for d in d0.iterdir():
            if d.is_dir() and d.name < cut:
                actions.append(("expire", str(d.relative_to(ROOT))))
    return actions


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    actions = plan()
    never = tuple(ROOT / n for n in CFG["neverTouch"])
    for kind, rel in actions:
        p = ROOT / rel
        if any(p.is_relative_to(n) for n in never):
            print("SKIP (protected)", rel)
            continue
        print(f"{kind:>6}  {rel}")
    print(f"planned: {len(actions)}  mode: {'apply' if args.apply else 'dry-run'}")
    if not args.apply:
        return 0
    import shutil
    removed = 0
    for kind, rel in actions:
        p = ROOT / rel
        if any(p.is_relative_to(n) for n in never):
            continue
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
        removed += 1
    print(f"removed: {removed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
