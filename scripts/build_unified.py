#!/usr/bin/env python3
"""把各源已对齐的频道按档合并后落成统一分片（channel_id 为键，ISO 8601 时间）。

合并（scripts/merge_sources.py）：同一频道同一天多源有数据时，按优先级（数字小者为主源）逐档合并——
主源的档全保留，缺口由次优先源补并标 "padded": "<feed>"，同起点不同名记入 data/conflicts/<D>.tsv（不静默）；
不插值、不造节目。优先级 / 公开面 / 是否只补位，一律以 rules/rules/<feed>.yaml 的 merge 段为准（没有规则的源退回
rules/sources.tsv + rules/upstream-feeds.tsv 的 priority 列）。规则源数据取 data/raw/<feed>/<D>.json（当日缺失则用该目录
最新一天）；merge.fill_only 的源只补位不作主源，带 merge.crosscheck 的源只在对拍报告 verdict == pass 的频道日补位，
并按 scripts/crosscheck_kuke31.py 的 FILLERS 丢弃占位标题。cnrtv 仍是兜底：只在一个频道没有其他非补位源时按需抓取（有缓存）。

产物：
  site/manifest.json                 版本、生成时间、覆盖度
  site/index.json                    频道清单（id/台号/名称/层级/省/gb/台标/now/next；契约 §4）
  site/ch/<channel_id>.json          频道详情（别名、状态、频率、台标、可用日期 + 每日主源；契约 §6）
  site/d/<YYYY-MM-DD>/<channel_id>.json  单频道单日节目
"""
from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "adapters"))
import cnrtv as A  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))
from collector import anchor as ANCHOR  # noqa: E402  锚点取用：本地优先，缺失时按 CNRTINFOS_REF 从 CDN 回落
from collector.paths import from_env as anchor_paths, resolve_rules_root  # noqa: E402  规则根目录（CNEPG_RULES_DIR，默认 <仓库根>/rules/）
from merge_sources import format_conflicts_tsv, merge_channel, parse_priority, primary_source  # noqa: E402
from crosscheck_kuke31 import FILLERS  # noqa: E402  社区源占位标题（与对拍脚本同一集合）
from exec_rules import load_yaml  # noqa: E402  与执行器同一套 YAML 解析（pyyaml 或标准库回退）
import site_common as COMMON  # noqa: E402  台标 / now-next / 频道公共字段（与 bundle 内 site/ 同一套）

TZ = timezone(timedelta(hours=8))
NOW = datetime.now(TZ)
RULES_ROOT = resolve_rules_root(ROOT)
OUT = ROOT / "site"
MAP = RULES_ROOT / "cnrtv-channel-map.tsv"
_ANCHOR = anchor_paths()          # 本地锚点优先；缺失时回落到 CDN（见 collector/anchor.py）
CHANNELS = _ANCHOR.registry       # 本地名录路径；实际读取走 ANCHOR.load_registry（可回落）


def load_cnr(big_channels):
    """官方源（中国广播网）周表 -> channel_id -> programmes。优先级高于聚合站。"""
    path = ROOT / "tmp" / "cnr-weekly.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    by_name = {}
    for c in big_channels:
        for name in [c["name"], *(c.get("aliases") or [])]:
            by_name.setdefault(_norm(name), c["id"])
    out = {}
    for page, item in data.items():
        title = item.get("title", "")
        m = re.search(r"（([^）]+)）", title)
        key = _norm(m.group(1) if m else title.replace("时间表", ""))
        cid = by_name.get(key)
        if cid:
            out[cid] = item["programmes"]
    return out


def load_cntv():
    """央视网电视节目单（官方），channel_id -> programmes。"""
    path = ROOT / "tmp" / "cntv-tv.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def load_csztv():
    """苏州总台官网节目时间表（官方源，电视）。"""
    path = ROOT / "tmp" / "csztv-tv.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def load_tvmao():
    """电视猫（商业源）电视节目单，优先级低于央视网。"""
    path = ROOT / "tmp" / "tvmao-tv.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _norm(s: str) -> str:
    s = re.sub(r"节目时间表|时间表|节目表|广播电台|人民广播电台|广播|电台|频率", "", s or "")
    s = re.sub(r"[\s·・\-—_()（）]", "", s)
    return s.lower()


