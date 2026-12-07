#!/usr/bin/env python3
"""按 epg/window.json 把 site/ 切成某一天 D 的可归档 bundle。

  dist/bundle/<D>/manifest.json        窗口、来源、覆盖、校验和、faces、revisions
  dist/bundle/<D>/guide-d1.xml.gz      仅 D-1 的 XMLTV（publishable）
  dist/bundle/<D>/guide-d0.xml.gz      仅 D 的 XMLTV（publishable）
  dist/bundle/<D>/site/                窗口内 d/ 分片 + ch/ + index.json（含 now/next、logo、gb）
  dist/bundle/<D>/coverage.json        attempted / mapped / withData / bySource / uncovered
  dist/bundle/<D>/corrections.json     相对上一版的差异（首版空数组）
  dist/bundle/<D>/checksums.json       sha256
  dist/collection/<D>/site/            非 publishable 的窗口内分片（本地，不归档）

用法：
  python scripts/build_bundle.py                 # D = 今天
  python scripts/build_bundle.py --date YYYY-MM-DD
  python scripts/build_bundle.py --check         # 重建到临时目录并与现有 bundle 比对（幂等验收）
幂等：同一输入两次构建，除 manifest.generatedAt / index.now|next 外字节一致（gzip mtime=0）。
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import shutil
import sys
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from collector import anchor as A  # noqa: E402  锚点取用：本地检出优先，缺失时按 CNRTINFOS_REF 从 CDN 取
from collector.paths import from_env as paths_from_env, resolve_rules_root  # noqa: E402
from site_common import channel_fields, now_next  # noqa: E402

TZ = timezone(timedelta(hours=8))
SITE = ROOT / "site"
DIST = ROOT / "dist"
WINDOW = ROOT / "epg" / "window.json"
PATHS = paths_from_env()
REGISTRY = PATHS.registry       # 本地名录；缺失时由 A.load_registry 回落到 CDN
RULES = resolve_rules_root(ROOT)  # 规则根目录（CNEPG_RULES_DIR，默认 <仓库根>/rules/）


def jdump(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def gz(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, filename="") as fh:
        fh.write(data)
    return buf.getvalue()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


FUTURE_DAYS = 6  # D+1 … D+6：与 rthk-hk 的 T+6、kuke31 的 7 天对齐


def future_day_list(d: date, site_dir: Path, limit: int = FUTURE_DAYS) -> list[str]:
    """D+1 … D+limit 中根 site/ 实际有分片的日期（升序）；只收窗口之后的连续日。"""
    out = []
    for k in range(1, limit + 1):
        day = (d + timedelta(days=k)).isoformat()
        if (site_dir / "d" / day).is_dir():
            out.append(day)
    return out


def load_day(site_dir: Path, day: str) -> tuple[dict, dict]:
    """读取某日全部分片 → ({cid: programmes}, {cid: source})；空分片不计。"""
    per: dict = {}
    src: dict = {}
    ddir = site_dir / "d" / day
    if not ddir.exists():
        return per, src
    for p in sorted(ddir.glob("*.json")):
        doc = json.loads(p.read_text(encoding="utf-8"))
        if doc.get("programmes"):
            per[doc["id"]] = doc["programmes"]
            src[doc["id"]] = doc.get("source", "")
    return per, src


def xmltv_time(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%Y%m%d%H%M%S %z")


def build_xmltv(index: dict, progs: dict, day: str) -> bytes:
    """单日 XMLTV：只含 start 落在 day 的档；频道与节目均按 id / start 升序，保证字节稳定。"""
    root = ET.Element("tv", {"generator-info-name": "cnepg", "generator-info-url": "https://github.com/dolacmeo/cnepg"})
    for cid in sorted(progs):
        ch = ET.SubElement(root, "channel", {"id": cid})
        meta = index.get(cid, {})
        ET.SubElement(ch, "display-name").text = meta.get("name") or cid
        if meta.get("number"):
            ET.SubElement(ch, "display-name").text = str(meta["number"])
    for cid in sorted(progs):
        for p in sorted(progs[cid], key=lambda x: x["s"]):
            el = ET.SubElement(root, "programme", {"start": xmltv_time(p["s"]), "stop": xmltv_time(p["e"]), "channel": cid})
            ET.SubElement(el, "title").text = p["title"]
    ET.indent(root, space="  ")
    return b'<?xml version="1.0" encoding="UTF-8"?>' + b"\n" + ET.tostring(root, encoding="utf-8") + b"\n"


def source_licenses() -> dict[str, str]:
    """rules/sources.tsv 的 license 列（源自行声明的许可文本）；缺表或缺列时返回空表。

    随 coverage.json 的 faces.sourceLicense 下发，服务端据此在 /v1/sources 与 /v1/coverage 暴露许可。
    """
    path = RULES / "sources.tsv"
    if not path.exists():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return {}
    header = lines[0].split("\t")
    if "feed_id" not in header or "license" not in header:
        return {}
    fi, li = header.index("feed_id"), header.index("license")
    out: dict[str, str] = {}
    for line in lines[1:]:
        cells = line.split("\t")
        if len(cells) <= max(fi, li) or not cells[fi].strip():
            continue
        lic = cells[li].strip()
        if lic and lic != "-":
            out[cells[fi].strip()] = lic
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="D（YYYY-MM-DD），默认今天")
    ap.add_argument("--as-of", help="now/next 的判定时刻（ISO），默认 generatedAt")
    ap.add_argument("--check", action="store_true", help="重建到临时目录并与现有 bundle 比对")
    args = ap.parse_args()

    window = json.loads(WINDOW.read_text(encoding="utf-8"))
    faces = window["faces"]
    tier_of = dict(faces["sourceTier"])
    tier_of.update(faces.get("overrides") or {})
    publish_tiers = set(faces["publishableTiers"])

    now = datetime.now(TZ)
    D = datetime.fromisoformat(args.date).date() if args.date else now.date()
    days = {"d1": (D - timedelta(days=1)).isoformat(), "d0": D.isoformat()}
    as_of = datetime.fromisoformat(args.as_of) if args.as_of else now
    if args.check and args.as_of is None:
        # 幂等比对要用与已归档 bundle 相同的判定时刻：now/next 随时刻变化，而 checksums.json 的 bytes 是原始字节数
        live_manifest = DIST / "bundle" / D.isoformat() / "manifest.json"
        if live_manifest.exists():
            as_of = datetime.fromisoformat(json.loads(live_manifest.read_text(encoding="utf-8"))["generatedAt"])

    site_manifest = json.loads((SITE / "manifest.json").read_text(encoding="utf-8"))
    registry = {c["id"]: c for c in A.load_registry(PATHS)["channels"]}

    target = ROOT / "tmp" / ("bundle-check-" + D.isoformat()) if args.check else DIST / "bundle" / D.isoformat()
    if target.exists():
        shutil.rmtree(target)
    (target / "site").mkdir(parents=True)

    per_day = {day: {} for day in days.values()}
    src_of = {day: {} for day in days.values()}
    for day in days.values():
        per_day[day], src_of[day] = load_day(SITE, day)

    # 未来日分片（E-10）：D+1 … D+6 有分片就带进 bundle 的 site/d/，只增文件；
    # manifest.window、coverage、corrections 与 index.json 的 window 都不变（归档语义仍是 D-1 + D）。
    future = future_day_list(D, SITE)
    fut_per = {day: {} for day in future}
    fut_src = {day: {} for day in future}
    for day in future:
        fut_per[day], fut_src[day] = load_day(SITE, day)

    def is_pub(src: str) -> bool:
        return tier_of.get(src, "community-unlicensed") in publish_tiers

    by_source = {}
    with_data = set()
    pub_ids = set()
    for day in days.values():
        for cid, progs in per_day[day].items():
            with_data.add(cid)
            src = src_of[day][cid]
            by_source[src] = by_source.get(src, 0) + len(progs)
            if is_pub(src):
                pub_ids.add(cid)

    written = {}
    coll = {}
    stripped = 0  # 公开面剔除的「非 publishable 来源补位档」数量
    pub_days: dict = {}  # cid -> {day: count}，只记公开面实际写出的分片（ch.days 必须与之对齐）
    for day in days.values():
        for cid, progs in per_day[day].items():
            src = src_of[day][cid]
            if is_pub(src):
                kept = [p for p in progs if not p.get("padded") or is_pub(p["padded"])]
                stripped += len(progs) - len(kept)
                if not kept:
                    coll["site/d/" + day + "/" + cid + ".json"] = jdump(
                        {"schema": "cnepg/programmes/v1", "id": cid, "date": day, "timezone": "Asia/Shanghai", "source": src, "programmes": progs})
                    continue
                progs = kept
                pub_days.setdefault(cid, {})[day] = len(kept)
            payload = {"schema": "cnepg/programmes/v1", "id": cid, "date": day, "timezone": "Asia/Shanghai",
                       "source": src, "programmes": progs}
            rel = "site/d/" + day + "/" + cid + ".json"
            (written if is_pub(src) else coll)[rel] = jdump(payload)

    # 未来日分片：只写公开面、且在窗口里已有频道的分片（与 ch/ 的频道集合对齐）；
    # 不计入 coverage / corrections，ch.days 里带 future: true 方便消费方区分。
    fut_counts: dict[str, dict] = {}
    for day in future:
        for cid, progs in fut_per[day].items():
            src = fut_src[day][cid]
            if cid not in pub_ids or not is_pub(src):
                continue
            kept = [p for p in progs if not p.get("padded") or is_pub(p["padded"])]
            if not kept:
                continue
            fut_counts.setdefault(cid, {})[day] = len(kept)
            written["site/d/" + day + "/" + cid + ".json"] = jdump(
                {"schema": "cnepg/programmes/v1", "id": cid, "date": day, "timezone": "Asia/Shanghai",
                 "source": src, "programmes": kept})

    # 实际写出的未来日（有些日期只在非公开面/窗口外频道有分片，就没写文件）
    future_out = sorted({day for days in fut_counts.values() for day in days})

    channels_out = []
    for cid in sorted(pub_ids):
        meta = registry.get(cid, {})
        days_list = []
        for day in days.values():
            if day in pub_days.get(cid, {}):
                days_list.append({"date": day, "count": pub_days[cid][day], "source": src_of[day][cid]})
        for day in future:
            if day in fut_counts.get(cid, {}):
                days_list.append({"date": day, "count": fut_counts[cid][day],
                                  "source": fut_src[day][cid], "future": True})
        base = channel_fields(meta)  # 与根 site/ 同一套字段拼装（scripts/site_common.py）
        ch = {"schema": "cnepg/channel/v1", "id": cid, **base,
              "aliases": meta.get("aliases", []), "status": meta.get("status"),
              "frequencies": meta.get("frequencies", []), "days": days_list}
        written["site/ch/" + cid + ".json"] = jdump(ch)
        allp = [p for day in days.values() if day in pub_days.get(cid, {}) for p in per_day[day].get(cid, [])
                if not p.get("padded") or is_pub(p["padded"])]
        nw, nx = now_next(allp, as_of)
        channels_out.append({"id": cid, **base, "now": nw, "next": nx})
    channels_out.sort(key=lambda x: (x["number"] or "", x["id"]))
    index_out = {"schema": "cnepg/site/v1", "generatedAt": as_of.isoformat(timespec="seconds"), "timezone": "Asia/Shanghai",
                 "days": list(days.values()), "window": {"D": D.isoformat(), "days": list(days.values())},
                 "coverage": {"registryChannels": len(registry), "channelsWithProgrammes": len(channels_out)},
                 "channels": channels_out}
    written["site/index.json"] = jdump(index_out)
    all_src = SITE / "all.json"  # 搜索索引随 bundle（服务端 /v1/search 需要；withProgrammes 按公开面重算）
    if all_src.exists():
        all_doc = json.loads(all_src.read_text(encoding="utf-8"))
        all_doc["withProgrammes"] = len(channels_out)
        written["site/all.json"] = jdump(all_doc)

    index_by_id = {c["id"]: c for c in channels_out}
    for tag, day in days.items():
        progs = {}
        for cid in pub_ids:
            rows = [p for p in per_day[day].get(cid, []) if p["s"][:10] == day]
            if rows:
                progs[cid] = rows
        written["guide-" + tag + ".xml.gz"] = gz(build_xmltv(index_by_id, progs, day))

    # 按省子集（d0），供只想要本省节目的播放器用户
    by_gb: dict[str, dict] = {}
    for cid, rows in progs.items():
        gb = (index_by_id.get(cid, {}).get("gb") or "000000")
        by_gb.setdefault(gb, {})[cid] = rows
    for gb, rows in sorted(by_gb.items()):
        written["guide-" + gb + ".xml.gz"] = gz(build_xmltv(index_by_id, rows, days["d0"]))
    _licenses = source_licenses()  # 源许可（rules/sources.tsv 的 license 列）
    by_src_ch = {}
    for day in days.values():
        for cid in per_day[day]:
            src = src_of[day][cid]
            by_src_ch.setdefault(src, set()).add(cid)
    coverage = {"D": D.isoformat(), "window": list(days.values()), "attempted": len(registry),
                "withDataAnyFace": len(with_data), "publishable": len(pub_ids),
                "bySourceProgrammes": dict(sorted(by_source.items())),
                "bySourceChannels": {k: len(v) for k, v in sorted(by_src_ch.items())},
                "faces": {"publishableTiers": sorted(publish_tiers), "sourceTier": tier_of,
                          "sourceLicense": {k: v for k, v in sorted(_licenses.items())
                                            if k in by_source or k in tier_of}},
                "uncovered": sorted(c for c in registry if c not in with_data),
                "collectionOnly": sorted(with_data - pub_ids), "strippedPadded": stripped}
    conflicts_tsv = ROOT / "data" / "conflicts" / (D.isoformat() + ".tsv")
    if conflicts_tsv.exists():  # 审计：同档冲突不静默，随 bundle 归档
        written["conflicts-d0.tsv"] = conflicts_tsv.read_bytes()
    written["coverage.json"] = jdump(coverage)
    written["corrections.json"] = jdump([])
    def norm_index(b: bytes) -> bytes:
        doc = json.loads(b)
        doc.pop("generatedAt", None)
        for c in doc.get("channels", []):
            c.pop("now", None)
            c.pop("next", None)
        return jdump(doc)
    # 易变文件（now/next、generatedAt）按归一化内容记哈希，保证幂等比对稳定
    files = {rel: {"sha256": sha256(norm_index(b) if rel == "site/index.json" else b), "bytes": len(b),
                   **({"normalized": True} if rel == "site/index.json" else {})} for rel, b in sorted(written.items())}
    written["checksums.json"] = jdump({"schema": "cnepg/checksums/v1", "D": D.isoformat(), "files": files})
    manifest = {"schema": "cnepg/bundle/v1", "D": D.isoformat(), "window": list(days.values()),
                # 未来日分片（E-10）只为消费方取未来节目单；不进归档窗口、不影响 coverage / corrections
                "futureDays": future_out,
                "generatedAt": as_of.isoformat(timespec="seconds"), "timezone": "Asia/Shanghai",
                "upstreamGeneratedAt": site_manifest.get("generatedAt"),
                "sources": sorted(by_source),
                "publishableSources": sorted(s for s in by_source if is_pub(s)),
                "coverage": {k: coverage[k] for k in ("attempted", "withDataAnyFace", "publishable")},
                "files": {"count": len(written), "bytes": sum(len(b) for b in written.values())},
                "revisions": [{"version": 1, "at": as_of.isoformat(timespec="seconds"), "note": "first"}],
                "idempotency": {"rule": window["idempotency"]["rule"], "volatile": ["manifest.json", "site/index.json"]},
                "license": {"code": "MIT", "data": "CC BY 4.0", "notice": "programme and logo copyrights belong to their owners; see DISCLAIMER.md"}}
    written["manifest.json"] = jdump(manifest)
    written["release.json"] = jdump({"schema": "cnepg/release/v1", "D": D.isoformat(), "window": list(days.values()),
                                     "license": manifest["license"], "coverage": coverage,
                                     "files": sorted(k for k in written if k.startswith("guide-")),
                                     "import": {"xmltv": "guide-d0.xml.gz / guide-<gb>.xml.gz 解压后导入 TVBox / Kodi（XMLTV）"}})

    for rel, data in written.items():
        p = target / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    if coll:
        cdir = DIST / "collection" / D.isoformat()
        if cdir.exists():
            shutil.rmtree(cdir)
        for rel, data in coll.items():
            p = cdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        (cdir / "coverage.json").write_bytes(jdump({"collectionOnly": coverage["collectionOnly"], "files": len(coll)}))

    if args.check:
        live = DIST / "bundle" / D.isoformat()
        diffs = []
        if not live.exists():
            diffs.append("no existing bundle")
        else:
            names = sorted(set(p.relative_to(live).as_posix() for p in live.rglob("*") if p.is_file()) |
                           set(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()))
            for n in names:
                a, b = live / n, target / n
                if n in ("manifest.json", "site/index.json"):
                    ja = json.loads(a.read_bytes()) if a.exists() else {}
                    jb = json.loads(b.read_bytes()) if b.exists() else {}
                    for d_ in (ja, jb):
                        d_.pop("generatedAt", None)
                        d_.pop("revisions", None)
                    for c in ja.get("channels", []):
                        c.pop("now", None)
                        c.pop("next", None)
                    for c in jb.get("channels", []):
                        c.pop("now", None)
                        c.pop("next", None)
                    if ja != jb:
                        diffs.append(n + ": semantic diff")
                    continue
                if not a.exists() or not b.exists() or a.read_bytes() != b.read_bytes():
                    diffs.append(n)
        shutil.rmtree(target)
        print(json.dumps({"idempotent": not diffs, "diffs": diffs[:20]}, ensure_ascii=False))
        return 0 if not diffs else 2

    print(json.dumps({"bundle": str(target), "D": D.isoformat(), "publishableChannels": len(pub_ids),
                      "collectionOnly": len(coverage["collectionOnly"]), "files": len(written),
                      "bytes": manifest["files"]["bytes"], "bySourceChannels": coverage["bySourceChannels"]},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
