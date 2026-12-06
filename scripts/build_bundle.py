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
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from collector import anchor as A  # noqa: E402  锚点取用：本地检出优先，缺失时按 CNRTINFOS_REF 从 CDN 取
from collector.paths import from_env as paths_from_env  # noqa: E402

TZ = timezone(timedelta(hours=8))
SITE = ROOT / "site"
DIST = ROOT / "dist"
WINDOW = ROOT / "epg" / "window.json"
PATHS = paths_from_env()
LOGOS = PATHS.logo_dir          # 本地 x256 WebP；无图 → logo=null
REGISTRY = PATHS.registry       # 本地名录；缺失时由 A.load_registry 回落到 CDN


def jdump(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def gz(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, filename="") as fh:
        fh.write(data)
    return buf.getvalue()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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


def now_next(programmes: list, as_of: datetime):
    """按 as_of 落点判定 now/next；生成端计算，客户端不重算。"""
    iso = as_of.isoformat()
    now = nxt = None
    for p in sorted(programmes, key=lambda x: x["s"]):
        if p["e"] <= iso:
            continue
        if p["s"] <= iso:
            now = p
        else:
            nxt = p
            break
    return now, nxt


_LOGO_NUMBERS: set[str] | None = None


def logo_numbers() -> set[str]:
    """有台标的台号集合：本地 `logos-*.json` 索引或 CDN 上同一份索引（见 anchor.logo_numbers）。"""
    global _LOGO_NUMBERS
    if _LOGO_NUMBERS is None:
        _LOGO_NUMBERS = A.logo_numbers(PATHS)
    return _LOGO_NUMBERS


def logo_path(number) -> str | None:
    """站点内相对路径（本地有 x256 WebP 时）；无本地图但锚点索引里有，仍给出 logoCdn。"""
    if not number:
        return None
    p = LOGOS / (str(number) + ".webp")
    return "/logos/x256/" + str(number) + ".webp" if p.exists() else None


def logo_cdn(number) -> str | None:
    """台标的绝对 CDN 地址（标签锁定）；锚点索引说没有这张图时为 null。

    独立于 `logo`：CI 只 sparse-checkout 了 cnrtinfos 的 `dist/`（没有 images/），
    这时 `logo` 必为 null，而 `logoCdn` 依旧可用——静态站因此不会再出现 404 台标。
    """
    if not number:
        return None
    n = str(number)
    if n not in logo_numbers() and not (LOGOS / (n + ".webp")).exists():
        return None
    return A.logo_url(PATHS, n)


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

    site_manifest = json.loads((SITE / "manifest.json").read_text(encoding="utf-8"))
    registry = {c["id"]: c for c in A.load_registry(PATHS)["channels"]}

    target = ROOT / "tmp" / ("bundle-check-" + D.isoformat()) if args.check else DIST / "bundle" / D.isoformat()
    if target.exists():
        shutil.rmtree(target)
    (target / "site").mkdir(parents=True)

    per_day = {day: {} for day in days.values()}
    src_of = {day: {} for day in days.values()}
    for day in days.values():
        ddir = SITE / "d" / day
        if not ddir.exists():
            continue
        for p in sorted(ddir.glob("*.json")):
            doc = json.loads(p.read_text(encoding="utf-8"))
            if doc.get("programmes"):
                per_day[day][doc["id"]] = doc["programmes"]
                src_of[day][doc["id"]] = doc.get("source", "")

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

    channels_out = []
    for cid in sorted(pub_ids):
        meta = registry.get(cid, {})
        days_list = []
        for day in days.values():
            if day in pub_days.get(cid, {}):
                days_list.append({"date": day, "count": pub_days[cid][day], "source": src_of[day][cid]})
        ch = {"schema": "cnepg/channel/v1", "id": cid, "number": meta.get("number"), "name": meta.get("name"),
              "aliases": meta.get("aliases", []), "mediaType": meta.get("mediaType"), "level": meta.get("level"),
              "status": meta.get("status"), "province": (meta.get("region") or {}).get("province"),
              "gb": (meta.get("region") or {}).get("gb"), "logo": logo_path(meta.get("number")),
              "logoCdn": logo_cdn(meta.get("number")),
              "frequencies": meta.get("frequencies", []), "days": days_list}
        written["site/ch/" + cid + ".json"] = jdump(ch)
        allp = [p for day in days.values() if day in pub_days.get(cid, {}) for p in per_day[day].get(cid, [])
                if not p.get("padded") or is_pub(p["padded"])]
        nw, nx = now_next(allp, as_of)
        channels_out.append({"id": cid, "number": meta.get("number"), "name": meta.get("name"),
                             "mediaType": meta.get("mediaType"), "level": meta.get("level"),
                             "province": (meta.get("region") or {}).get("province"),
                             "gb": (meta.get("region") or {}).get("gb"),
                             "logo": logo_path(meta.get("number")), "logoCdn": logo_cdn(meta.get("number")),
                             "now": nw, "next": nx})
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
    by_src_ch = {}
    for day in days.values():
        for cid in per_day[day]:
            src = src_of[day][cid]
            by_src_ch.setdefault(src, set()).add(cid)
    coverage = {"D": D.isoformat(), "window": list(days.values()), "attempted": len(registry),
                "withDataAnyFace": len(with_data), "publishable": len(pub_ids),
                "bySourceProgrammes": dict(sorted(by_source.items())),
                "bySourceChannels": {k: len(v) for k, v in sorted(by_src_ch.items())},
                "faces": {"publishableTiers": sorted(publish_tiers), "sourceTier": tier_of},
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
