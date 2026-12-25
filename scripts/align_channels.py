#!/usr/bin/env python3
"""把 cnrtv 的台对齐到 cnrtinfos 的频道 ID（cnrtinfos 为规范）。

输出 rules/cnrtv-channel-map.tsv，证据等级：
  exact    规范化后与原频道名完全相同
  alias    命中别名
  synonym  同义归一后相同（新闻综合≈综合、蒙古语≈蒙语…）
  review   仅地名+部分类别相符：新候选不写 channel_id，留待人工确认；沿用既有映射的行保留 id
  excluded 规范（cnrtinfos 名录）里没有这条频道

匹配约束：语言必须相容（未标语言的台默认汉语，不与少数民族语言频道互配）；同分时优先沿用
既有表里的映射，锚点扩表后不会因候选顺序变化而整片漂移。MANUAL 指向的频道若已不在锚点里会告警。
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGES = ROOT / "tmp" / "cnrtv-media-all.json"

sys.path.insert(0, str(ROOT))
from collector import anchor as ANCHOR  # noqa: E402  锚点取用：本地优先，缺失时按 CNRTINFOS_REF 从 CDN 回落
from collector.paths import from_env as anchor_paths, resolve_rules_root  # noqa: E402  规则根目录（CNEPG_RULES_DIR，默认 <仓库根>/rules/）
OUT = resolve_rules_root(ROOT) / "cnrtv-channel-map.tsv"

SYNONYM = [
    ("新闻综合", "综合"), ("蒙古语", "蒙语"), ("维吾尔语", "维语"),
    ("哈萨克语", "哈语"), ("柯尔克孜语", "柯语"), ("康巴藏语", "康巴"), ("藏语", "藏"),
    ("汉语", "汉"), ("普通话", "汉"), ("经济生活", "经济"), ("交通文艺", "交通"),
    ("交通音乐", "交通"), ("旅游音乐", "旅游"), ("都市生活", "都市"),
]
LANG = {"蒙语", "维语", "哈语", "柯语", "藏", "康巴", "汉", "朝鲜语", "壮语"}
# 人工确认映射：同省 + 同语言 + 同类别，仅叫法不同（证据档 manual）
MANUAL = {
    "江苏交通广播": "jsjtgbw.cn",
    "西藏汉语综合广播": "xzhygb.cn",
    "上海戏曲广播": "shxjqygbpd.cn",
    "上海经典广播": "shjdjqgbpd.cn",
    "浙江音乐调频动听968": "zjyytp.cn",
    "河北农民广播": "hbsngbpd.cn",
    "河南戏曲网络广播": "hnxqgbpd.cn",
    "新疆维语文艺广播": "xjwweyjtwygb.cn",
    # 香港：cnrtv 用「香港电台N台」全称，规范里是「N台」
    "香港电台第一台": "rthkradio1.cn",
    "香港电台第二台": "rthkradio2.cn",
    "香港电台第三台": "rthkradio3.cn",
    "香港电台第四台": "rthkradio4.cn",
    "香港电台第五台戏曲台": "rthkradio5.cn",
    "香港商业一台雷霆881": "crhk881.cn",
    "香港商业二台叱咤903": "crhk903.cn",
    "香港商业电台豁达864": "crhkam864.cn",
    # 新疆：三种语言台在 cnrtv 少「综合」二字
    "乌鲁木齐维语综合广播": "wlmqwweygb.cn",   # 规范名「乌鲁木齐维吾尔语广播」，cnrtv 多「综合」
    "新疆蒙语广播": "xjmyzhgb.cn",
    "新疆哈萨克语广播": "xjhyzhgb-650000.cn",
    "新疆柯语广播": "xjkyzhgb.cn",
}

CATS = ["新闻", "综合", "经济", "交通", "音乐", "文艺", "故事", "旅游", "都市", "生活",
        "少儿", "农村", "乡村", "戏曲", "体育", "老年", "女性", "民族", "民生", "资讯",
        "财经", "健康", "教育", "文体", "评书", "曲艺", "经典", "流行", "绿色", "汽车", "购物"]


def canon(name):
    name = re.sub(r"^(cnr|cri|CNR|CRI)", "", name or "")
    name = re.sub(r"[台]$", "", name)
    s = re.sub(r"节目时间表|节目单|时间表|节目表", "", name or "")
    s = re.sub(r"[\s·・\-—_()（）\[\]【】,，.。]", "", s)
    s = s.replace("广播电台", "").replace("广播电视台", "").replace("广播", "").replace("电台", "")
    s = s.replace("频率", "").replace("之声", "").replace("频道", "")
    for a, b in SYNONYM:
        s = s.replace(a, b)
    langs = {l for l in LANG if l in s}
    for l in sorted(langs, key=len, reverse=True):
        s = s.replace(l, "")
    cats = {c for c in CATS if c in s}
    for c in sorted(cats, key=len, reverse=True):
        s = s.replace(c, "")
    return s.lower(), langs, cats


def langs_ok(st_langs, cand_langs):
    """语言相容：未标语言的台默认汉语，不与少数民族语言频道互配；标了语言的台只认同语言。"""
    if not st_langs:
        return not cand_langs or cand_langs <= {"汉"}
    if not cand_langs:
        return st_langs <= {"汉"}
    return st_langs == cand_langs


def load_prev(path):
    """既有对齐表里已确认的 eid → channel_id（沿用旧映射，避免锚点扩表后无谓漂移）。"""
    prev = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines()[1:]:
            cells = line.split("\t")
            if len(cells) >= 4 and cells[3]:
                prev[cells[0]] = cells[3]
    return prev


def index_of(channels):
    """锚点广播频道 → 候选索引（每个 name / alias 一条，记录语言与类别归一结果）。"""
    idx = []
    for c in channels:
        for raw in [c["name"], *(c.get("aliases") or [])]:
            place, langs, cats = canon(raw)
            idx.append({"id": c["id"], "name": c["name"], "raw": raw,
                        "is_alias": raw != c["name"],
                        "place": place, "langs": langs, "cats": cats})
    return idx


def best_candidate(st_name, idx, prev_id=None):
    """台名 → (score, 是否沿用既有映射, evidence, 候选)；多候选同分时优先沿用 prev_id。"""
    place, langs, cats = canon(st_name)
    best = None
    for cand in idx:
        if cand["place"] != place:
            continue
        if not langs_ok(langs, cand["langs"]):
            continue
        if cand["cats"] == cats:
            if cand["raw"] == st_name:
                score = 4
                ev = "alias" if cand["is_alias"] else "exact"
            else:
                score, ev = 3, "synonym"
        elif cand["cats"] & cats and (cand["cats"] <= cats or cats <= cand["cats"]):
            score, ev = 2, "synonym"
        elif (cats == {"综合"} and cand["cats"] == {"新闻"}) or (
                cats == {"新闻"} and cand["cats"] == {"综合"}):
            # 旗舰台互换叫法：综合 ≈ 新闻（仅限两个集合恰好是这两者）
            score, ev = 2, "synonym"
        elif cand["cats"] & cats:
            score, ev = 1, "review"
        else:
            continue
        # 锚点扩表后同日多候选：同分时优先沿用既有映射，避免无谓漂移
        rank = (score, 1 if cand["id"] == prev_id else 0)
        if best is None or rank > (best[0], best[1]):
            best = (score, rank[1], ev, cand)
    return best


def main():
    pages = json.loads(PAGES.read_text(encoding="utf-8"))
    stations = {}
    for m, v in pages.items():
        for eid, name in v["stations"].items():
            stations.setdefault(eid, {
                "eid": eid,
                "name": name.replace("节目时间表", "").strip(),
                "broadcaster": v["title"].replace("2026年广播节目时间表", "").strip(),
            })
    # 地区页额外枚举到的台（媒体页没收录）
    extra_path = ROOT / "tmp" / "cnrtv-extra-stations.json"
    if extra_path.exists():
        for eid, name in json.loads(extra_path.read_text(encoding="utf-8")).items():
            stations.setdefault(eid, {"eid": eid, "name": name, "broadcaster": "地区页补充"})
    big = ANCHOR.load_registry(anchor_paths())   # 本地锚点优先；缺失时按 CNRTINFOS_REF 从 CDN 回落
    radio = [c for c in big["channels"] if c.get("mediaType") == "radio"]
    prov_of = {c["id"]: (c.get("region") or {}).get("province", "") for c in radio}
    idx = index_of(radio)
    prev = load_prev(OUT)
    rows = []
    for st in stations.values():
        manual = MANUAL.get(st["name"])
        if manual:
            m = next((x for x in radio if x["id"] == manual), None)
            if m:
                rows.append([st["eid"], st["name"], st["broadcaster"], m["id"], m["name"],
                             "manual", "5", prov_of.get(m["id"], "")])
                continue
            print(f"align: MANUAL 指向的频道已不在锚点里：{st['name']} → {manual}", file=sys.stderr)
        best = best_candidate(st["name"], idx, prev.get(st["eid"]))
        if best:
            score, keep, ev, cand = best
            if ev == "review" and not keep:
                # 仅地名 + 部分类别相符：不写入 channel_id，交人工确认（build_unified 也不采信 review）
                rows.append([st["eid"], st["name"], st["broadcaster"], "", cand["name"],
                             "review", str(score), ""])
            else:
                rows.append([st["eid"], st["name"], st["broadcaster"], cand["id"], cand["name"],
                             ev, str(score), prov_of.get(cand["id"], "")])
        else:
            rows.append([st["eid"], st["name"], st["broadcaster"], "", "", "excluded", "0", ""])
    header = ["cnrtv_eid", "cnrtv_name", "broadcaster", "channel_id", "channel_name",
              "evidence", "score", "province"]
    OUT.write_text("\t".join(header) + "\n" + "\n".join("\t".join(r) for r in rows) + "\n",
                   encoding="utf-8")
    c = Counter(r[5] for r in rows)
    print("cnrtv stations:", len(rows), dict(c))
    confirmed = [r for r in rows if r[3] and r[5] in ("exact", "alias", "synonym", "manual")]
    review = [r for r in rows if r[5] == "review"]
    print("confirmed:", len(confirmed), "| review candidates:", len(review))
    print("registry covered (confirmed):", len({r[3] for r in confirmed}), "/", len(radio))
    print("review examples:", [(r[1], r[4]) for r in review[:8]])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())