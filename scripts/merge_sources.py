#!/usr/bin/env python3
"""按档合并、差异计算、版本化归档（纯函数 + 标准库；不联网、不读 site/）。

合并规则（docs/pipeline.md §3）：
  * 以「频道 × 日」为单位：per_source 中对该日有有效档的源里，priority 数字最小者为主源；
  * 主源的档全部保留，沿用现有「裁到下一档开始」规则去重叠（同起点重复时后者胜）；
  * 其余源按 priority 升序补缺：只有起点落在当前时间轴缺口里的档才会补进来，结束时间裁到
    下一档开始；补进来的档带字段 "padded": "<feed>"；
  * 同一起点多源标题不同 → priority 小者胜，并记一条冲突（不静默择一）；
  * 不插值、不造节目：补不上的缺口就留缺口。

对外接口：
  merge_channel(day, per_source, priority, channel_id="") -> (programmes, conflicts, pads)
      programmes  按 s 升序、无重叠；补进来的档带 "padded": "<feed>"
      conflicts   [{channel_id, date, start, winner_source, loser_source, winner_title, loser_title}]
      pads        [{s, e, source}]，与带 padded 的档一一对应
  primary_source(day, per_source, priority) -> str | None   该日主源（与 merge_channel 同一口径）
  compute_corrections(prev_programmes, new_programmes)
      -> {"added": [start], "removed": [start], "changed": [{start, field, was, now}]}
  bump_revision(bundle_dir, note, corrections=None, at=None) -> 新版本号（append-only，见函数注释）
  parse_priority(feeds_lines, sources_lines) -> {feed_id: priority}
  format_conflicts_tsv(conflicts) -> str   表头固定，列序见 CONFLICT_COLUMNS
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
LOWEST = 1 << 30  # 未登记优先级的源排在最后
CONFLICT_COLUMNS = ("channel_id", "date", "start", "winner_source", "loser_source", "winner_title", "loser_title")
CHECKSUMS = "checksums.json"
MANIFEST = "manifest.json"
TMP_PREFIX = ".tmp-"


# ---------- 合并 ----------

def _norm_title(t) -> str:
    return " ".join(str(t or "").split())


# 可选字段（docs/data-contract.md §5）：有则带上、无则省略，不写 null
OPTIONAL_FIELDS = ("desc", "category", "rating")


def _optional(row: dict) -> dict:
    """逐档保留源记录里的可选字段（简介 / 分类 / 分级）；空值不落盘。"""
    out = {}
    for key in OPTIONAL_FIELDS:
        val = row.get(key)
        if val is not None and val != "":
            out[key] = val
    return out


def _order(per_source, priority):
    """有数据的源按 priority 升序（数字小者先），同优先级按名字稳定排序。"""
    return sorted((s for s, rows in per_source.items() if rows), key=lambda s: (priority.get(s, LOWEST), s))


def _rows_for_day(rows, day):
    """跨零点归起始日：只取 s 落在 day 的档，按 s/e 排序。"""
    out = [p for p in rows if str(p.get("s", ""))[:10] == day]
    out.sort(key=lambda p: p["s"])  # 稳定排序：同起点重复时保持输入顺序（后者胜，与现有规则一致）
    return out


def _clean(rows):
    """单源去重叠（沿用 build_unified 的规则）：前一档裁到下一档开始；e <= s 的丢弃（同起点重复时后者胜）。"""
    out = []
    for i, r in enumerate(rows):
        r = dict(r)
        if i + 1 < len(rows) and rows[i + 1]["s"] < r["e"]:
            r["e"] = rows[i + 1]["s"]
        if r["e"] > r["s"]:
            out.append(r)
    return out


def primary_source(day, per_source, priority, fill_only=None):
    """该日主源：按 priority 升序第一个在该日有有效档（清洗后 e > s）的非 fill_only 源；都没有返回 None。"""
    fill_only = set(fill_only or ())
    for src in _order(per_source, priority):
        if src not in fill_only and _clean(_rows_for_day(per_source[src], day)):
            return src
    return None


def merge_channel(day, per_source, priority, channel_id="", fill_only=None):
    """按时间轴逐档合并一个频道一天的节目。per_source: {source: [{s, e, title, ...}]}（可含其他日期）。

    fill_only：只补位、不作主源的源（规则 merge.fill_only，如社区源）。先由非 fill_only 的源决定主源并相互补位，
    fill_only 的源最后只补剩余缺口；该日没有任何非 fill_only 源提供有效档时，fill_only 的源也不补（不单独成日）。
    """
    fill_only = set(fill_only or ())
    merged: list[dict] = []
    starts: list[str] = []
    pads: list[dict] = []
    conflicts: list[dict] = []
    titles: dict[tuple[str, str], object] = {}
    primary = None
    order = _order(per_source, priority)
    cleaned = {src: _clean(_rows_for_day(per_source[src], day)) for src in order}
    for src in order:
        for r in cleaned[src]:
            titles[(src, r["s"])] = r.get("title", "")
    for phase in (0, 1):  # 第一遍：非 fill_only 的源；第二遍：fill_only 的源只补剩余缺口
        for src in order:
            if (src in fill_only) != (phase == 1):
                continue
            rows = cleaned[src]
            if primary is None:
                if src in fill_only or not rows:
                    continue
                primary = src
                merged = [{"s": r["s"], "e": r["e"], "title": r.get("title", ""), **_optional(r)} for r in rows]
                starts = [r["s"] for r in merged]
                continue
            for r in rows:
                s = r["s"]
                i = bisect_right(starts, s) - 1
                if i >= 0 and merged[i]["e"] > s:
                    continue  # 起点已被更高优先源的档覆盖：不补、不改起点
                j = i + 1
                e = r["e"]
                if j < len(merged) and merged[j]["s"] < e:
                    e = merged[j]["s"]  # 裁到下一档开始
                if e <= s:
                    continue
                merged.insert(j, {"s": s, "e": e, "title": r.get("title", ""), "padded": src, **_optional(r)})
                starts.insert(j, s)
                pads.append({"s": s, "e": e, "source": src})
    for r in merged:
        winner = r.get("padded", primary)
        for src in _order(per_source, priority):
            if src == winner:
                continue
            loser_title = titles.get((src, r["s"]))
            if loser_title is not None and _norm_title(loser_title) != _norm_title(r["title"]):
                conflicts.append({"channel_id": channel_id, "date": day, "start": r["s"],
                                  "winner_source": winner, "loser_source": src,
                                  "winner_title": r["title"], "loser_title": loser_title})
    return merged, conflicts, pads


def format_conflicts_tsv(conflicts) -> str:
    """固定表头；单元格内的 tab/换行替换为空格，保证一行一条。"""
    def cell(v) -> str:
        return re.sub(r"[\t\r\n]+", " ", "" if v is None else str(v))
    lines = ["\t".join(CONFLICT_COLUMNS)]
    lines.extend("\t".join(cell(c.get(k)) for k in CONFLICT_COLUMNS) for c in conflicts)
    return "\n".join(lines) + "\n"


# ---------- 优先级登记 ----------

def _tsv_tables(lines):
    """找表头（去掉行首 # 后同时含 feed_id 与 priority 的行），之后每个非 # 行按 tab 切分。"""
    header = None
    for line in lines:
        if not line.strip():
            continue
        cells = line.rstrip("\r\n").split("\t")
        is_comment = line.lstrip().startswith("#")
        if is_comment:
            cells[0] = cells[0].lstrip("#").strip()
        if "feed_id" in cells and "priority" in cells:
            header = [c.strip() for c in cells]
            continue
        if header is not None and not is_comment:
            yield header, cells


