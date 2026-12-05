#!/usr/bin/env python3
"""CTS 華視官方節目表 adapter（规则 rules/rules/cts-tw.yaml，adapter: cts；由 scripts/exec_rules.py 调用）。

取 https://www.cts.com.tw/schedule 的 SSR 页面，解码内嵌 Nuxt payload（scripts/adapters/nuxt_payload.py）里的「週報」：
4 周 × {channel, timeRange（播出日 05:00 → 次日 05:00，写作 29:00）, dates: [{date, weekday, programs}]}，
每档 {title, episode, description, startTime, endTime, rating, isLive, isOffAir}；startTime / endTime 为相对播出日的 HH:MM，
小时可到 29（次日凌晨 5 点），这里直接算成绝对时间（+08:00），跨零点的档归它实际开始的日期；isOffAir 的档不取。
标题 = title + 空格 + episode（如「阿叔 第44集」），简介进 desc。

页面 SSR 只带華視主頻（channel id A）；新聞資訊台 / 教育體育文化台 靠客户端切换频道后另发请求，接口在懒加载 chunk 内未定位。
handler 契约：run(ctx: exec_rules.AdapterContext) -> {channel_id: [{s, e, title, desc?}]}
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nuxt_payload as N  # noqa: E402

URL = "https://www.cts.com.tw/schedule"
TZ = timezone(timedelta(hours=8))


def clock(day: date, hhmm: str) -> datetime | None:
    """播出日 day 的 HH:MM（小时可 ≥24，表示次日）。"""
    try:
        h, m = str(hhmm).strip().split(":")
        h, m = int(h), int(m)
    except (ValueError, AttributeError):
        return None
    if not (0 <= m < 60):
        return None
    return datetime(day.year, day.month, day.day, tzinfo=TZ) + timedelta(hours=h, minutes=m)


def parse_payload(root) -> dict[str, list[dict]]:
    """Nuxt payload 根对象 → {channel_id（上游键）: [{s, e, title, desc?}]}（未做规范频道映射）。"""
    out: dict[str, list[dict]] = {}
    data = root.get("data") if isinstance(root, dict) else None
    if not isinstance(data, dict):
        return out
    for entry in data.values():
        if not isinstance(entry, dict) or "週報" not in str(entry.get("message") or ""):
            continue
        for week in ((entry.get("data") or {}).get("weeks") or []):
            channel = week.get("channel") or {}
            key = str(channel.get("id") or channel.get("name") or "").strip()
            if not key:
                continue
            for day in week.get("dates") or []:
                try:
                    d = date.fromisoformat(str(day.get("date")))
                except (TypeError, ValueError):
                    continue
                for p in day.get("programs") or []:
                    if p.get("isOffAir"):
                        continue
                    s, e = clock(d, p.get("startTime", "")), clock(d, p.get("endTime", ""))
                    title = " ".join(str(x).strip() for x in (p.get("title"), p.get("episode")) if x and str(x).strip())
                    if not (s and e and title):
                        continue
                    prog = {"s": s.isoformat(), "e": e.isoformat(), "title": title}
                    if p.get("description"):
                        prog["desc"] = str(p["description"]).strip()
                    out.setdefault(key, []).append(prog)
    for progs in out.values():
        progs.sort(key=lambda x: x["s"])
    return out


def run(ctx) -> dict:
    text = ctx.get(URL)
    if text is None:
        return {}
    try:
        by_key = parse_payload(N.parse(text))
    except ValueError as exc:
        ctx.stats["errors"].append(f"{URL}: {exc}")
        return {}
    out: dict[str, list[dict]] = {}
    for key, progs in by_key.items():
        cid = ctx.channel_id(key)
        if cid:
            out[cid] = progs
    return out
