#!/usr/bin/env python3
"""生成 rules/upstream-kuke31-xmltv-channels.tsv：kuke31 XMLTV 的 <channel id>（数字串）→ cnrtinfos channel_id。

匹配口径：上游 <display-name>（简体，如 CCTV1 / 湖南卫视 / RTHK31）与锚点 dist/cnrtinfos.json 的 name + aliases 做归一比对
（繁→简、去「频道/电视台/卫视」、去空白与标点、小写）；精确相同记 name-exact，互为包含记 name-contain（需人工复核），
无别名可匹配的记 manual。同名电视/广播取电视；旧品牌重复行（CCTVNews/CGTN、CHC 旧名）按 CURATION 处理。
TSV 顺序即证据优先级：同一 channel_id 多行时规则 first_wins 取首行。

上游来源：优先用执行器缓存 tmp/exec-cache/kuke31-xmltv/*.body（scripts/exec_rules.py --feed kuke31-xmltv 落的），
没有则联网取 https://raw.githubusercontent.com/kuke31/xmlgz/main/all.xml.gz（限流 300ms、带 UA）。
用法：python scripts/gen_kuke31_map.py [--check]  （--check 只打印统计，不写文件）
"""
from __future__ import annotations

import gzip
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from collector import anchor as ANCHOR  # noqa: E402  锚点取用：本地优先，缺失时按 CNRTINFOS_REF 从 CDN 回落
from collector.paths import from_env as anchor_paths, resolve_rules_root  # noqa: E402  规则根目录（CNEPG_RULES_DIR，默认 <仓库根>/rules/）
OUT = resolve_rules_root(ROOT) / "upstream-kuke31-xmltv-channels.tsv"
CACHE = ROOT / "tmp" / "exec-cache" / "kuke31-xmltv"
URL = "https://raw.githubusercontent.com/kuke31/xmlgz/main/all.xml.gz"
_ANCHOR = anchor_paths()          # 本地锚点优先；缺失时回落到 CDN（见 collector/anchor.py）
CHANNELS = _ANCHOR.registry       # 本地名录路径；实际读取走 ANCHOR.load_registry（可回落）
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36 cnepg-gen-kuke31-map/0.1"

# 人工裁决：uid → 处理方式
MANUAL = {  # display-name 在锚点无别名可自动匹配，人工指定
    6: "cctv5plus.cn", 29: "cgtnspanish.cn", 30: "cgtnarabic.cn",
    470: "rthk31.cn", 471: "rthk32.cn", 472: "rthk33.cn", 473: "rthk34.cn", 474: "rthk35.cn",
    495: "tvbnews.cn", 497: "ftv.cn",
}
DROP = {  # 不是同一频道 / 旧品牌重复 / 无意义
    23: "CCTVNews=CGTN 旧品牌，与 25 重复",
    120: "大湾区卫视（海外版）≠ 广东大湾区卫视",
    241: "福建综合 ≠ 福建新闻综合广播（广播）",
    325: "藏语卫视 ≠ 藏语广播（广播）",
    418: "超级电视剧 ≠ CCTV-8",
    439: "4K电视剧 ≠ CCTV-8",
    447: "华数古装剧场 ≠ 古装剧场",
    508: "黄金翡翠台 ≠ 翡翠台",
    9999: "noepg 占位",
}
FIRST = {395, 450}   # 与 CHC 旧名行重复：规范名所在行排前（first_wins）

T2S = {"電": "电", "視": "视", "臺": "台", "灣": "湾", "聞": "闻", "資": "资", "訊": "讯", "體": "体", "華": "华", "語": "语",
       "綜": "综", "藝": "艺", "財": "财", "無": "无", "門": "门", "鳳": "凤", "衛": "卫", "廣": "广", "聲": "声",
       "經": "经", "採": "采", "國": "国", "際": "际", "粵": "粤", "東": "东", "級": "级", "頻": "频", "節": "节",
       "劇": "剧", "說": "说", "讀": "读", "來": "来", "時": "时", "間": "间", "關": "关", "係": "系", "網": "网", "絡": "络",
       "麗": "丽", "園": "园", "點": "点", "線": "线", "環": "环", "業": "业", "動": "动", "畫": "画", "亞": "亚",
       "馬": "马", "紀": "纪", "實": "实", "錄": "录", "眾": "众", "聯": "联", "報": "报", "導": "导", "購": "购",
       "兒": "儿", "樂": "乐", "遊": "游", "縣": "县", "議": "议", "員": "员"}


def t2s(s: str) -> str:
    return "".join(T2S.get(ch, ch) for ch in s or "")


def norm(s: str) -> str:
    s = t2s(s).lower()
    s = re.sub(r"频道|电视台|广播电视台|卫视", "", s)
    return re.sub(r"[\s·•\-—_()（）\[\]【】:,，。.、/\\+＋]", "", s)