def parse_priority(feeds_lines, sources_lines):
    """sources.tsv 的 priority 列打底，rules/upstream-feeds.tsv 的 priority 列覆盖；缺列/非数字的行跳过。"""
    out = {}
    for lines in (sources_lines, feeds_lines):
        for header, cells in _tsv_tables(lines):
            fi, pi = header.index("feed_id"), header.index("priority")
            if len(cells) <= max(fi, pi):
                continue
            feed, pri = cells[fi].strip(), cells[pi].strip()
            try:
                if feed:
                    out[feed] = int(pri)
            except ValueError:
                continue
    return out


# ---------- 修正与版本化归档 ----------

def compute_corrections(prev_programmes, new_programmes):
    """按 start 对齐两版节目单：added / removed 为 start 列表；changed 逐字段记录 was/now（缺字段记 None）。"""
    prev = {p["s"]: p for p in prev_programmes}
    new = {p["s"]: p for p in new_programmes}
    changed = []
    for s in sorted(prev.keys() & new.keys()):
        a, b = prev[s], new[s]
        for field in sorted(set(a) | set(b)):
            if field != "s" and a.get(field) != b.get(field):
                changed.append({"start": s, "field": field, "was": a.get(field), "now": b.get(field)})
    return {"added": sorted(new.keys() - prev.keys()),
            "removed": sorted(prev.keys() - new.keys()),
            "changed": changed}


