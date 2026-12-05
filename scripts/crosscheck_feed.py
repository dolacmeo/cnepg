#!/usr/bin/env python3
"""COV-05 对拍：官方源（data/raw/<feed>/<D>.json）vs 电视猫（tvmao），按「频道 × 日」比较同起点标题一致率。

与 scripts/crosscheck_kuke31.py 同一口径（loose / strict 归一化直接复用其 titles_match / strict），但源与基线都可指定：
  * 官方源每档都有开始时间；对每个两源都有数据的频道日，取两源起点（ISO 分钟）的交集 common，
    same = common 中标题一致的档数；agreement = same / |common|；coverage = |common| / 官方源档数（电视猫在同样的起点也有档）。
  * 官方源的大块（如「传奇剧场:…(16-22)」03:25→12:15）与电视猫的逐集条目起点不同，不会进 common，因此 agreement 只衡量同起点标题是否一致，
    coverage 衡量两源起点重合度；两者都写进报告，避免把「起点不同」误判为「标题不一致」。
  * verdict：common < --min-common 记 insufficient；agreement >= --threshold 记 pass，否则 fail。
产物：data/crosscheck/<feed>-vs-<baseline>-<D>.tsv（逐频道日）+ 终端汇总（含逐频道汇总）。
用法：python scripts/crosscheck_feed.py --feed gdtv-cn [--date YYYY-MM-DD] [--baseline tvmao-zh] [--threshold 0.8] [--min-common 3]
退出码：0 完成（无论结果）；2 输入缺失。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from crosscheck_kuke31 import FILLERS, strict, titles_match  # noqa: E402

TZ_OFFSET = "+08:00"
COLUMNS = ("channel_id", "date", "n_feed", "n_baseline", "n_common", "n_same_loose", "n_same_strict", "agreement_loose",
           "agreement_strict", "coverage", "fillers_baseline", "verdict")


def today_iso() -> str:
    from datetime import timezone, timedelta
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def load_baseline(name: str, date: str, override: str | None) -> tuple[Path, dict] | None:
    candidates = [Path(override)] if override else [ROOT / "data" / "raw" / name / f"{date}.json", ROOT / "tmp" / "tvmao-tv.json"]
    for p in candidates:
        if p.exists():
            return p, json.loads(p.read_text(encoding="utf-8"))
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="官方源 vs 基线源 同起点标题一致率（按频道日）")
    ap.add_argument("--feed", required=True, help="官方源 feed_id（data/raw/<feed>/<D>.json）")
    ap.add_argument("--date", default=today_iso(), help="D（YYYY-MM-DD）")
    ap.add_argument("--baseline", default="tvmao-zh", help="基线源 feed_id（默认电视猫；data/raw 缺失时用 tmp/tvmao-tv.json）")
    ap.add_argument("--baseline-file", default=None, help="直接指定基线数据文件")
    ap.add_argument("--threshold", type=float, default=0.8)
    ap.add_argument("--min-common", type=int, default=3)
    ap.add_argument("--out", default=str(ROOT / "data" / "crosscheck"))
    ap.add_argument("--examples", type=int, default=0, help="打印多少条不一致样本")
    args = ap.parse_args(argv)
    feed_path = ROOT / "data" / "raw" / args.feed / f"{args.date}.json"
    base = load_baseline(args.baseline, args.date, args.baseline_file)
    if not feed_path.exists():
        print(f"缺官方源产物：{feed_path}（先跑 python scripts/exec_rules.py --feed {args.feed}）", file=sys.stderr)
        return 2
    if base is None:
        print(f"缺基线数据：data/raw/{args.baseline}/{args.date}.json 与 tmp/tvmao-tv.json 均不存在", file=sys.stderr)
        return 2
    base_path, base_data = base
    feed = json.loads(feed_path.read_text(encoding="utf-8"))
    rows, examples = [], []
    for cid in sorted(set(feed) & set(base_data)):
        f_days, b_days = defaultdict(dict), defaultdict(dict)
        for p in feed[cid]:
            f_days[p["s"][:10]][p["s"][:16]] = p["title"]
        for p in base_data[cid]:
            b_days[p["s"][:10]][p["s"][:16]] = p["title"]
        for day in sorted(set(f_days) & set(b_days)):
            common = sorted(set(f_days[day]) & set(b_days[day]))
            same = sum(1 for s in common if titles_match(f_days[day][s], b_days[day][s]))
            same_strict = sum(1 for s in common if strict(f_days[day][s]) == strict(b_days[day][s]))
            fillers = sum(1 for t in b_days[day].values() if str(t).strip() in FILLERS)
            verdict = "insufficient" if len(common) < args.min_common else ("pass" if same / len(common) >= args.threshold else "fail")
            if same < len(common):
                examples += [(verdict, cid, day, s[11:], f_days[day][s], b_days[day][s]) for s in common if not titles_match(f_days[day][s], b_days[day][s])]
            rows.append({"channel_id": cid, "date": day, "n_feed": len(f_days[day]), "n_baseline": len(b_days[day]), "n_common": len(common),
                         "n_same_loose": same, "n_same_strict": same_strict,
                         "agreement_loose": round(same / len(common), 4) if common else 0.0,
                         "agreement_strict": round(same_strict / len(common), 4) if common else 0.0,
                         "coverage": round(len(common) / len(f_days[day]), 4) if f_days[day] else 0.0,
                         "fillers_baseline": fillers, "verdict": verdict})
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{args.feed}-vs-{args.baseline}-{args.date}.tsv"
    lines = ["\t".join(COLUMNS)] + ["\t".join(str(r[c]) for c in COLUMNS) for r in rows]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # 汇总
    tot_common = sum(r["n_common"] for r in rows)
    tot_same = sum(r["n_same_loose"] for r in rows)
    tot_same_strict = sum(r["n_same_strict"] for r in rows)
    tot_feed = sum(r["n_feed"] for r in rows)
    by_verdict, chans = defaultdict(int), defaultdict(set)
    for r in rows:
        by_verdict[r["verdict"]] += 1
        chans[r["verdict"]].add(r["channel_id"])
    only_feed = sorted(set(feed) - set(base_data))
    print(f"feed={feed_path.relative_to(ROOT).as_posix()} baseline={base_path.relative_to(ROOT).as_posix() if base_path.is_relative_to(ROOT) else base_path}")
    print(f"官方源频道 {len(feed)}，基线也有数据的 {len(set(feed) & set(base_data))}（仅官方源有：{len(only_feed)}）；可比频道日 {len(rows)}")
    print(f"同起点档 {tot_common}，标题一致 loose {tot_same}（{tot_same / max(tot_common, 1):.1%}）strict {tot_same_strict}（{tot_same_strict / max(tot_common, 1):.1%}）；"
          f"起点重合 coverage {tot_common / max(tot_feed, 1):.1%}（官方源 {tot_feed} 档中 {tot_common} 档电视猫同起点也有档）")
    for v in ("pass", "fail", "insufficient"):
        print(f"  {v:<12}频道日 {by_verdict[v]:>4} · 频道 {len(chans[v]):>3}")
    per_chan = defaultdict(lambda: [0, 0, 0])
    for r in rows:
        per_chan[r["channel_id"]][0] += r["n_common"]
        per_chan[r["channel_id"]][1] += r["n_same_loose"]
        per_chan[r["channel_id"]][2] += r["n_feed"]
    print("逐频道（同起点 / 一致 / 官方源档数）：")
    for cid in sorted(per_chan):
        c, s, n = per_chan[cid]
        print(f"  {cid:<40} {c:>4} / {s:>4} ({s / c:.0%}) / {n:>4}" if c else f"  {cid:<40} {c:>4} / {s:>4} (  -) / {n:>4}   两源无同起点")
    print(f"明细 -> {out_path.relative_to(ROOT).as_posix()}")
    for ex in examples[:args.examples]:
        print("  " + " | ".join(ex))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