def load_upstream() -> bytes:
    bodies = sorted(CACHE.glob("*.body"), key=lambda p: p.stat().st_mtime, reverse=True) if CACHE.exists() else []
    if bodies:
        return bodies[0].read_bytes()
    time.sleep(0.3)
    req = urllib.request.Request(URL, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=180) as resp:
        raw = resp.read()
    return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw


def main(argv: list[str] | None = None) -> int:
    check = "--check" in (argv or sys.argv[1:])
    root = ET.fromstring(load_upstream())
    progs: dict[str, int] = {}
    for p in root.findall("programme"):
        progs[p.get("channel", "")] = progs.get(p.get("channel", ""), 0) + 1
    big = ANCHOR.load_registry(_ANCHOR)
    by_id = {c["id"]: c for c in big["channels"]}
    index: dict[str, list[dict]] = {}
    for c in big["channels"]:
        for n in [c["name"], *(c.get("aliases") or [])]:
            if n:
                index.setdefault(norm(str(n)), []).append(c)
    rows, used, dropped = [], {}, []
    for ch in root.findall("channel"):
        uid_s = ch.get("id", "")
        uid = int(uid_s) if uid_s.isdigit() else None
        names = [re.sub(r"@\w+$", "", (d.text or "").strip()) for d in ch.findall("display-name")]
        if uid in DROP:
            dropped.append((uid, names[0] if names else "", DROP[uid]))
            continue
        if not names:
            continue
        name = names[0]
        if uid in MANUAL:
            chan, kind = by_id[MANUAL[uid]], "manual"
        else:
            needle = norm(name)
            cands = [c for c in index.get(needle, []) if c.get("mediaType") == "tv"] or index.get(needle, [])
            kind = "name-exact"
            if not cands and len(needle) >= 3:
                for key, cs in index.items():
                    if min(len(needle), len(key)) >= 3 and (needle in key or key in needle):
                        cands += [c for c in cs if c.get("mediaType") == "tv"]
                kind = "name-contain"
            if not cands:
                continue
            chan = cands[0]
        if chan["id"] in used and uid not in FIRST:
            continue
        used.setdefault(chan["id"], uid)
        rows.append((uid, chan, kind, name))
    rows.sort(key=lambda r: (0 if r[0] in FIRST else 1, r[0]))
    mapped = {str(r[0]) for r in rows}
    unmapped = []
    for ch in root.findall("channel"):
        uid_s = ch.get("id", "")
        uid = int(uid_s) if uid_s.isdigit() else None
        if uid_s in mapped or uid in DROP:
            continue
        names = [re.sub(r"@\w+$", "", (d.text or "").strip()) for d in ch.findall("display-name")]
        if names and names[0]:
            unmapped.append(names[0])
    lines = ["# cnepg 上游频道映射：kuke31-xmltv（社区 XMLTV kuke31/xmlgz all.xml.gz 的 <channel id>，数字串）。",
             "# 由 scripts/gen_kuke31_map.py 生成（勿手改；裁决表在该脚本 MANUAL / DROP / FIRST）。规则见 rules/rules/kuke31-xmltv.yaml。",
             "# name 为锚点频道名（港澳台为繁体），name_hans 为简体；local_id 为 cnrtinfos channel_id。evidence：name-exact / name-contain / manual。",
             "# 同一规范频道多行时规则 first_wins 取首行。本源许可未声明：只进收集面、只做补位，且仅限对拍一致率 ≥80% 的频道日（规则 merge.crosscheck）。",
             "# 未映射（上游有但锚点无对应规范频道，不造映射）：" + ("、".join(sorted(set(unmapped))) or "无"),
             "# 已剔除的误匹配：" + ("；".join(f"{name}（{reason}）" for _, name, reason in dropped) or "无"),
             "# feed_id\tupstream_id\tname\tname_hans\tlocal_number\tlocal_id\tlocal_name\tmedia_type\tevidence\tnote"]
    for uid, chan, kind, name in rows:
        note = f"自动匹配（display-name「{name}」繁→简归一后比对锚点 name/aliases）；上游档数={progs.get(str(uid), 0)}；省={(chan.get('region') or {}).get('province')}"
        if uid in FIRST:
            note += "；与 CHC 旧名行重复，本行（规范名）优先"
        if uid in MANUAL:
            note += "；人工指定"
        lines.append("\t".join(["kuke31-xmltv", str(uid), chan["name"], t2s(chan["name"]), chan.get("number") or "",
                                 chan["id"], chan["name"], chan.get("mediaType") or "", kind, note]))
    text = "\n".join(lines) + "\n"
    if not check:
        OUT.write_text(text, encoding="utf-8")
    print(f"upstream channels={len(root.findall('channel'))} mapped rows={len(rows)} channels={len(used)} "
          f"dropped={len(dropped)} -> {OUT.relative_to(ROOT).as_posix() if not check else '(--check, not written)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
