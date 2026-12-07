#!/usr/bin/env python3
"""周 / 月 / 年版 Release 生成（标签体系见 scripts/release_tags.py；在 Actions 中运行，用 GITHUB_TOKEN 读日版 Release）。

  python scripts/build_period_release.py --kind week|month|year [--date yyyymmdd] [--out DIR] [--releases-dir DIR] [--dry-run] [--skip-validate]

  --date 省略时：week = 刚结束的一周（北京时间昨天所在周）、month = 上个月、year = 去年；给了则为周期内任一天，标签日期自动规整
            （周 → 周一，月 → 1 日，年 → 1 月 1 日）。
  数据来源：周期内每个日期 X 取「覆盖 X 的最新日版」——优先 d<X+1>（窗口 X、X+1），其次 d<X>；两者都没有 → 缺日，照常生成并在 manifest 标注。
  周、月：e-<起>-<止>.xml.gz（按日期、频道、开始时间合并；同频道同日以后发布的日版为准；validate_xmltv.py --dtd 校验）
          + s-<起>-<止>.tar.gz（c/、a.json、s.json 取最新日；d/<date>/ 按日期去重、同日以后发布的日版为准）
          + server-data-<起>-<止>.tar.gz（内部布局：把各日版的 server-data-<yyyymmdd>.tar.gz 并入一个包，顶层目录各为 <D>/，
            解压到同一父目录后 CNEPG_BUNDLE_DIRS 指向父目录即可一次载入历史；E-4）
          + coverage/manifest/checksums.json
  年：    e-<起>-<止>.xml.gz + index.json（该年 12 个月版 Release 的标签、资产名与 sha256）+ checksums.json；不打包全年明细。
  --releases-dir DIR：离线模式——日版资产从 DIR/d<yyyymmdd>/（或 bundle-<YYYY-MM-DD>/）目录读取，不上传（冒烟 / 单测用）。
  --dry-run：正常下载、合并、校验，只不上传。
退出码：0 成功；2 参数错误或一个日版都没有；1 校验 / 请求失败。
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import urllib.error
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_tags import KIND_NAMES, days_between, period_asset_stem, period_range, tag  # noqa: E402
from archive_release import (download_asset, list_releases, prune_releases, sync_assets, upsert_release,  # noqa: E402
                             upload_asset)

TZ = timezone(timedelta(hours=8))
KIND_ALIASES = {"week": "w", "month": "m", "year": "y"}
XML_HEAD = '<?xml version="1.0" encoding="UTF-8"?>\n'


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def gz(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, filename="") as fh:
        fh.write(data)
    return buf.getvalue()


def normalize_kind(kind: str) -> str:
    k = KIND_ALIASES.get(kind, kind)
    if k not in ("w", "m", "y"):
        raise ValueError(f"--kind 只能是 week | month | year，收到 {kind}")
    return k


def default_date(kind: str, now: datetime | None = None) -> date:
    """定时触发的默认周期：周一 00:10 → 刚结束的一周；1 日 00:20 → 上个月；1 月 1 日 00:30 → 去年。"""
    now = now or datetime.now(TZ)
    today = now.date()
    if kind == "w":
        return today - timedelta(days=1)
    if kind == "m":
        return (today.replace(day=1) - timedelta(days=1))
    return today.replace(year=today.year - 1, month=1, day=1)


def select_source(day: date, available: dict[date, str]) -> str | None:
    """覆盖 day 的最新日版标签：优先 d<day+1>（窗口 day、day+1），其次 d<day>。没有 → None（缺日）。"""
    for cand in (day + timedelta(days=1), day):
        if cand in available:
            return available[cand]
    return None


def select_day_programmes(xml_bytes: bytes, day: date):
    """从一份日版 XMLTV 里取出开始日期 == day 的节目与频道元素。返回 ({cid: 频道元素序列化}, {cid: [(start, 节目序列化)]}, 根属性)。"""
    root = ET.fromstring(xml_bytes)
    ds = f"{day:%Y%m%d}"
    chans = {}
    for ch in root.findall("channel"):
        cid = ch.get("id")
        if cid:
            chans[cid] = ET.tostring(ch, encoding="unicode")
    progs: dict[str, list[tuple[str, str]]] = {}
    for p in root.findall("programme"):
        if (p.get("start") or "")[:8] == ds:
            progs.setdefault(p.get("channel"), []).append((p.get("start"), ET.tostring(p, encoding="unicode")))
    return chans, progs, dict(root.attrib)


def merge_xmltv(days: list[date], pick, out: Path) -> dict:
    """合并周期内各日节目为一份 XMLTV（gzip）。pick(day) 返回 (来源标签, XML 字节) 或 None（缺日）。

    同频道同一天以最新日版为准（整日取自同一份日版，不逐条混合）；按「日期 → 频道 → 开始时间」排列；
    同一频道若与前一条跨日重叠（开始时间早于前一条结束），丢弃后开始的一条并计数，保证单调不重叠。"""
    chans: dict[str, str] = {}
    body = io.BytesIO()
    last_stop: dict[str, str] = {}
    stats = {"programmes": 0, "channels": 0, "overlapsDropped": 0, "daysUsed": [], "missingDays": []}
    used = {}
    referenced: set[str] = set()
    for day in days:
        got = pick(day)
        if not got:
            stats["missingDays"].append(day.isoformat())
            continue
        stats["daysUsed"].append(day.isoformat())
        used[day.isoformat()] = got[0]
        c2, p2, root_attrs = select_day_programmes(got[1], day)
        chans.update(c2)
        for cid in sorted(p2):
            for start, xml in sorted(p2[cid]):
                prev = last_stop.get(cid)
                if prev is not None and start < prev:      # 同频道跨日重叠：保留先开始的一条
                    stats["overlapsDropped"] += 1
                    continue
                stop = xml.split('stop="', 1)[1].split('"', 1)[0] if 'stop="' in xml else start
                last_stop[cid] = max(stop, prev) if prev else stop
                body.write(xml.encode("utf-8"))
                body.write(b"\n")
                referenced.add(cid)
                stats["programmes"] += 1
    with open(out, "wb") as fh:
        with gzip.GzipFile(fileobj=fh, mode="wb", mtime=0, filename="") as gzfh:
            gzfh.write(XML_HEAD.encode())
            attrs = " ".join(f'{k}="{v}"' for k, v in sorted(root_attrs.items()))
            gzfh.write(f"<tv {attrs}>\n".encode("utf-8"))
            for cid in sorted(chans):
                if cid in referenced:
                    gzfh.write(chans[cid].rstrip().encode("utf-8"))
                    gzfh.write(b"\n")
            gzfh.write(body.getvalue())
            gzfh.write(b"</tv>\n")
    stats["channels"] = len(referenced)
    stats["sources"] = used
    return stats


def merge_site(days: list[date], pick, out: Path) -> dict:
    """合并各日 site tar（对外布局：c/、d/<YYYY-MM-DD>/、a.json、s.json）：d/<date>/ 按日期取自覆盖该日的最新日版，c/、a.json、s.json 取最新日。"""
    stats = {"daysUsed": [], "files": 0}
    latest_tar = None
    with tarfile.open(out, "w:gz", compresslevel=9) as tf:
        def add(name: str, data: bytes):
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mtime = 0
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            tf.addfile(ti, io.BytesIO(data))
            stats["files"] += 1

        for day in days:
            got = pick(day)
            if not got:
                continue
            stats["daysUsed"].append(day.isoformat())
            latest_tar = got[1]
            prefix = f"d/{day.isoformat()}/"      # 对外布局 d/<YYYY-MM-DD>/<id>.json
            with tarfile.open(got[1], "r:gz") as src:
                for m in src.getmembers():
                    if m.isfile() and m.name.startswith(prefix):
                        add(m.name, src.extractfile(m).read())
        if latest_tar is not None:
            with tarfile.open(latest_tar, "r:gz") as src:
                for m in src.getmembers():
                    if m.isfile() and (m.name.startswith("c/") or m.name in ("a.json", "s.json")):
                        add(m.name, src.extractfile(m).read())
    return stats


def merge_internal(days: list[date], pick, out: Path) -> dict:
    """周期内部布局包：把各日版的 server-data-<yyyymmdd>.tar.gz 并入一个包，顶层目录各为 <D>/。

    pick(day) 返回 (来源标签, 内部布局 tar 路径) 或 None（缺日 / 该日版没有内部布局包）。
    同一路径在多份日版里重复时（窗口 D-1 + D 会让相邻两天都带同一份分片），后发布的日版覆盖先生成的——
    与 e-*.xml.gz 的合并口径一致；合并后每个路径只出现一次。
    解压到同一父目录后，服务端 CNEPG_BUNDLE_DIRS 指向该父目录即按 <D>/ 目录发现 bundle，逐日入库（冷启动与迁移用）。
    """
    stats = {"daysUsed": [], "bundles": 0, "files": 0, "bytes": 0, "skipped": [], "releases": []}
    chosen: dict[str, tuple[str, Path]] = {}
    tags: set[str] = set()
    for day in days:
        got = pick(day)
        if not got:
            stats["skipped"].append(day.isoformat())
            continue
        tag, path = got
        tags.add(tag)
        stats["daysUsed"].append(day.isoformat())
        with tarfile.open(path, "r:gz") as src:
            for m in src.getmembers():
                if m.isfile():
                    chosen[m.name] = (tag, path)          # 后发布的日版覆盖同路径旧条目
    # 每个日版只打开一次，并把成员表缓存成 dict（大月 3 万+ 成员时不会退化成线性扫描）
    handles: dict[str, tuple[tarfile.TarFile, dict[str, tarfile.TarInfo]]] = {}
    try:
        with tarfile.open(out, "w:gz", compresslevel=9) as dst:
            for name in sorted(chosen):
                tag, path = chosen[name]
                entry = handles.get(tag)
                if entry is None:
                    tf = tarfile.open(path, "r:gz")
                    entry = (tf, {m.name: m for m in tf.getmembers()})
                    handles[tag] = entry
                tf, members = entry
                member = members.get(name)
                if member is None:
                    continue
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                data = fh.read()
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                ti.mtime = 0
                ti.uid = ti.gid = 0
                ti.uname = ti.gname = ""
                dst.addfile(ti, io.BytesIO(data))
                stats["files"] += 1
                stats["bytes"] += len(data)
    finally:
        for tf, _members in handles.values():
            tf.close()
    stats["bundles"] = len(tags)
    stats["releases"] = sorted(tags)
    return stats


def write_checksums(out: Path, names: list[str], extra: dict) -> None:
    files = {}
    for n in names:
        data = (out / n).read_bytes()
        files[n] = {"bytes": len(data), "sha256": sha256(data)}
    (out / "checksums.json").write_text(json.dumps({"algorithm": "sha256", **extra, "files": files}, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
                                        encoding="utf-8")


class DailySources:
    """日版资产来源。线上：Release 列表（按标签建立索引，资产按需下载到 cache）。离线：--releases-dir 下的目录。"""

    def __init__(self, releases_dir: Path | None, token: str | None, cache: Path):
        self.token, self.cache, self.releases_dir = token, cache, releases_dir
        self.index: dict[date, dict] = {}       # day → {"tag", "assets": {name: path|asset}}
        if releases_dir is None:
            for r in list_releases(token):
                t = r["tag_name"]
                p = _parse_daily_tag(t)
                if p and (p not in self.index or t.startswith("d")):      # 同日新旧标签并存时优先新标签 d<…>
                    self.index[p] = {"tag": t, "assets": {a["name"]: a for a in r.get("assets", [])}}
        else:
            for d in sorted(releases_dir.iterdir()):
                p = _parse_daily_tag(d.name)
                if p and d.is_dir():
                    self.index[p] = {"tag": d.name, "assets": {f.name: f for f in d.iterdir() if f.is_file()}}

    def available(self) -> dict[date, str]:
        return {day: v["tag"] for day, v in self.index.items()}

    def fetch(self, tag: str, name: str, required: bool = True) -> Path | None:
        entry = next((v for v in self.index.values() if v["tag"] == tag), None)
        if not entry or name not in entry["assets"]:
            if required:
                raise FileNotFoundError(f"日版 {tag} 缺资产 {name}")
            return None
        target = self.cache / tag / name
        if target.exists():
            return target
        if self.releases_dir is not None:
            return entry["assets"][name]
        return download_asset(entry["assets"][name], self.token, target)


def _parse_daily_tag(t: str):
    from release_tags import parse_legacy, parse_tag
    p = parse_tag(t)
    if p and p[0] == "d":
        return p[1]
    p = parse_legacy(t)
    return p[1] if p and p[0] == "d" else None


def build_year_index(year: int, releases: list[dict], token: str, cache: Path) -> dict:
    """年版 index.json：该年 12 个月版 Release 的标签、资产名与 sha256（优先用 GitHub 的 digest，没有则下载计算）。"""
    months = []
    by_tag = {r["tag_name"]: r for r in releases}
    for m in range(1, 13):
        t = tag("m", date(year, m, 1))
        r = by_tag.get(t)
        entry = {"month": m, "tag": t, "url": f"https://github.com/{os.environ.get('CNEPG_REPO', 'dolacmeo/cnepg')}/releases/tag/{t}", "assets": [], "missing": r is None}
        for a in (r or {}).get("assets", []):
            digest = (a.get("digest") or "").removeprefix("sha256:")
            if not digest:
                digest = sha256(download_asset(a, token, cache / t / a["name"]).read_bytes())
            entry["assets"].append({"name": a["name"], "bytes": a.get("size"), "sha256": digest})
        months.append(entry)
    return {"schema": "cnepg/period-index/v1", "year": year, "months": months,
            "note": "年版只含合并节目单 e-<起>-<止>.xml.gz；逐月明细（s-*.tar.gz）见各月版 Release。"}


def main() -> int:
    ap = argparse.ArgumentParser(description="生成周 / 月 / 年版 Release")
    ap.add_argument("--kind", required=True, help="week | month | year")
    ap.add_argument("--date", help="周期内任一天 yyyymmdd；省略 = 刚结束的周期")
    ap.add_argument("--out", help="输出目录，默认 tmp/period-<标签>")
    ap.add_argument("--releases-dir", help="离线模式：日版资产目录 DIR/d<yyyymmdd>/")
    ap.add_argument("--dry-run", action="store_true", help="合并与校验照做，不上传")
    ap.add_argument("--skip-validate", action="store_true")
    ap.add_argument("--prune", action="store_true", help="上传后执行滚动清理（日 7 / 周 4 / 月 12）")
    args = ap.parse_args()
    try:
        kind = normalize_kind(args.kind)
    except ValueError as exc:
        print(str(exc))
        return 2
    if args.date:
        try:
            d0 = datetime.strptime(args.date, "%Y%m%d").date()
        except ValueError:
            print(f"--date 须为 yyyymmdd：{args.date}")
            return 2
    else:
        d0 = default_date(kind)
    start, end = period_range(kind, d0)
    days = list(days_between(start, end))
    label = tag(kind, d0)
    stem = period_asset_stem(kind, start, end)
    out = Path(args.out).resolve() if args.out else ROOT / "tmp" / f"period-{label}"
    if out.exists():
        import shutil
        shutil.rmtree(out, ignore_errors=True)
    cache = out / "cache"
    out.mkdir(parents=True, exist_ok=True)
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if args.releases_dir is None and not token:
        print("没有 GITHUB_TOKEN：线上模式需要它读取日版 Release（离线请用 --releases-dir）")
        return 2
    print(json.dumps({"kind": kind, "tag": label, "start": start.isoformat(), "end": end.isoformat(), "days": len(days), "out": str(out)}, ensure_ascii=False))
    try:
        sources = DailySources(Path(args.releases_dir).resolve() if args.releases_dir else None, token, cache)
    except urllib.error.HTTPError as exc:
        print(f"读取 Release 列表失败：{exc}")
        return 1
    available = sources.available()
    plan = {day: select_source(day, available) for day in days}
    missing = [day.isoformat() for day, src in plan.items() if src is None]
    used_tags = sorted({src for src in plan.values() if src})
    if not used_tags:
        print(f"周期 {start}…{end} 内没有任何日版 Release（需要 d<yyyymmdd>），无法生成")
        return 2

    def pick_xml(day: date):
        src = plan.get(day)
        return (src, gzip.decompress(sources.fetch(src, "e.xml.gz").read_bytes())) if src else None

    assets: list[Path] = []
    xml_name = f"e-{stem}.xml.gz"
    xml_path = out / xml_name
    stats = merge_xmltv(days, pick_xml, xml_path)
    assets.append(xml_path)
    site_stats = None
    internal_stats = None
    if kind in ("w", "m"):
        def pick_site(day: date):
            src = plan.get(day)
            if not src:
                return None
            names = [n for n in sources.index[_parse_daily_tag(src)]["assets"] if n.startswith("site-") and n.endswith(".tar.gz")]
            return (src, sources.fetch(src, names[0])) if names else None
        site_name = f"s-{stem}.tar.gz"
        site_stats = merge_site(days, pick_site, out / site_name)
        assets.append(out / site_name)

        # 内部布局包（E-4）：把各日版的 server-data-<yyyymmdd>.tar.gz 并入一个包，顶层目录各为 <D>/；
        # 服务端解压到同一父目录后按目录发现并逐日入库，用于冷启动与迁移。
        def pick_internal(day: date):
            src = plan.get(day)
            if not src:
                return None
            compact = _parse_daily_tag(src).strftime("%Y%m%d")
            path = sources.fetch(src, f"server-data-{compact}.tar.gz", required=False)
            return (src, path) if path else None
        internal_name = f"server-data-{stem}.tar.gz"
        internal_stats = merge_internal(days, pick_internal, out / internal_name)
        if internal_stats["bundles"]:
            internal_stats["asset"] = internal_name
            assets.append(out / internal_name)
        else:
            internal_stats["asset"] = None
            internal_stats["note"] = "周期内日版都没有 server-data-<yyyymmdd>.tar.gz（旧日版），未生成内部布局包"
            (out / internal_name).unlink(missing_ok=True)
    # coverage / manifest：取最新可用日版的 coverage.json，附逐日覆盖
    latest_src = max((s for s in plan.values() if s), key=lambda t: _parse_daily_tag(t))
    coverage = json.loads(sources.fetch(latest_src, "coverage.json").read_bytes())
    by_day = {}
    for day, src in plan.items():
        if src:
            c = json.loads(sources.fetch(src, "coverage.json").read_bytes())
            by_day[day.isoformat()] = {k: c.get(k) for k in ("attempted", "withDataAnyFace", "publishable")} | {"release": src}
    coverage["period"] = {"kind": kind, "tag": label, "start": start.isoformat(), "end": end.isoformat(), "days": len(days),
                         "daysUsed": len(stats["daysUsed"]), "missingDays": missing}
    coverage["byDay"] = by_day
    (out / "coverage.json").write_text(json.dumps(coverage, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    assets.append(out / "coverage.json")
    sources_union = []
    for t in used_tags:
        man = json.loads(sources.fetch(t, "manifest.json").read_bytes())
        sources_union += [s for s in man.get("sources", []) if s not in sources_union]
    manifest = {"schema": "cnepg/period/v1", "kind": kind, "tag": label, "start": start.isoformat(), "end": end.isoformat(),
                "generatedAt": datetime.now(TZ).isoformat(timespec="seconds"), "timezone": "Asia/Shanghai",
                "days": {day.isoformat(): src for day, src in plan.items()}, "missingDays": missing, "complete": not missing,
                "dailyReleases": used_tags, "sources": sorted(sources_union),
                "merge": {"rule": "每个日期取覆盖它的最新日版（优先 d<次日>）；同频道同日整日取自同一份日版；按日期→频道→开始时间排列",
                          "programmes": stats["programmes"], "channels": stats["channels"], "overlapsDropped": stats["overlapsDropped"]},
                "site": site_stats, "serverData": internal_stats}
    if kind == "y" and args.releases_dir is None:
        index = build_year_index(start.year, list_releases(token), token, cache)
        (out / "index.json").write_text(json.dumps(index, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8")
        assets.append(out / "index.json")
        manifest["monthReleases"] = [m["tag"] for m in index["months"] if not m["missing"]]
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    assets.append(out / "manifest.json")
    write_checksums(out, [a.name for a in assets], {"tag": label, "kind": kind})
    assets.append(out / "checksums.json")

    validation = "skipped"
    if not args.skip_validate:
        sys.path.insert(0, str(ROOT / "scripts"))
        from validate_xmltv import dtd_errors, load_dtd, read_xml, validate
        msgs = validate(xml_path)
        if not msgs[0].startswith("OK"):
            print(f"合并结果结构校验失败：{msgs[:10]}")
            return 1
        dtd, warn = load_dtd()
        if dtd is None:
            validation = f"structure OK ({msgs[0]}); DTD skipped: {warn}"
        else:
            errs = dtd_errors(read_xml(xml_path), dtd)
            if errs:
                print(f"合并结果 DTD 校验失败 {len(errs)} 处：{errs[:10]}")
                return 1
            validation = f"structure OK ({msgs[0]}); DTD OK"
    summary = {"tag": label, "kind": kind, "start": start.isoformat(), "end": end.isoformat(), "out": str(out),
               "assets": [{"name": a.name, "bytes": a.stat().st_size} for a in assets], "daysUsed": len(stats["daysUsed"]),
               "missingDays": missing, "programmes": stats["programmes"], "channels": stats["channels"],
               "overlapsDropped": stats["overlapsDropped"], "validation": validation}
    if not token or args.dry_run or args.releases_dir is not None:
        print(json.dumps({"dry_run": True, **summary}, ensure_ascii=False, indent=1))
        return 0
    name = f"EPG {KIND_NAMES[kind]} {start:%Y-%m-%d} – {end:%Y-%m-%d}"
    body = (f"cnepg EPG {KIND_NAMES[kind]} `{label}`：{start} 至 {end}\n\n"
            f"- 节目 {stats['programmes']:,} 档 / 频道 {stats['channels']:,}，由 {len(stats['daysUsed'])} 个日版合并（{', '.join(used_tags)}）\n"
            f"- 缺失日期：{', '.join(missing) if missing else '无（完整）'}\n"
            f"- 合并规则：{manifest['merge']['rule']}；跨日重叠丢弃 {stats['overlapsDropped']} 档\n"
            f"- 资产：{', '.join(a.name for a in assets)}\n\n节目单与台标版权归原权利人，见仓库 DISCLAIMER.md")
    rel = upsert_release(label, token, name, body)
    removed = sync_assets(rel, {a.name for a in assets}, token)
    for a in assets:
        upload_asset(rel, a, token)
    pruned = prune_releases(list_releases(token), token) if args.prune else []
    print(json.dumps({"ok": True, **summary, "release": rel["html_url"], "staleAssetsRemoved": removed, "pruned": pruned}, ensure_ascii=False))
    return 0



if __name__ == "__main__":
    raise SystemExit(main())