def _jdump(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _write_bytes(path: Path, data: bytes) -> None:
    """临时文件 + 原子替换，只用于 manifest.json / checksums.json 这两个索引文件。"""
    tmp = path.with_name(TMP_PREFIX + path.name)
    tmp.write_bytes(data)
    os.replace(tmp, path)


def recompute_checksums(bundle_dir) -> dict:
    """重算 checksums.json：bundle 内除 checksums.json 自身外全部文件的 sha256 / bytes。"""
    bundle_dir = Path(bundle_dir)
    files = {}
    for p in sorted(bundle_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(bundle_dir).as_posix()
        if rel == CHECKSUMS or p.name.startswith(TMP_PREFIX):
            continue
        data = p.read_bytes()
        files[rel] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    manifest = json.loads((bundle_dir / MANIFEST).read_bytes())
    _write_bytes(bundle_dir / CHECKSUMS, _jdump({"schema": "cnepg/checksums/v1", "D": manifest.get("D"), "files": files}))
    return files


def bump_revision(bundle_dir, note, corrections=None, at=None) -> int:
    """给已归档 bundle 追加一个版本（append-only），返回新版本号 n+1。

    只新增、不覆盖：
      corrections-v<n+1>.json   本次修正日志（独占创建；文件已存在则抛 FileExistsError，什么都不改）
      manifest-v<n>.json        被替换前的 manifest 原样快照（仅在不存在时创建，历史可回滚）
    只改写两个索引文件：
      manifest.json             revisions 列表追加 {"version": n+1, "at", "note"}
      checksums.json            重算
    manifest.files 改为「载荷文件」统计：bundle 内除 manifest.json / checksums.json 外的全部文件。
    """
    bundle_dir = Path(bundle_dir)
    manifest_path = bundle_dir / MANIFEST
    old_manifest = manifest_path.read_bytes()
    manifest = json.loads(old_manifest)
    revisions = list(manifest.get("revisions") or [])
    last = max((int(r.get("version", 0)) for r in revisions), default=0)
    version = last + 1
    at = at or datetime.now(TZ).isoformat(timespec="seconds")

    corr_path = bundle_dir / f"corrections-v{version}.json"
    with corr_path.open("xb") as fh:  # 最先做且独占创建：已存在即失败，此时尚未改动任何文件
        fh.write(_jdump([] if corrections is None else corrections))
    if last >= 1:
        snap = bundle_dir / f"manifest-v{last}.json"
        if not snap.exists():
            with snap.open("xb") as fh:
                fh.write(old_manifest)

    payload = [p for p in bundle_dir.rglob("*")
               if p.is_file() and p.name not in (MANIFEST, CHECKSUMS) and not p.name.startswith(TMP_PREFIX)]
    manifest["revisions"] = revisions + [{"version": version, "at": at, "note": note}]
    manifest["files"] = {"count": len(payload), "bytes": sum(p.stat().st_size for p in payload)}
    _write_bytes(manifest_path, _jdump(manifest))
    recompute_checksums(bundle_dir)
    return version


if __name__ == "__main__":
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == "bump":
        print(bump_revision(sys.argv[2], "manual bump"))
    else:
        print(__doc__)
