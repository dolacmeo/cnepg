#!/usr/bin/env python3
"""视频元数据源：电影 / 电视剧 / 动漫 的统一查询函数。"""
from __future__ import annotations

import json
import ssl
import time
import urllib.parse
import urllib.request

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
_last = {}


def _get(url, *, method="GET", body=None, min_gap=0.0, timeout=20):
    host = urllib.parse.urlsplit(url).netloc
    if min_gap:
        gap = time.time() - _last.get(host, 0)
        if gap < min_gap:
            time.sleep(min_gap - gap)
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if body:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, headers=headers,
                                data=body.encode() if body else None, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            return r.read(2000000).decode("utf-8", "replace")
    finally:
        _last[host] = time.time()


def _json(url, **kw):
    try:
        return json.loads(_get(url, **kw))
    except Exception:
        return {}


def bangumi(q, kind="anime", limit=5):
    """Bangumi 番组计划：动漫元数据首选（中文名齐全）。"""
    payload = {"keyword": q, "filter": {"type": [2]}}
    raw = _get("https://api.bgm.tv/v0/search/subjects?" + urllib.parse.urlencode({"limit": limit}),
               method="POST", body=json.dumps(payload), min_gap=0.5)
    doc = json.loads(raw)
    out = []
    for it in (doc.get("data") or [])[:limit]:
        images = it.get("images") or {}
        out.append({"kind": kind, "title": it.get("name_cn") or it.get("name"),
                    "original_title": it.get("name"),
                    "year": int(str(it.get("date") or "0")[:4]) or None,
                    "provider": "bangumi", "provider_id": str(it.get("id")),
                    "cover": images.get("large") or images.get("common"),
                    "summary": (it.get("summary") or "")[:300]})
    return out


def tvmaze(q, kind="tv", limit=5):
    """TVmaze：欧美剧集权威，带首播日与集数。"""
    doc = _json("https://api.tvmaze.com/search/shows?" + urllib.parse.urlencode({"q": q}))
    out = []
    for row in (doc or [])[:limit]:
        it = row.get("show") or {}
        out.append({"kind": kind, "title": it.get("name"),
                    "original_title": it.get("name"),
                    "year": int((it.get("premiered") or "0")[:4]) or None,
                    "provider": "tvmaze", "provider_id": str(it.get("id")),
                    "cover": (it.get("image") or {}).get("medium"),
                    "summary": (it.get("summary") or "")[:300]})
    return out


def douban_video(q, kind="movie", limit=5):
    """豆瓣影视联想接口：中文命中率高，只取公开联想数据。"""
    host = "movie.douban.com" if kind == "movie" else "movie.douban.com"
    url = f"https://{host}/j/subject_suggest?" + urllib.parse.urlencode({"q": q})
    doc = _json(url)
    out = []
    for it in (doc or [])[:limit]:
        out.append({"kind": kind, "title": it.get("title"),
                    "original_title": it.get("title"),
                    "year": int(str(it.get("year") or "0")[:4]) or None,
                    "provider": "douban", "provider_id": str(it.get("id")),
                    "cover": it.get("img"), "summary": None})
    return out


def wikidata(q, kind="entity", limit=5):
    """维基数据：跨语言权威标识（IMDb/TMDB 外部 ID 可交叉映射）。"""
    url = ("https://www.wikidata.org/w/api.php?"
           + urllib.parse.urlencode({"action": "wbsearchentities", "search": q,
                                     "language": "zh", "uselang": "zh",
                                     "limit": limit, "format": "json"}))
    doc = _json(url)
    if not doc.get("search"):
        url = ("https://www.wikidata.org/w/api.php?"
               + urllib.parse.urlencode({"action": "wbsearchentities", "search": q,
                                         "language": "en", "limit": limit, "format": "json"}))
        doc = _json(url)
    out = []
    for it in (doc.get("search") or [])[:limit]:
        out.append({"kind": "entity", "title": it.get("label") or it.get("id"),
                    "original_title": None, "year": None,
                    "provider": "wikidata", "provider_id": it.get("id"),
                    "cover": None, "summary": (it.get("description") or "")[:200]})
    return out


PROVIDERS = {
    "bangumi": bangumi,
    "tvmaze": tvmaze,
    "douban": douban_video,
    "wikidata": wikidata,
}