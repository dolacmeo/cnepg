#!/usr/bin/env python3
"""COV-04 对拍：kuke31（社区 XMLTV）vs 电视猫（tvmao-zh），按「频道 × 日」比较同起点标题一致率。

目的：决定 kuke31 能否作为电视猫单源频道的补位来源。规则 rules/rules/kuke31-xmltv.yaml 的 merge.crosscheck 规定
「一致率 ≥ min_agreement（默认 0.8）的频道日才允许补位」，本脚本产出该判定的依据表。

口径：
  * 输入：kuke31 取 data/raw/kuke31-xmltv/<D>.json（scripts/exec_rules.py --feed kuke31-xmltv）；
    电视猫取 data/raw/tvmao-zh/<D>.json（规则路径）或 tmp/tvmao-tv.json（adapter 路径），谁有就用谁。
  * 只比较两源都有数据的规范频道；对每个频道日，取两源起点（ISO 分钟）的交集 common；
    same = common 中归一化标题相同的档数；agreement = same / |common|。
  * 归一化（loose）：去空白与标点、去括号/方括号内容（语言标签 [粵]、集数 (46)）、去「第N集 / #N」、去块名前缀
    （「真情剧场:」）、去「精编版 / 精华版 / 卫视版 / 转播」；归一后相等或一方包含另一方（≥2 字）记 same。
    strict 只去空白与标点后精确比较，供参考。栏目槽位名（「剧场」「微纪录片」）与具体标题不一致，不算 same。
  * common < --min-common（默认 5）的频道日记 insufficient（样本不足，不允许补位）；agreement ≥ 阈值记 pass，否则 fail。
  * 占位标题（开始 / 节目结束 / 精彩呈现 / 节目表 等）在 kuke31 侧单独计数，不计入 same。
产物：data/crosscheck/kuke31-vs-tvmao-<D>.tsv（逐频道日）+ 终端汇总表。
用法：python scripts/crosscheck_kuke31.py [--date YYYY-MM-DD] [--threshold 0.8] [--min-common 5] [--kuke PATH] [--tvmao PATH]
退出码：0 完成（无论结果）；2 输入缺失。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TZ = timezone(timedelta(hours=8))
COLUMNS = ("channel_id", "date", "n_kuke31", "n_tvmao", "n_common", "n_same_loose", "n_same_strict", "agreement_loose",
           "agreement_strict", "fillers_kuke31", "verdict")
FILLERS = {"开始", "節目結束", "节目结束", "精彩呈现", "精彩節目", "精彩节目", "节目表", "節目表", "敬请期待", "敬請期待"}


def loose(title: str) -> str:
    """同一节目的不同写法归一：去括号内容（语言标签、集数）、去「第N集 / #N」、去块名前缀（「真情剧场:」）、
    去「精编版 / 精华版 / 卫视版」类后缀、去空白与标点、小写。栏目槽位名（剧场 / 微纪录片）不归并，仍算不一致。"""
    t = str(title or "")
    t = re.sub(r"[（(\[【][^）)\]】]*[）)\]】]", "", t)       # 括号内容：语言标签、集数、备注
    t = re.sub(r"第\s*[0-9零一二三四五六七八九十百千两]+\s*[集期部季]", "", t)
    t = re.sub(r"#\s*\d+", "", t)
    t = re.sub(r"^[^:：]{1,8}[:：]", "", t)                       # 块名前缀（≤8 字 + 冒号）
    t = re.sub(r"(精编版|精华版|卫视版|精编|精华|转播)", "", t)
    t = re.sub(r"[\s·•\-—_()（）\[\]【】:，,。.、/\\+＋|｜!！?？\"'“”‘’]", "", t)
    return t.lower()


def titles_match(a: str, b: str) -> bool:
    """loose 口径：归一后相等，或一方包含另一方（≥2 字，如「北京天气预报」⊃「天气预报」）。"""
    x, y = loose(a), loose(b)
    if not x or not y:
        return x == y
    return x == y or (min(len(x), len(y)) >= 2 and (x in y or y in x))


def strict(title: str) -> str:
    return re.sub(r"[\s·•\-—_()（）\[\]【】:，,。.、/\\+＋|｜]", "", str(title or "")).lower()


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="kuke31 vs 电视猫 同起点标题一致率（按频道日）")
    ap.add_argument("--date", default=datetime.now(TZ).date().isoformat(), help="D（kuke31 规则产物与报告名的日期）")
    ap.add_argument("--threshold", type=float, default=0.8)
    ap.add_argument("--min-common", type=int, default=5)
    ap.add_argument("--kuke", default=None, help="kuke31 数据文件（默认 data/raw/kuke31-xmltv/<D>.json）")
    ap.add_argument("--tvmao", default=None, help="电视猫数据文件（默认 data/raw/tvmao-zh/<D>.json，其次 tmp/tvmao-tv.json）")
    ap.add_argument("--out", default=str(ROOT / "data" / "crosscheck"))
    ap.add_argument("--examples", type=int, default=0, help="打印多少条不一致样本（kuke31 标题 | 电视猫 标题），便于判断失败原因")
    args = ap.parse_args(argv)
    kuke_path = Path(args.kuke) if args.kuke else ROOT / "data" / "raw" / "kuke31-xmltv" / f"{args.date}.json"
    tv_paths = [Path(args.tvmao)] if args.tvmao else [ROOT / "data" / "raw" / "tvmao-zh" / f"{args.date}.json", ROOT / "tmp" / "tvmao-tv.json"]
    tv_path = next((p for p in tv_paths if p.exists()), None)
    if not kuke_path.exists():
        print(f"缺 kuke31 产物：{kuke_path}（先跑 python scripts/exec_rules.py --feed kuke31-xmltv）", file=sys.stderr)
        return 2
    if tv_path is None:
        print("缺电视猫数据：data/raw/tvmao-zh/<D>.json 或 tmp/tvmao-tv.json 均不存在", file=sys.stderr)
        return 2
    kuke, tvmao = load_json(kuke_path), load_json(tv_path)
    rows, fillers_all, examples = [], 0, []
    for cid in sorted(set(kuke) & set(tvmao)):
        k_days, t_days = defaultdict(dict), defaultdict(dict)
        for p in kuke[cid]:
            k_days[p["s"][:10]][p["s"][:16]] = p["title"]
        for p in tvmao[cid]:
            t_days[p["s"][:10]][p["s"][:16]] = p["title"]
        for day in sorted(set(k_days) & set(t_days)):
            common = sorted(set(k_days[day]) & set(t_days[day]))
            same_loose = sum(1 for s in common if titles_match(k_days[day][s], t_days[day][s]))
            same_strict = sum(1 for s in common if strict(k_days[day][s]) == strict(t_days[day][s]))
            fillers = sum(1 for t in k_days[day].values() if str(t).strip() in FILLERS)
            fillers_all += fillers
            if len(common) < args.min_common:
                verdict = "insufficient"
            elif same_loose / len(common) >= args.threshold:
                verdict = "pass"
            else:
                verdict = "fail"
            if verdict == "fail" or (verdict == "pass" and same_loose < len(common)):
                for s in common:
                    if not titles_match(k_days[day][s], t_days[day][s]):
                        examples.append((verdict, cid, day, s[11:], k_days[day][s], t_days[day][s]))
            rows.append({"channel_id": cid, "date": day, "n_kuke31": len(k_days[day]), "n_tvmao": len(t_days[day]),
                         "n_common": len(common), "n_same_loose": same_loose, "n_same_strict": same_strict,
                         "agreement_loose": round(same_loose / len(common), 4) if common else 0.0,
                         "agreement_strict": round(same_strict / len(common), 4) if common else 0.0,
                         "fillers_kuke31": fillers, "verdict": verdict})
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"kuke31-vs-tvmao-{args.date}.tsv"
    lines = ["\t".join(COLUMNS)]
    lines += ["\t".join(str(r[c]) for c in COLUMNS) for r in rows]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # 汇总
    by_verdict = defaultdict(int)
    for r in rows:
        by_verdict[r["verdict"]] += 1
    chans = defaultdict(set)
    for r in rows:
        chans[r["verdict"]].add(r["channel_id"])
    tot_common = sum(r["n_common"] for r in rows)
    tot_same = sum(r["n_same_loose"] for r in rows)
    tot_same_strict = sum(r["n_same_strict"] for r in rows)
    print(f"kuke31={kuke_path.relative_to(ROOT).as_posix() if kuke_path.is_relative_to(ROOT) else kuke_path} "
          f"tvmao={tv_path.relative_to(ROOT).as_posix() if tv_path.is_relative_to(ROOT) else tv_path}")
    print(f"两源都有的规范频道 {len(set(kuke) & set(tvmao))}；可比频道日 {len(rows)}；同起点档 {tot_common}，"
          f"标题一致 loose {tot_same}（{tot_same / max(tot_common, 1):.1%}）strict {tot_same_strict}（{tot_same_strict / max(tot_common, 1):.1%}）；"
          f"kuke31 占位标题 {fillers_all}")
    print(f"{'verdict':<12}{'频道日':>8}{'频道':>6}")
    for v in ("pass", "fail", "insufficient"):
        print(f"{v:<12}{by_verdict[v]:>8}{len(chans[v]):>6}")
    both = chans["pass"] & chans["fail"]
    print(f"既有 pass 又有 fail 的频道（按日判定，只补 pass 日）：{len(both)}")
    print(f"明细 -> {out_path.relative_to(ROOT).as_posix()}")
    if args.examples:
        print("--- 不一致样本（verdict | 频道 | 日期 | 起点 | kuke31 | 电视猫）")
        for ex in examples[:args.examples]:
            print("  " + " | ".join(ex))
    # 一致率分布：fail 是「整体错位」还是「部分标题写法不同」
    buckets = defaultdict(int)
    for r in rows:
        if r["verdict"] == "fail":
            buckets["0" if r["agreement_loose"] == 0 else "<0.3" if r["agreement_loose"] < 0.3 else "<0.6" if r["agreement_loose"] < 0.6 else "<0.8"] += 1
    print("fail 的一致率分布：" + "，".join(f"{k}: {buckets[k]}" for k in ("0", "<0.3", "<0.6", "<0.8")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
