#!/usr/bin/env python3
"""G2-09 质量门（硬断言）+ OPS-04 体积守门。

对 site/（或 --site 指定目录）逐分片断言，任一失败即非零退出，供 CI / 调度当作闸门：
  A1 schema 字段合法（schema == cnepg/programmes/v1，id/date/timezone/source 齐全）
  A2 时间可解析且带 +08:00 偏移
  A3 programmes 按 s 单调递增，且无重叠（下一档 s >= 本档 e）
  A4 e > s，时长 > 0
  A5 title 非空字符串
  A6 有节目单的分片档数 > 0（不写空文件）
  A7 gzip 体积阈值（--max-gzip-bytes，默认 25 MiB，对应 Pages 单文件上限）
  A8 manifest.coverage.channelsWithProgrammes == index 去重频道数 == ch/ 文件数（C-03）
  A9 单文件 < 25 MiB；工作目录 < 500 MiB（--max-dir-mb）
报告仍打印指标（重叠/缺口/覆盖率），但**结论只看退出码**。
用法：python scripts/check_quality.py [--site site] [--strict-exit]   （默认就是硬断言；--report-only 只打印）
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIB = 1024 * 1024


def check_site(site: Path, max_gzip: int, max_dir_mb: int) -> tuple[list[str], dict]:
    fails: list[str] = []
    m = {"fragments": 0, "overlaps": 0, "gaps": 0, "short": 0, "coverage": 0.0, "programmes": 0}
    frags = sorted((site / "d").rglob("*.json")) if (site / "d").exists() else []
    ids_with_data = set()
    cover_sum = 0.0
    for p in frags:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            fails.append(f"A1 {p}: JSON 解析失败 {exc}")
            continue
        m["fragments"] += 1
        if d.get("schema") != "cnepg/programmes/v1" or not all(k in d for k in ("id", "date", "timezone", "source")):
            fails.append(f"A1 {p}: schema/字段不合法")
        ps = d.get("programmes")
        if not isinstance(ps, list) or not ps:
            fails.append(f"A6 {p}: 空节目单不应生成文件")
            continue
        ids_with_data.add(d["id"])
        m["programmes"] += len(ps)
        total = 0
        prev_e = None
        for i, prog in enumerate(ps):
            try:
                s = datetime.fromisoformat(prog["s"])
                e = datetime.fromisoformat(prog["e"])
            except Exception:
                fails.append(f"A2 {p}[{i}]: 时间不可解析")
                continue
            if not (prog["s"].endswith("+08:00") and prog["e"].endswith("+08:00")):
                fails.append(f"A2 {p}[{i}]: 时间缺少 +08:00 偏移")
            if e <= s:
                fails.append(f"A4 {p}[{i}]: e <= s")
            if not isinstance(prog.get("title"), str) or not prog["title"].strip():
                fails.append(f"A5 {p}[{i}]: title 为空")
            if prev_e is not None:
                if s < prev_e:
                    m["overlaps"] += 1
                    fails.append(f"A3 {p}[{i}]: 重叠/非单调（s={prog['s']} < prev e={prev_e.isoformat()}）")
                elif (s - prev_e).total_seconds() > 600:
                    m["gaps"] += 1
            prev_e = e
            total += (e - s).total_seconds()
        ratio = total / 86400
        cover_sum += ratio
        m["coverage"] += ratio
        if ratio < 0.5:
            m["short"] += 1
    if frags:
        m["coverage"] = round(m["coverage"] / len(frags), 4)
    # A7 gzip 体积（对最大分片做一次真实压缩估计）
    for p in frags:
        raw = p.read_bytes()
        gz_size = len(gzip.compress(raw, compresslevel=9, mtime=0))
        if gz_size > max_gzip:
            fails.append(f"A7 {p}: gzip {gz_size} B 超过 {max_gzip} B")
    # A8 三方一致
    man_p, idx_p = site / "manifest.json", site / "index.json"
    if man_p.exists() and idx_p.exists():
        man = json.loads(man_p.read_text(encoding="utf-8"))
        idx = json.loads(idx_p.read_text(encoding="utf-8"))
        idx_ids = {c["id"] for c in idx.get("channels", [])}
        ch_files = len(list((site / "ch").glob("*.json"))) if (site / "ch").exists() else 0
        a = man.get("coverage", {}).get("channelsWithProgrammes")
        if a != len(idx_ids) or len(idx_ids) != ch_files or (frags and ch_files != len(ids_with_data)):
            fails.append(f"A8 manifest={a} index={len(idx_ids)} ch={ch_files} d-ids={len(ids_with_data)} 不一致")
    # A9 单文件 / 目录体积
    total_bytes = 0
    for p in site.rglob("*"):
        if p.is_file():
            sz = p.stat().st_size
            total_bytes += sz
            if sz > 25 * MIB:
                fails.append(f"A9 {p}: 单文件 {sz / MIB:.1f} MiB > 25 MiB")
    if total_bytes > max_dir_mb * MIB:
        fails.append(f"A9 {site}: 目录 {total_bytes / MIB:.0f} MiB > {max_dir_mb} MiB")
    m["siteMiB"] = round(total_bytes / MIB, 2)
    return fails, m


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default=str(ROOT / "site"))
    ap.add_argument("--max-gzip-bytes", type=int, default=25 * MIB)
    ap.add_argument("--max-dir-mb", type=int, default=500)
    ap.add_argument("--report-only", action="store_true")
    args = ap.parse_args()
    fails, m = check_site(Path(args.site), args.max_gzip_bytes, args.max_dir_mb)
    print(json.dumps({"site": args.site, **m, "failures": len(fails)}, ensure_ascii=False))
    for f in fails[:40]:
        print("  FAIL", f)
    if fails and not args.report_only:
        print(f"质量门未通过：{len(fails)} 项断言失败")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
