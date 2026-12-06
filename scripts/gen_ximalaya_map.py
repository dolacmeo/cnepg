#!/usr/bin/env python3
"""生成 rules/upstream-ximalaya-channels.tsv：喜马拉雅直播电台 radioId → cnrtinfos channel_id（仅广播）。

枚举：mobile.ximalaya.com/radio-first-page-app/search 是喜马拉雅网页版「电台」页
（www.ximalaya.com/radio/）自己调用的列表接口，按「地区 × 分类」分页（locationId / locationTypeId / categoryId / pageNum，
pageSize 48，每格最多回 300 条）；分类与地区表取自 radio-first-page-app/homePage 的 SEARCH 模块。
它不是 robots.txt 禁止且被风控的 /revision/search/main（www.ximalaya.com/robots.txt: Disallow: /revision/search/main/）。
只保留 id / name / categoryId / categoryName / playCount（丢弃 playUrl、封面等一切播放地址字段），请求间隔 ≥300ms、带 UA，
响应落 tmp/ximalaya-radio-cache/（精简后的列表，7 天内复用）。

匹配：上游 name 与锚点 dist/cnrtinfos.json 的广播频道（mediaType=radio）name / aliases 比对——
  exact  = 去首尾空白、压缩空白后与规范名逐字相同；
  alias  = 与某别名逐字相同；或归一后与规范名 / 别名相同——归一 = 去 FM/AM 频率、去「广播电视台 / 人民广播 / 融媒体中心」机构前缀，
           再 name-norm（去「广播/电台/频率」等词、去空白与括号、小写，与 scripts/exec_rules.norm_cnepg 同款）；
  review = 只在去 FM/AM 频率前缀、互为包含或高相似度（≥0.82）时命中：local_id 留空、candidate 写进 note，规则不采信。
同一个规范频道被多个上游电台命中时，TSV 顺序即优先级（exact > alias，playCount 大者在前），规则 first_wins 取首行；
一个上游名命中多个规范频道（歧义）时降为 review。

用法：python scripts/gen_ximalaya_map.py [--check] [--quick] [--refresh]
  --check   只打印统计，不写文件；--quick 只按「地区」与「分类」各枚举一遍（不做交叉）；--refresh 忽略缓存。
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from collector import anchor as ANCHOR  # noqa: E402  锚点取用：本地优先，缺失时按 CNRTINFOS_REF 从 CDN 回落
from collector.paths import from_env as anchor_paths, resolve_rules_root  # noqa: E402  规则根目录（CNEPG_RULES_DIR，默认 <仓库根>/rules/）
OUT = resolve_rules_root(ROOT) / "upstream-ximalaya-channels.tsv"
CACHE = ROOT / "tmp" / "ximalaya-radio-cache"
_ANCHOR = anchor_paths()          # 本地锚点优先；缺失时回落到 CDN（见 collector/anchor.py）
CHANNELS = _ANCHOR.registry       # 本地名录路径；实际读取走 ANCHOR.load_registry（可回落）
HOME = "https://mobile.ximalaya.com/radio-first-page-app/homePage"
SEARCH = "https://mobile.ximalaya.com/radio-first-page-app/search?locationId={lid}&locationTypeId={ltid}&categoryId={cid}&pageNum={page}&pageSize=48"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36 cnepg-gen-ximalaya-map/0.1"
THROTTLE = 0.35
TTL = 7 * 86400
PAGE_SIZE = 48
TZ = timezone(timedelta(hours=8))


def ws(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def norm(s: str) -> str:
    """与 scripts/exec_rules.norm_cnepg 同款：去「时间表/广播/电台/频率」等词、去空白与括号、小写。"""
    s = re.sub(r"节目时间表|时间表|节目表|广播电台|人民广播电台|广播|电台|频率", "", str(s or ""))
    return re.sub(r"[\s·・\-—_()（）]", "", s).lower()


def strip_freq(s: str) -> str:
    """去掉开头的 FM/AM 频率（FM105.4 滁州旅游交通广播）或结尾带 FM/AM 标记的频率（南充交通音乐广播FM91.5）。"""
    s = re.sub(r"^(FM|AM)\s*\d{2,4}(?:\.\d+)?", "", ws(s), flags=re.I)
    return re.sub(r"(?:FM|AM)\s*\d{2,4}(?:\.\d+)?$", "", s, flags=re.I).strip(" -·:")


def key(s: str) -> str:
    """alias 档的归一键：去频率、去「广播电视台 / 人民广播 / 融媒体中心」机构前缀（临汾广播电视台综合广播 = 临汾综合广播），再 name-norm。"""
    return norm(re.sub(r"广播电视台|人民广播|融媒体中心", "", strip_freq(s)))


def fetch_list(url: str) -> dict:
    """带精简缓存的 GET：缓存里只留 id/name/分类/播放数，不留 playUrl / 封面。"""
    path = CACHE / (hashlib.sha1(url.encode()).hexdigest() + ".json")
    if path.exists():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if datetime.now(TZ).timestamp() - cached["fetchedAt"] < TTL:
                return cached
        except (OSError, ValueError, KeyError, TypeError):
            pass
    time.sleep(THROTTLE)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        doc = json.loads(resp.read().decode("utf-8"))
    data = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(data, dict):
        raise RuntimeError(f"{url}: ret={doc.get('ret') if isinstance(doc, dict) else '?'} msg={doc.get('msg') if isinstance(doc, dict) else '?'}")
    slim = {"fetchedAt": datetime.now(TZ).timestamp(), "total": int(data.get("total") or 0), "pageNum": int(data.get("pageNum") or 1),
            "radios": [{"id": int(r["id"]), "name": ws(r.get("name")), "categoryId": r.get("categoryId"), "categoryName": ws(r.get("categoryName")),
                        "playCount": int(r.get("playCount") or 0)} for r in data.get("radios") or [] if isinstance(r, dict) and r.get("id")]}
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(slim, ensure_ascii=False), encoding="utf-8")
    return slim


def home_filters() -> tuple[list[dict], list[dict]]:
    doc = fetch_list(HOME)
    return doc.get("locations", []), doc.get("categories", [])


def fetch_home() -> dict:
    path = CACHE / (hashlib.sha1(HOME.encode()).hexdigest() + ".json")
    if path.exists():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if datetime.now(TZ).timestamp() - cached["fetchedAt"] < TTL:
                return cached
        except (OSError, ValueError, KeyError, TypeError):
            pass
    time.sleep(THROTTLE)
    req = urllib.request.Request(HOME, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        doc = json.loads(resp.read().decode("utf-8"))
    module = next((m for m in (doc.get("data") or {}).get("modules", []) if m.get("type") == "SEARCH"), {})
    slim = {"fetchedAt": datetime.now(TZ).timestamp(),
            "locations": [{"id": m.get("id"), "name": ws(m.get("name")), "typeId": m.get("sort")} for m in module.get("locations") or []],
            "categories": [{"id": m.get("id"), "name": ws(m.get("name"))} for m in module.get("categories") or []]}
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(slim, ensure_ascii=False), encoding="utf-8")
    return slim


def enumerate_radios(quick: bool) -> tuple[dict[int, dict], int, int]:
    """地区 × 分类 逐格分页枚举。返回 (radioId → {name, categoryName, locations, playCount}, 请求数, 失败数)。"""
    home = fetch_home()
    locations, categories = home["locations"], home["categories"]
    cells = [(loc, None) for loc in locations] + [(None, cat) for cat in categories] if quick else \
            [(loc, cat) for loc in locations for cat in categories]
    radios: dict[int, dict] = {}
    requests = failures = 0
    for loc, cat in cells:
        lid = int((loc or {}).get("id") or 0)
        ltid = int((loc or {}).get("typeId") or 0)
        cid = int((cat or {}).get("id") or 0)
        page, total = 1, None
        while True:
            url = SEARCH.format(lid=lid, ltid=ltid, cid=cid, page=page)
            try:
                data = fetch_list(url)
            except Exception as exc:  # noqa: BLE001 — 单格失败不影响其他格
                failures += 1
                print(f"  ! {loc and loc['name']}/{cat and cat['name']} p{page}: {exc}", file=sys.stderr)
                break
            requests += 1
            total = data["total"]
            for r in data["radios"]:
                entry = radios.setdefault(r["id"], {"name": r["name"], "categoryId": r["categoryId"], "categoryName": r["categoryName"],
                                                    "locations": [], "playCount": r["playCount"]})
                if loc and loc["name"] not in entry["locations"]:
                    entry["locations"].append(loc["name"])
                entry["playCount"] = max(entry["playCount"], r["playCount"])
            if page * PAGE_SIZE >= total or not data["radios"] or page >= 20:
                break
            page += 1
    return radios, requests, failures


def build_index(channels: list[dict]) -> tuple[dict[str, list[dict]], dict[str, list[dict]], dict[str, list[dict]], dict[str, list[dict]]]:
    exact, alias, norms, keys = {}, {}, {}, {}
    for ch in channels:
        if ch.get("mediaType") != "radio":
            continue
        exact.setdefault(ws(ch["name"]), []).append(ch)
        for a in ch.get("aliases") or []:
            if ws(a):
                alias.setdefault(ws(a), []).append(ch)
        for n in [ch["name"], *(ch.get("aliases") or [])]:
            for k in {norm(n), key(n)}:
                if k:
                    norms.setdefault(k, []).append(ch)
    return exact, alias, norms, keys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="喜马拉雅直播电台 radioId → cnrtinfos 广播频道映射")
    ap.add_argument("--check", action="store_true", help="只打印统计，不写文件")
    ap.add_argument("--quick", action="store_true", help="只按地区、按分类各枚举一遍（不做交叉）")
    ap.add_argument("--refresh", action="store_true", help="忽略缓存重新枚举")
    args = ap.parse_args(argv)
    if args.refresh and CACHE.exists():
        for p in CACHE.glob("*.json"):
            p.unlink()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass
    radios, requests, failures = enumerate_radios(args.quick)
    big = ANCHOR.load_registry(_ANCHOR)
    exact, alias, norms, keys = build_index(big["channels"])
    rows, used, stats = [], {}, {"exact": 0, "alias": 0, "review": 0, "none": 0}
    for rid in sorted(radios):
        r = radios[rid]
        name = r["name"]
        cands, evidence = [], ""
        if name in exact:
            cands, evidence = exact[name], "exact"
        elif name in alias:
            cands, evidence = alias[name], "alias"
        elif key(name) in norms:                              # name-norm：去频率、去机构前缀后相同
            cands, evidence = norms[key(name)], "alias"
        if len(cands) > 1:                                # 歧义：多个规范频道同名 → 不采信
            evidence = "review"
        if not cands:
            evidence = "review"
            loose = key(name)
            seen = set()
            for nkey, chs in norms.items():
                for ch in chs:
                    if ch["id"] in seen:
                        continue
                    k = key(ch["name"])
                    ratio = difflib.SequenceMatcher(None, loose, nkey).ratio() if loose else 0
                    if (loose and len(loose) >= 3 and (loose == k or (min(len(loose), len(nkey)) >= 4 and (loose in nkey or nkey in loose)))) \
                            or (loose and len(loose) >= 3 and ratio >= 0.82):
                        seen.add(ch["id"])
                        cands.append((ratio, ch))
            cands.sort(key=lambda x: (-x[0], x[1]["id"]))
        if not cands:
            stats["none"] += 1
            continue
        if evidence == "review":                   # 模糊命中：(相似度, 频道) 元组；歧义同名：(频道, 频道)
            pairs = cands if cands and isinstance(cands[0], tuple) else [(1.0, ch) for ch in cands]
            chan = pairs[0][1]
            stats["review"] += 1
            note = "候选：" + "；".join(f"{ch['id']}「{ch['name']}」({ratio:.2f})" for ratio, ch in pairs[:3]) + "。"
            note += f"自动匹配；喜马拉雅分类={r['categoryName'] or r['categoryId']}；枚举地区={'/'.join(r['locations'][:4]) or '-'}；playCount={r['playCount']}"
            if len(cands) > 1 and isinstance(cands[0], dict):
                note = "歧义：多个规范频道同名/同别名，不采信。" + note
            rows.append((rid, chan, "review", name, note, []))
            continue
        chan = cands[0]
        if chan["id"] in used:                           # 同一规范频道已有更优上游电台（exact > alias、playCount 大者在前）
            used[chan["id"]][4] += f"；同频道另有上游电台 {rid}「{name}」"
            continue
        note = f"自动匹配；喜马拉雅分类={r['categoryName'] or r['categoryId']}；枚举地区={'/'.join(r['locations'][:4]) or '-'}；playCount={r['playCount']}"
        stats[evidence] += 1
        entry = [rid, chan, evidence, name, note, []]
        used[chan["id"]] = entry
        rows.append(entry)
    order = {"exact": 0, "alias": 1, "review": 2}
    rows.sort(key=lambda x: (order[x[2]], -radios[x[0]]["playCount"] if x[0] in radios else 0, x[0]))
    lines = [f"# cnepg 上游频道映射：ximalaya-radio（喜马拉雅直播电台 live.ximalaya.com/live-web/v1/getProgramSchedules?radioId=<id>）。规则见 rules/rules/ximalaya-radio.yaml。",
             f"# 由 scripts/gen_ximalaya_map.py 生成（勿手改）。radioId 枚举自 mobile.ximalaya.com/radio-first-page-app/search（网页版电台页的列表接口，地区 × 分类），",
             "# 只取节目单元数据，不含任何播放地址。evidence：exact=与规范名逐字相同；alias=与别名相同，或去频率/机构前缀 + name-norm 后相同；review=仅模糊命中，local_id 留空、不采信（候选见 note）。",
             "# local_id 为空的行不参与映射；同一规范频道多行时规则 first_wins 取首行。许可：无开放许可（商业聚合，只进收集面）。",
             "# feed_id\tupstream_id\tname\tlocal_number\tlocal_id\tlocal_name\tmedia_type\tevidence\tnote"]
    for rid, chan, evidence, name, note, _ in rows:
        lines.append("\t".join(["ximalaya-radio", str(rid), name, chan.get("number") or "", chan["id"] if evidence != "review" else "",
                                 chan["name"], "radio", evidence, note]))
    text = "\n".join(lines) + "\n"
    if not args.check:
        OUT.write_text(text, encoding="utf-8")
    print(f"radios enumerated={len(radios)} (requests {requests}, failures {failures}) · exact {stats['exact']} / alias {stats['alias']} / "
          f"review {stats['review']} / unmatched {stats['none']} · rows {len(rows)} -> {OUT.relative_to(ROOT).as_posix() if not args.check else '(--check, not written)'}")
    return 0 if not failures else 2


if __name__ == "__main__":
    raise SystemExit(main())
