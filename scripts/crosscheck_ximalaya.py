#!/usr/bin/env python3
"""COV-02 对拍：喜马拉雅直播节目单（ximalaya-radio）vs 官方源 cnr-cn 或站点现行时间轴（site），按「频道 × 日」比较同起点标题一致率。

目的：商业聚合源喜马拉雅接入后，用可信数据校验它的节目单——同一频道同一起点时刻，两源标题（loose 归一，口径同
scripts/crosscheck_kuke31.py）相同的比例。只比较两源都有数据的规范频道。

口径：
  * --against cnr-cn（默认）：data/raw/cnr-cn/<D>.json（中国广播网官方周表，scripts/exec_rules.py 产出）。
    2026-12-05 实测：喜马拉雅直播电台目录（511 台）不含央广各频率，与 cnr-cn 无重叠频道，对拍无样本（脚本如实报告）。
  * --against site：site/d/<D>/<channel_id>.json（站点现行合并时间轴，以 cnrtv-cn 为主源），按片段的 source 列区分主源。
  * 频道日：按档的起始日期（+08:00）分组；common = 两源起点（ISO 分钟）的交集；same = common 中 loose 标题相同的档数；
    agreement = same / |common|。对照档更细（cnrtv 15 分钟颗粒）而喜马拉雅约 14 档/日，common 只覆盖两源起点重合的档。
  * 占位标题（无节目 / 未知节目 / 全天播音结束 / 开始曲 / 结束曲 / 敬请期待）在喜马拉雅侧单独计数（placeholders）。
产物：data/crosscheck/ximalaya-vs-<against>-<D>.tsv（逐频道日，含不一致样例）+ 终端汇总。
用法：python scripts/crosscheck_ximalaya.py [--date YYYY-MM-DD] [--against cnr-cn|site]
退出码：0 完成；2 输入缺失。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
TZ = timezone(timedelta(hours=8))
COLUMNS = ("channel_id", "date", "against_source", "n_ximalaya", "n_against", "n_common", "n_same", "agreement", "placeholders_ximalaya", "sample_diff")
PLACEHOLDERS = {"无节目", "《无节目》", "未知节目", "全天播音结束", "开始曲", "结束曲", "敬请期待"}


def by_day(progs: list[dict]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = defaultdict(dict)
    for p in progs:
        out[p["s"][:10]][p["s"][11:16]] = p["title"]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="喜马拉雅 vs 官方源 / 站点时间轴 同起点标题一致率（按频道日）")
    ap.add_argument("--date", default=datetime.now(TZ).date().isoformat(), help="D（规则产物 / 站点分片的日期）")
    ap.add_argument("--against", default="cnr-cn", help="对照：data/raw/<feed>/<D>.json 的 feed_id，或 site（site/d/<D>/<id>.json）")
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass
    from crosscheck_kuke31 import titles_match  # noqa: PLC0415 — 复用同一套 loose 标题口径

    xm_path = ROOT / "data" / "raw" / "ximalaya-radio" / f"{args.date}.json"
    if not xm_path.exists():
        print(f"输入缺失：{xm_path}", file=sys.stderr)
        return 2
    xm = json.loads(xm_path.read_text(encoding="utf-8"))
    against: dict[str, tuple[str, dict]] = {}
    if args.against == "site":
        for cid in xm:
            frag = ROOT / "site" / "d" / args.date / f"{cid}.json"
            if frag.exists():
                doc = json.loads(frag.read_text(encoding="utf-8"))
                against[cid] = (doc.get("source", "site"), by_day(doc.get("programmes") or []))
    else:
        other = ROOT / "data" / "raw" / args.against / f"{args.date}.json"
        if not other.exists():
            print(f"输入缺失：{other}", file=sys.stderr)
            return 2
        against = {cid: (args.against, by_day(progs)) for cid, progs in json.loads(other.read_text(encoding="utf-8")).items()}
    common_channels = sorted(set(xm) & set(against))
    rows, tot_common, tot_same = [], 0, 0
    for cid in common_channels:
        source, ad = against[cid]
        xd = by_day(xm[cid])
        for day in sorted(set(xd) & set(ad)):
            common = sorted(set(xd[day]) & set(ad[day]))
            same = [t for t in common if titles_match(xd[day][t], ad[day][t])]
            diff = [f"{t} 喜马拉雅「{xd[day][t]}」/ 对照「{ad[day][t]}」" for t in common if t not in same][:3]
            placeholders = sum(1 for t in common if xd[day][t] in PLACEHOLDERS)
            rows.append((cid, day, source, len(xd[day]), len(ad[day]), len(common), len(same),
                         f"{len(same) / len(common):.3f}" if common else "-", placeholders, "；".join(diff)))
            tot_common += len(common)
            tot_same += len(same)
    out_dir = ROOT / "data" / "crosscheck"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"ximalaya-vs-{args.against}-{args.date}.tsv"
    out_path.write_text("\n".join("\t".join(map(str, r)) for r in [COLUMNS, *rows]) + "\n", encoding="utf-8")
    if not tot_common:
        print(f"对照 {args.against}：喜马拉雅 {len(xm)} 个有节目频道，重叠频道 {len(common_channels)} 个，同起点档 0 —— 无对拍样本"
              f"（{'喜马拉雅直播电台目录不含央广各频率' if args.against == 'cnr-cn' else '重叠频道无相同日期'}）-> {out_path.relative_to(ROOT).as_posix()}")
        return 0
    judged = [r for r in rows if r[5] > 0]
    agree_days = sum(1 for r in judged if r[6] / r[5] >= 0.8)
    by_src: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in judged:
        by_src[r[2]][0] += r[5]
        by_src[r[2]][1] += r[6]
    print(f"对照 {args.against}：喜马拉雅 {len(xm)} 个有节目频道，重叠频道 {len(common_channels)} 个，有共同起点的频道日 {len(judged)} · "
          f"同起点档 {tot_common}，标题一致 {tot_same}（{tot_same / tot_common:.1%}）· 一致率 ≥80% 的频道日 {agree_days}/{len(judged)}")
    print("  按对照主源：" + "；".join(f"{s} {v[1]}/{v[0]}（{v[1] / v[0]:.1%}）" for s, v in sorted(by_src.items(), key=lambda kv: -kv[1][0])))
    for r in sorted(rows, key=lambda r: -r[5])[:10]:
        print(f"  {r[0]:<14} {r[1]} {r[2]:<10} common={r[5]:<3} same={r[6]:<3} agreement={r[7]:<6} {r[9][:80]}")
    print(f"-> {out_path.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