def load_map():
    rows = MAP.read_text(encoding="utf-8").strip().splitlines()[1:]
    out = {}
    for line in rows:
        parts = line.split("\t")
        if len(parts) < 8 or parts[5] not in ("exact", "alias", "synonym", "manual") or not parts[3]:
            continue
        eid, cid = parts[0], parts[3]
        # 一个频道可能对应多个 eid，保留第一个
        out.setdefault(cid, eid)
    return out


def load_priority() -> dict:
    """合并优先级：rules/sources.tsv 的 priority 列打底，rules/upstream-feeds.tsv 的 priority 列覆盖（数字小者为主源）。"""
    feeds = (RULES_ROOT / "upstream-feeds.tsv").read_text(encoding="utf-8").splitlines()
    sources = (RULES_ROOT / "sources.tsv").read_text(encoding="utf-8").splitlines()
    return parse_priority(feeds, sources)


RULES = RULES_ROOT / "rules"
RAW = ROOT / "data" / "raw"
ADAPTER_FEEDS = ("cnr-cn", "cntv-zh", "csztv-cn", "tvmao-zh")  # 走 tmp/ 适配器产物；cnrtv-cn 按需抓取


def load_rule_sources(priority: dict) -> tuple[dict, set, set]:
    """rules/rules/<feed>.yaml 的 merge 段 → (规则源配置, fill_only 集合, publishable 集合)。

    merge.priority 覆盖登记表优先级；没有 merge 段的规则文件（如 diff-whitelist）忽略。
    """
    rules, fill_only, publishable = {}, set(), set()
    for path in sorted(RULES.glob("*.yaml")):
        doc = load_yaml(path)
        merge, feed = doc.get("merge"), doc.get("feed_id")
        if not isinstance(feed, str) or not isinstance(merge, dict):
            continue
        rules[feed] = merge
        if isinstance(merge.get("priority"), int):
            priority[feed] = merge["priority"]
        if merge.get("fill_only"):
            fill_only.add(feed)
        if merge.get("publishable"):
            publishable.add(feed)
    return rules, fill_only, publishable


def load_raw_feed(feed: str, today) -> tuple[dict, str | None]:
    """data/raw/<feed>/<D>.json（{channel_id: [{s, e, title, ...}]}）；当日文件缺失时退回该目录最新一天（执行器失败时保留旧产物）。"""
    folder = RAW / feed
    if not folder.exists():
        return {}, None
    today_file = folder / f"{today.isoformat()}.json"
    files = sorted(p for p in folder.glob("*.json") if not p.name.endswith(".meta.json"))
    pick = today_file if today_file.exists() else (files[-1] if files else None)
    if pick is None:
        return {}, None
    return json.loads(pick.read_text(encoding="utf-8")), pick.stem


def crosscheck_passes(report: str, today):
    """对拍报告里 verdict == pass 的 (channel_id, date)。没配报告 → None（不设门槛）；报告文件缺失 → 空集（整体不补位）。"""
    if not report:
        return None
    path = ROOT / report.replace("<D>", today.isoformat())
    if not path.exists():
        return set()
    lines = path.read_text(encoding="utf-8").splitlines()
    head = lines[0].split("\t")
    ci, di, vi = head.index("channel_id"), head.index("date"), head.index("verdict")
    out = set()
    for line in lines[1:]:
        cells = line.split("\t")
        if len(cells) > max(ci, di, vi) and cells[vi] == "pass":
            out.add((cells[ci], cells[di]))
    return out


def load_rule_data(rules: dict, fill_only: set, today) -> tuple[dict, dict]:
    """规则源（非适配器源）的节目数据 {feed: {cid: rows}} 与审计信息；fill_only 源按 FILLERS 与对拍报告过滤。"""
    data, meta = {}, {}
    for feed, merge in rules.items():
        if feed in ADAPTER_FEEDS or feed == "cnrtv-cn":
            continue
        rows_by_cid, raw_date = load_raw_feed(feed, today)
        raw_n = sum(len(v) for v in rows_by_cid.values())
        dropped = 0
        if feed in fill_only:
            passes = crosscheck_passes((merge.get("crosscheck") or {}).get("report", ""), today)
            kept = {}
            for cid, rows in rows_by_cid.items():
                ok = [p for p in rows if str(p.get("title", "")).strip() not in FILLERS
                      and (passes is None or (cid, p["s"][:10]) in passes)]
                dropped += len(rows) - len(ok)
                if ok:
                    kept[cid] = ok
            rows_by_cid = kept
        data[feed] = rows_by_cid
        meta[feed] = {"rawDate": raw_date, "rawProgrammes": raw_n, "droppedFillersOrNotPass": dropped,
                      "channels": len(rows_by_cid), "programmes": raw_n - dropped}
    return data, meta


