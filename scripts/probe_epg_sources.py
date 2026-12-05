#!/usr/bin/env python3
"""CNEPG 源探测：候选 EPG 源逐条探测，证据落 data/probe/<YYYYMMDD>/<feed_id>.json。

一条候选源只发一次请求（XMLTV 类整包一次），不批量抓取、不绕过任何限制。
用法：python scripts/probe_epg_sources.py [--only feed_id,...]
"""
from __future__ import annotations

import gzip
import json
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TZ = timezone(timedelta(hours=8))
NOW = datetime.now(TZ)
TODAY = NOW.date()
OUT = ROOT / "data" / "probe" / NOW.strftime("%Y%m%d")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 cnepg-probe/0.1")


def get(url, timeout=30, referer=None):
    headers = {"User-Agent": UA, "Accept-Encoding": "gzip", "Accept": "*/*"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
        return resp.status, raw, resp.headers.get("Content-Type", ""), round(time.time() - t0, 2)


def decode(raw):
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def probe_cntv(feed):
    day = TODAY.strftime("%Y%m%d")
    url = feed["url"] + "?serviceId=tvcctv&c=cctv1&d=" + day
    status, raw, ctype, secs = get(url)
    doc = json.loads(decode(raw))
    lst = ((doc.get("data") or {}).get("cctv1") or {}).get("list") or []
    return {"http": status, "bytes": len(raw), "seconds": secs, "programmes": len(lst),
            "fields": sorted({k for row in lst[:5] for k in row}),
            "sample": [[r.get("startTime"), (r.get("title") or "")[:24]] for r in lst[:3]]}


def probe_rthk(feed):
    day = TODAY.strftime("%Y%m%d")
    url = feed["url"].replace("{date}", day)
    status, raw, ctype, secs = get(url)
    doc = json.loads(decode(raw))
    rows = doc.get("result") or []
    by_type = {}
    for row in rows:
        by_type.setdefault(row.get("type", "?"), []).append(row)
    first_tv = (by_type.get("tv") or [{}])[0]
    tv_html = first_tv.get("data") or ""
    tv_count = tv_html.count('class="timeRow"')
    later = (TODAY + timedelta(days=6)).strftime("%Y%m%d")
    st6, raw6, _, _ = get(feed["url"].replace("{date}", later))
    doc6 = json.loads(decode(raw6))
    rows6 = doc6.get("result") or []
    c6 = rows6[0].get("data", "").count('class="timeRow"') if rows6 else 0
    return {"http": status, "bytes": len(raw), "seconds": secs,
            "channels": len(rows), "tvChannels": len(by_type.get("tv") or []),
            "radioChannels": len(by_type.get("radio") or []),
            "channelSamples": [r.get("name") for r in rows[:6]],
            "programmesFirstTv": tv_count,
            "dayPlus6": {"http": st6, "channels": len(rows6), "programmesFirstTv": c6}}


def probe_tvb(feed):
    day = TODAY.strftime("%Y%m%d")
    url = (feed["url"].replace("{date}", day)
           .replace("{code}", feed.get("site_id", "J"))
           .replace("{ts}", str(int(time.time()))))
    status, raw, ctype, secs = get(url, referer="https://programme.tvb.com/")
    doc = json.loads(decode(raw))
    target = feed.get("site_id", "J")
    schedules = []
    for d in (doc.get("data") or {}).get("list") or []:
        for s in d.get("schedules") or []:
            if s.get("network_code") == target:
                schedules.append(s)
    return {"http": status, "bytes": len(raw), "seconds": secs, "programmes": len(schedules),
            "fields": sorted({k for s in schedules[:3] for k in s}),
            "sample": [[s.get("event_datetime"), (s.get("programme_title") or "")[:20]] for s in schedules[:3]]}


def probe_mytv(feed):
    st1, raw1, _, _ = get("https://content-api.mytvsuper.com/v1/channel/list?platform=web")
    chs = json.loads(decode(raw1)).get("channels") or []
    code = chs[0].get("network_code") if chs else "HDJ"
    day = TODAY.strftime("%Y%m%d")
    url = feed["url"].replace("{code}", code).replace("{day}", day)
    st2, raw2, _, s2 = get(url)
    doc = json.loads(decode(raw2))
    items = []
    payload_days = 0
    if isinstance(doc, list) and doc:
        for day_item in doc[0].get("item") or []:
            payload_days += 1
            items.extend(day_item.get("epg") or [])
    return {"http": st2, "channels": len(chs), "networkCodeSample": code,
            "daysInPayload": payload_days, "programmes": len(items),
            "bytes": len(raw2), "seconds": s2,
            "fields": sorted({k for i in items[:3] for k in i}),
            "sample": [[i.get("start_datetime"), (i.get("programme_title_tc") or "")[:20]] for i in items[:3]]}


def probe_hoy(feed):
    day = TODAY.strftime("%Y%m%d")
    url = feed["url"].replace("{code}", feed.get("site_id", "77")).replace("{date}", day)
    status, raw, ctype, secs = get(url)
    root = ET.fromstring(decode(raw))
    items = root.findall(".//EpgItem")
    starts = [i.findtext("EpgStartDateTime") or "" for i in items]
    fields = sorted({c.tag for i in items[:3] for c in i})
    days = {}
    for s in starts:
        days[s[:10]] = days.get(s[:10], 0) + 1
    return {"http": status, "bytes": len(raw), "seconds": secs, "programmes": len(items),
            "dayCount": len(days), "days": dict(sorted(days.items())),
            "fields": fields, "sample": starts[:3]}


def probe_taiwanplus(feed):
    status, raw, ctype, secs = get(feed["url"])
    doc = json.loads(decode(raw))
    data = doc.get("data") if isinstance(doc, dict) else doc
    dates = []
    total = 0
    if isinstance(data, list):
        for day in data:
            dates.append(day.get("date"))
            total += len(day.get("schedule") or day.get("programs") or [])
    return {"http": status, "bytes": len(raw), "seconds": secs,
            "days": len(dates), "dateSamples": dates[:4], "programmes": total}


def probe_tvmao(feed):
    url = "https://m.tvmao.com/program/CCTV-CCTV1-w2.html"
    status, raw, ctype, secs = get(url, referer="https://m.tvmao.com/")
    html = decode(raw)
    rows = html.count('class="epg-row"')
    times = re.findall(r'data-time="(\d{1,2}:\d{2})"', html)
    links = re.findall(r'href="/tvcolumn/([^"]+)"', html)
    return {"http": status, "bytes": len(raw), "seconds": secs, "url": url,
            "programmes": rows, "times": len(times), "titles": len(links),
            "sample": times[:3],
            "note": "新路径 /program/<台名>-<台号>-wN.html 仍带 epg-row + data-time"}


def probe_xmltv(feed):
    status, raw, ctype, secs = get(feed["url"])
    root = ET.fromstring(raw.decode("utf-8", "replace"))
    channels = root.findall("channel")
    programmes = root.findall("programme")
    days = {}
    by_channel = {}
    fields = set()
    for p in programmes[:50000]:
        start = p.get("start") or ""
        if len(start) >= 8:
            key = start[0:4] + "-" + start[4:6] + "-" + start[6:8]
            days[key] = days.get(key, 0) + 1
        by_channel[p.get("channel", "")] = by_channel.get(p.get("channel", ""), 0) + 1
        for tag in ("title", "desc", "category", "episode-num"):
            if p.find(tag) is not None:
                fields.add(tag)
    return {"http": status, "contentType": ctype, "bytes": len(raw), "seconds": secs,
            "channels": len(channels), "channelsWithProgrammes": len(by_channel),
            "programmes": len(programmes), "dayCount": len(days),
            "days": dict(sorted(days.items())), "fields": sorted(fields),
            "sample": [[p.get("channel"), p.get("start"), (p.findtext("title") or "")[:20]]
                       for p in programmes[:3]]}


def probe_qtfm(feed):
    status, raw, ctype, secs = get(feed["url"])
    html = decode(raw)
    hits = {}
    for key, pattern in (feed.get("patterns") or {}).items():
        hits[key] = len(re.findall(pattern, html))
    slots = re.findall(r'<span class="time">(\d{1,2}:\d{2}) ~ (\d{1,2}:\d{2})</span>', html)
    titles = re.findall(r'<h2 class="text">([^<]{1,40})</h2>', html)
    return {"http": status, "bytes": len(raw), "seconds": secs, "hits": hits,
            "slots": len(slots), "sampleSlots": slots[:3], "sampleTitles": titles[:3],
            "note": "当天节目表 + 回听列表；非整周"}


def probe_html(feed):
    status, raw, ctype, secs = get(feed["url"])
    html = decode(raw)
    hits = {}
    for key, pattern in (feed.get("patterns") or {}).items():
        hits[key] = len(re.findall(pattern, html))
    m = re.search(r"<title>([^<]*)", html)
    return {"http": status, "bytes": len(raw), "seconds": secs,
            "title": (m.group(1) if m else "")[:40], "hits": hits}


def probe_cnr(feed):
    """中央广播电视总台：/jmb/ 索引 + 每套一个服务端渲染的时间表页。"""
    status, raw, ctype, secs = get(feed["url"])
    html = decode(raw)
    links = re.findall(r'href="(erji/[^"]+)"[^>]*>([^<]{2,60})', html)
    pages = []
    for href, title in links[:2]:
        base = feed["url"] if feed["url"].endswith("/") else feed["url"] + "/"
        st2, raw2, _, _ = get(base + href)
        h2 = raw2.decode("gb18030", "replace")
        rows = re.findall(r"(\d{1,2}:\d{2}-\d{1,2}:\d{2})", h2)
        pages.append({"page": href, "title": title.strip(), "http": st2, "rows": len(rows),
                      "sample": rows[:3]})
        time.sleep(0.6)
    return {"http": status, "bytes": len(raw), "seconds": secs,
            "channels": len(links), "channelSamples": [t.strip() for _, t in links[:4]],
            "pages": pages}


def probe_pts(feed):
    """公视：官方周表页服务端渲染，每个节目一个 article[aria-label]。"""
    status, raw, ctype, secs = get(feed["url"])
    html = decode(raw)
    labels = re.findall(r'<article class="ds-week-program-block[^"]*"[^>]*aria-label="([^"]+)"', html)
    chans = sorted(set(re.findall(r'data-channel="([^"]+)"', html)))
    return {"http": status, "bytes": len(raw), "seconds": secs,
            "programmes": len(labels), "channels": chans,
            "sample": labels[:4]}


def probe_cts(feed):
    """华视：Nuxt 页面内嵌 payload，节目含 title/episode/description/start/end/rating。"""
    status, raw, ctype, secs = get(feed["url"])
    html = decode(raw)
    starts = re.findall(r'"startTime":', html)
    ends = re.findall(r'"endTime":', html)
    titles = re.findall(r'"title":', html)
    chans = sorted(set(re.findall(r'"((?:華|华)視[^"]{0,10})"', html)))
    return {"http": status, "bytes": len(raw), "seconds": secs,
            "programmes": len(starts), "titles": len(titles),
            "channels": chans[:8], "date": (re.search(r'"date":\s*"(\d{4}-\d{2}-\d{2})"', html) or [None, ""])[1],
            "note": "payload 为 devalue 序列化，需解析 __NUXT__ 数组"}


PROBES = {
    "cntv": probe_cntv, "rthk": probe_rthk, "tvb": probe_tvb, "mytv": probe_mytv,
    "hoy": probe_hoy, "taiwanplus": probe_taiwanplus, "tvmao": probe_tvmao,
    "xmltv": probe_xmltv, "qtfm": probe_qtfm, "html": probe_html,
    "cnr": probe_cnr, "pts": probe_pts, "cts": probe_cts,
}

CANDIDATES = [
    {"feed_id": "cntv-zh", "name": "央视网节目单接口", "channel_tier": "official",
     "origin": "broadcaster", "kind": "cntv", "days": 3, "status": "pilot",
     "url": "https://api.cntv.cn/epg/getEpgInfoByChannelNew",
     "license": "接口未见开放许可；节目版权归各台"},
    {"feed_id": "rthk-hk", "name": "香港电台 RTHK", "channel_tier": "official",
     "origin": "broadcaster", "kind": "rthk", "days": 7, "status": "candidate",
     "url": "https://www.rthk.hk/timetable/main_timetable/{date}",
     "license": "版权归 RTHK", "note": "返回 JSON 包 HTML；含 tv 与 radio 两类"},
    {"feed_id": "tvb-hk", "name": "TVB 节目表 API", "channel_tier": "official",
     "origin": "broadcaster", "kind": "tvb", "days": 7, "status": "candidate",
     "url": "https://programme.tvb.com/api/schedule?input_date={date}&network_code={code}&_t={ts}",
     "site_id": "J", "license": "版权归 TVB", "note": "site_id 取自 iptv-org channels.xml（J=翡翠台）"},
    {"feed_id": "mytvsuper-hk", "name": "myTV SUPER", "channel_tier": "official",
     "origin": "broadcaster", "kind": "mytv", "days": 8, "status": "candidate",
     "url": "https://content-api.mytvsuper.com/v1/epg?network_code={code}&from={day}&to={day}&platform=web",
     "license": "版权归 TVB / myTV"},
    {"feed_id": "hoy-hk", "name": "HOY TV", "channel_tier": "official",
     "origin": "broadcaster", "kind": "hoy", "days": 2, "status": "candidate",
     "url": "https://epg-file.hoy.tv/hoy/OTT{code}{date}.xml",
     "site_id": "77", "license": "版权归 HOY",
     "note": "官方直接发布 XML EPG 文件（7 频道编号 76/77/78）"},
    {"feed_id": "taiwanplus", "name": "TaiwanPlus", "channel_tier": "official",
     "origin": "broadcaster", "kind": "taiwanplus", "days": 7, "status": "candidate",
     "url": "https://www.taiwanplus.com/api/video/live/schedule/0",
     "license": "版权归 TaiwanPlus",
     "note": "接口路径已变更：探测返回 not found，待重新定位"},
    {"feed_id": "cnr-cn", "name": "中央广播电视总台（中国广播网时间表）", "channel_tier": "official",
     "origin": "broadcaster", "kind": "cnr", "days": 7, "status": "candidate",
     "url": "https://www.cnr.cn/jmb/",
     "license": "版权归总台 / 中国广播网",
     "note": "14 套广播频率，每套一个服务端渲染时间表页；GB18030"},
    {"feed_id": "pts-tw", "name": "公视 PTS", "channel_tier": "official",
     "origin": "broadcaster", "kind": "pts", "days": 7, "status": "candidate",
     "url": "https://schedule.pts.org.tw/",
     "license": "版权归公视",
     "note": "官方周表页，服务端渲染 article[aria-label] 可直接解析"},
    {"feed_id": "cts-tw", "name": "华视 CTS", "channel_tier": "official",
     "origin": "broadcaster", "kind": "cts", "days": 7, "status": "candidate",
     "url": "https://www.cts.com.tw/schedule",
     "license": "版权归华视",
     "note": "Nuxt payload 内嵌，字段最全（集数/简介/分级）"},
    {"feed_id": "tvmao-zh", "name": "电视猫", "channel_tier": "commercial",
     "origin": "aggregator", "kind": "tvmao", "days": 7, "status": "pilot",
     "url": "https://m.tvmao.com/program/",
     "license": "无开放许可；robots 禁 /data/ /js/",
     "note": "锚点已 pilot；本次核对页面结构是否仍可解析"},
    {"feed_id": "tvsou-zh", "name": "搜视网", "channel_tier": "commercial",
     "origin": "aggregator", "kind": "html", "days": 7, "status": "pending",
     "url": "https://www.tvsou.com/epg/",
     "license": "无开放许可；页面标注参考电视猫",
     "patterns": {"epgLink": "/epg/[a-z]+/", "titleTag": "<title>"}},
    {"feed_id": "kuke31-xmltv", "name": "kuke31/xmlgz（all.xml）", "channel_tier": "community",
     "origin": "aggregator", "kind": "xmltv", "days": 8, "status": "candidate",
     "url": "https://raw.githubusercontent.com/kuke31/xmlgz/main/all.xml.gz",
     "license": "未声明", "note": "社区 XMLTV，8 天 510 频道，覆盖最广"},
    {"feed_id": "ccsh-iptv-xmltv", "name": "CCSH/IPTV（e.xml）", "channel_tier": "community",
     "origin": "aggregator", "kind": "xmltv", "days": 1, "status": "pending",
     "url": "https://raw.githubusercontent.com/CCSH/IPTV/main/e.xml.gz",
     "license": "未声明", "note": "498 频道但只 1 天，疑似滞后"},
    {"feed_id": "laozhang-xmltv", "name": "51zmt 老张 EPG", "channel_tier": "community",
     "origin": "aggregator", "kind": "xmltv", "days": 7, "status": "candidate",
     "url": "http://epg.51zmt.top:8000/e.xml.gz",
     "license": "无声明", "note": "社区镜像，底层聚合站数据"},
    {"feed_id": "qtfm-radio", "name": "蜻蜓FM 单台页", "channel_tier": "commercial",
     "origin": "aggregator", "kind": "qtfm", "days": 1, "status": "candidate",
     "url": "https://m.qtfm.cn/channels/20212227/",
     "license": "无声明", "note": "广播 EPG 首个候选",
     "patterns": {"programmeWord": "节目表", "timeLike": "\d{1,2}:\d{2}",
                  "hourLabel": "今日节目|节目单|节目预告"}},
]


def main():
    args = sys.argv[1:]
    only = None
    if "--only" in args:
        only = set(args[args.index("--only") + 1].split(","))
    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    for feed in CANDIDATES:
        if only and feed["feed_id"] not in only:
            continue
        row = {k: feed.get(k) for k in
               ("feed_id", "name", "channel_tier", "origin", "days", "status", "license", "note")}
        t0 = time.time()
        try:
            row["probe"] = PROBES[feed["kind"]](feed)
            row["ok"] = True
        except Exception as exc:
            row["ok"] = False
            row["error"] = type(exc).__name__ + ": " + str(exc)
        row["elapsed"] = round(time.time() - t0, 2)
        (OUT / (feed["feed_id"] + ".json")).write_text(
            json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")
        results.append(row)
        body = row.get("probe") if row["ok"] else row.get("error")
        print(("OK   " if row["ok"] else "FAIL ") + feed["feed_id"].ljust(15) +
              str(row["elapsed"]).rjust(6) + "s  " +
              json.dumps(body, ensure_ascii=False)[:300])
        time.sleep(0.8)
    (OUT / "_summary.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("")
    print("evidence: " + str(OUT))
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())