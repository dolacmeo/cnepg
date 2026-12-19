#!/usr/bin/env python3
"""Release 标签体系（日期一律 yyyymmdd，Asia/Shanghai）。archive_release.py 与 build_period_release.py 共用。

  类型  标签           标签日期        覆盖范围                        保留
  日    d<yyyymmdd>    当日            当日（窗口 D-1 + D）             最近 7 个
  周    w<yyyymmdd>    该周周一        周一 … 周日                      最近 4 个
  月    m<yyyymmdd>    当月 1 日       1 日 … 月末                      最近 12 个
  年    y<yyyymmdd>    当年 1 月 1 日  1 月 1 日 … 12 月 31 日          长期
  最新  latest         —               e.xml.gz / e.xml / a.json         永不删

周标签日期必须是周一：某一周（周一 … 周日）→ w<该周一的 yyyymmdd>。
改名前的旧标签：日版 bundle-<YYYY-MM-DD> → d<yyyymmdd>；月封存 archive-<YYYY-MM> → m<yyyymm01>（归档时自动改名）。
"""
from __future__ import annotations

import re
from datetime import date, timedelta

KINDS = ("d", "w", "m", "y")
KIND_NAMES = {"d": "日版", "w": "周版", "m": "月版", "y": "年版"}
KEEP = {"d": 7, "w": 4, "m": 12, "y": None}      # 每类保留最近 N 个 Release；None = 长期保留
LATEST_TAG = "latest"
_TAG = re.compile(r"^([dwmy])(\d{8})$")
_LEGACY = {"d": re.compile(r"^bundle-(\d{4})-(\d{2})-(\d{2})$"), "m": re.compile(r"^archive-(\d{4})-(\d{2})$")}


def ymd(d: date) -> str:
    return f"{d:%Y%m%d}"


def tag_date(kind: str, d: date) -> date:
    """标签里的日期：日 = 当日，周 = 该周周一，月 = 当月 1 日，年 = 当年 1 月 1 日。"""
    if kind == "d":
        return d
    if kind == "w":
        return d - timedelta(days=d.weekday())
    if kind == "m":
        return d.replace(day=1)
    if kind == "y":
        return d.replace(month=1, day=1)
    raise ValueError(f"未知类型：{kind}")


def tag(kind: str, d: date) -> str:
    return f"{kind}{ymd(tag_date(kind, d))}"


def period_range(kind: str, d: date) -> tuple[date, date]:
    """该日期所属周期的（起，止），含两端。"""
    start = tag_date(kind, d)
    if kind == "d":
        return start, start
    if kind == "w":
        return start, start + timedelta(days=6)
    if kind == "m":
        nxt = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return start, nxt - timedelta(days=1)
    return start, start.replace(month=12, day=31)


def days_between(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def parse_tag(t: str) -> tuple[str, date] | None:
    m = _TAG.match(t or "")
    if not m:
        return None
    try:
        return m.group(1), date(int(m.group(2)[:4]), int(m.group(2)[4:6]), int(m.group(2)[6:]))
    except ValueError:
        return None


def parse_legacy(t: str) -> tuple[str, date] | None:
    """旧标签 → (类型, 标签日期)。bundle-<D> 是日版，archive-<YYYY-MM> 是月版（日期取当月 1 日）。"""
    m = _LEGACY["d"].match(t or "")
    if m:
        return "d", date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = _LEGACY["m"].match(t or "")
    if m:
        return "m", date(int(m.group(1)), int(m.group(2)), 1)
    return None


def period_asset_stem(kind: str, start: date, end: date) -> str:
    """周期资产名主体：e-<起>-<止>.xml.gz / s-<起>-<止>.tar.gz 里的 <起>-<止>。"""
    return f"{ymd(start)}-{ymd(end)}"


def plan_prune(tags: list[str], keep: dict | None = None) -> list[str]:
    """给定现有 Release 标签，返回应删除的标签（滚动清理规则，离线可测）。

    - 按类型分别保留最近 N 个（日 7、周 4、月 12），更早的删；年版与 latest 永不删。
    - 旧标签：对应的新标签已存在 → 旧的重复，删；日版旧标签若早于保留窗口也删；
      其余旧标签保留，等归档时改名（migrate_legacy）。
    - 不属于任何已知命名（如 v1.0）的标签不动。
    """
    keep = keep or KEEP
    by_kind: dict[str, list[tuple[date, str]]] = {}
    for t in tags:
        p = parse_tag(t)
        if p:
            by_kind.setdefault(p[0], []).append((p[1], t))
    delete: set[str] = set()
    kept_dates: dict[str, set[date]] = {}
    for kind, items in by_kind.items():
        items.sort(reverse=True)
        n = keep.get(kind)
        kept_dates[kind] = {d for d, _ in items[:n]} if n is not None else {d for d, _ in items}
        if n is not None:
            delete.update(t for _, t in items[n:])
    for t in tags:
        p = parse_legacy(t)
        if not p:
            continue
        kind, d = p
        new = tag(kind, d)
        if new in tags or t in delete:
            delete.add(t)
        elif kind == "d" and kept_dates.get("d") and d < min(kept_dates["d"]):
            delete.add(t)
    return sorted(delete, key=lambda t: (parse_tag(t) or parse_legacy(t) or ("", date.min)))