def main():
    mapping = load_map()
    big = ANCHOR.load_registry(_ANCHOR)
    by_id = {c["id"]: c for c in big["channels"]}
    today = NOW.date()
    monday = today - timedelta(days=today.isoweekday() - 1)
    # 先清空产物，避免上一次构建的残留文件导致「磁盘数 > manifest 数」
    import shutil
    for sub in ("ch", "d"):
        target = OUT / sub
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)

    index = []
    written = defaultdict(int)
    days_seen = set()
    total = 0
    quality = {"daysWithGaps": 0, "daysShortOfHalfDay": 0, "coveredSeconds": 0, "dayCount": 0}
    per_source = defaultdict(int)
    cnr_data = load_cnr(big["channels"])
    cntv_data = load_cntv()
    tvmao_data = load_tvmao()
    csztv_data = load_csztv()
    priority = load_priority()
    rules, fill_only, publishable = load_rule_sources(priority)
    rule_data, rule_meta = load_rule_data(rules, fill_only, NOW.date())
    all_conflicts = []
    merge_stats = {"paddedProgrammes": 0, "paddedChannelDays": 0, "fillDays": 0}
    extra_ids = ([c for c in cnr_data if c not in mapping]
                 + [c for c in cntv_data if c not in mapping]
                 + [c for c in csztv_data if c not in mapping]
                 + [c for c in tvmao_data if c not in mapping]
                 + [c for data in rule_data.values() for c in data if c not in mapping])
    # 去重：同一 channel_id 可能同时出现在多个源的补集里
    for cid in dict.fromkeys(list(mapping) + extra_ids):
        meta = by_id.get(cid)
        if not meta:
            continue
        # 该频道各源数据：cnr / cntv / csztv / tvmao 已在 tmp/；cnrtv 只在其他源都没有数据时按需抓取（兜底）
        # 该频道各源数据：适配器源来自 tmp/，规则源来自 data/raw/；cnrtv 只在没有非补位源提供数据时按需抓取（兜底）
        chan_src = {src: data[cid] for src, data in (("cnr-cn", cnr_data), ("cntv-zh", cntv_data),
                                                      ("csztv-cn", csztv_data), ("tvmao-zh", tvmao_data))
                    if cid in data and data[cid]}
        for feed, data in rule_data.items():
            if cid in data:
                chan_src[feed] = data[cid]
        if cid in mapping:  # 有 cnrtv 映射就取用（页面已在缓存）；优先级只决定同档谁为主
            try:
                html = A.fetch(f"/epg{mapping[cid]}.html")
                progs = [p for p in A.to_programmes(A.parse_week(html), monday) if str(p.get("title", "")).strip()]  # 与规则层同口径：空标题丢弃
            except Exception:
                progs = []
            if False:
                continue
            if not progs and not any(s not in fill_only for s in chan_src):  # 没有任何主源就不出频道文件（A6/A8）
                continue
            chan_src["cnrtv-cn"] = progs
        days = sorted({p["s"][:10] for rows in chan_src.values() for p in rows})
        chan_primary = min((s for s in chan_src if s not in fill_only), key=lambda s: (priority.get(s, 1 << 30), s))
        detail = []
        published: list[dict] = []  # 该频道所有已出片的档，供 index.json 计算 now/next
        for day in days:
            # 按档合并：主源的档全保留，缺口由次优先源补（带 padded），同起点不同名记冲突；输出按 s 升序、无重叠
            rows, conflicts, pads = merge_channel(day, chan_src, priority, channel_id=cid, fill_only=fill_only)
            if not rows:
                continue
            source = primary_source(day, chan_src, priority, fill_only)
            all_conflicts.extend(conflicts)
            payload = {
                "schema": "cnepg/programmes/v1",
                "id": cid,
                "date": day,
                "timezone": "Asia/Shanghai",
                "source": source,
                "programmes": rows,
            }
            path = OUT / "d" / day / f"{cid}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            written[day] += 1
            days_seen.add(day)
            total += len(rows)
            for r in rows:
                per_source[r.get("padded", source)] += 1
            if pads:
                merge_stats["paddedProgrammes"] += len(pads)
                merge_stats["paddedChannelDays"] += 1
            if source != chan_primary:
                merge_stats["fillDays"] += 1
            detail.append({"date": day, "count": len(rows), "source": source})
            published.extend(rows)
            got = sum((datetime.fromisoformat(r["e"]) - datetime.fromisoformat(r["s"])).total_seconds()
                      for r in rows)
            quality["dayCount"] += 1
            quality["coveredSeconds"] += got
            if got < 43200:
                quality["daysShortOfHalfDay"] += 1
            for i in range(len(rows) - 1):
                if (datetime.fromisoformat(rows[i + 1]["s"])
                        - datetime.fromisoformat(rows[i]["e"])).total_seconds() > 600:
                    quality["daysWithGaps"] += 1
                    break
        if not detail:  # 只有补位源有数据的日子不出片，也就不出频道文件（A6/A8）
            continue
        fields = COMMON.channel_fields(meta)  # number/name/mediaType/level/province/gb/logo/logoCdn
        ch = {
            "schema": "cnepg/channel/v1",
            "id": cid,
            **fields,
            "aliases": meta.get("aliases", []),
            "status": meta.get("status"),
            "frequencies": meta.get("frequencies", []),
            "days": detail,
        }
        (OUT / "ch" / f"{cid}.json").write_text(json.dumps(ch, ensure_ascii=False), encoding="utf-8")
        nw, nx = COMMON.now_next(published, NOW)
        index.append({"id": cid, **fields, "now": nw, "next": nx})

    # ① 同档冲突不静默：按 D 写固定表头的 TSV（没有冲突也写表头，留下当日审计痕迹）
    conflicts_path = ROOT / "data" / "conflicts" / f"{today.isoformat()}.tsv"
    conflicts_path.parent.mkdir(parents=True, exist_ok=True)
    conflicts_path.write_text(format_conflicts_tsv(all_conflicts), encoding="utf-8")

    manifest = {
        "schema": "cnepg/site/v1",
        "generatedAt": NOW.isoformat(timespec="seconds"),
        "timezone": "Asia/Shanghai",
        "days": sorted(days_seen),
        "files": {
            "channel": len(index),
            "dayFragments": sum(written.values()),
            "programmes": total,
        },
        "coverage": {
            "registryChannels": len(by_id),
            "channelsWithProgrammes": len(index),
            "bySource": dict(per_source),
        },
        "sources": sorted(per_source),
        "merge": {
            "mode": "per-slot",
            "priority": {s: priority[s] for s in sorted(priority) if s in per_source},
            "publishable": sorted(publishable),
            "fillOnly": sorted(fill_only),
            "ruleSources": {feed: {"priority": priority.get(feed), "publishable": feed in publishable,
                                   "fillOnly": feed in fill_only, "inOutput": per_source.get(feed, 0), **rule_meta[feed]}
                            for feed in sorted(rule_data)},
            "paddedProgrammes": merge_stats["paddedProgrammes"],
            "paddedChannelDays": merge_stats["paddedChannelDays"],
            "fillDays": merge_stats["fillDays"],
            "conflicts": len(all_conflicts),
            "conflictsFile": conflicts_path.relative_to(ROOT).as_posix(),
        },
        "quality": {
            "meanDayCoverage": round(quality["coveredSeconds"] / max(quality["dayCount"], 1) / 86400, 4),
            "daysWithGaps": quality["daysWithGaps"],
            "daysShortOfHalfDay": quality["daysShortOfHalfDay"],
            "overlapsClipped": True,
        },
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "index.json").write_text(json.dumps({
        "schema": "cnepg/site/v1",
        "generatedAt": manifest["generatedAt"],
        "timezone": "Asia/Shanghai",
        "days": manifest["days"],
        "window": {"D": today.isoformat(), "days": manifest["days"]},
        "coverage": {"registryChannels": len(by_id), "channelsWithProgrammes": len(index)},
        "channels": sorted(index, key=lambda x: x["number"] or ""),
    }, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
