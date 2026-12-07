#!/usr/bin/env python3
"""音乐元数据源：统一查询函数集合（单曲 / 专辑 / 歌手）。

每个函数返回归一化后的候选列表，字段见 docs/scraping.md。
只做只读查询，不下载音频。
"""
from __future__ import annotations

import json
import ssl
import time
import urllib.parse
import urllib.request

import http_client as H

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
_last = {}


def _get(url, *, ua=UA, accept="application/json", min_gap=0.0, timeout=20):
    host = urllib.parse.urlsplit(url).netloc
    if min_gap:
        gap = time.time() - _last.get(host, 0)
        if gap < min_gap:
            time.sleep(min_gap - gap)
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            raw = r.read(2000000).decode("utf-8", "replace")
    finally:
        _last[host] = time.time()
    return raw


def _json(url, **kw):
    """任何网络/解析错误都返回空结构，保证单个源失败不影响整体。"""
    try:
        return json.loads(_get(url, **kw))
    except Exception:
        return {}


def musicbrainz(q, kind="recording", limit=5):
    """官方/社区乐库，元数据权威，但有速率限制（1 req/s）。"""
    ent = {"track": "recording", "album": "release-group", "artist": "artist"}[kind]
    url = (f"https://musicbrainz.org/ws/2/{ent}/?"
           + urllib.parse.urlencode({"query": q, "fmt": "json", "limit": limit}))
    doc = _json(url, min_gap=1.1)
    out = []
    key = {"track": "recordings", "album": "release-groups", "artist": "artists"}[kind]
    for it in (doc.get(key) or [])[:limit]:
        artists = [a.get("name") for a in (it.get("artist-credit") or [])
                   if isinstance(a, dict) and a.get("name")]
        out.append({
            "kind": kind,
            "title": it.get("title") or it.get("name"),
            "artists": artists,
            "year": int((it.get("first-release-date") or it.get("life-span", {}).get("begin") or "0")[:4] or 0) or None,
            "provider": "musicbrainz",
            "provider_id": it.get("id"),
            "cover": None,
        })
    return out


def itunes(q, kind="track", limit=5):
    """Apple 官方目录，带封面与试听元数据（不含音频内容）。"""
    ent = {"track": "song", "album": "album", "artist": "musicArtist"}[kind]
    url = ("https://itunes.apple.com/search?"
           + urllib.parse.urlencode({"term": q, "entity": ent, "limit": limit}))
    doc = _json(url)
    out = []
    for it in (doc.get("results") or [])[:limit]:
        cover = it.get("artworkUrl100") or it.get("artworkUrl60")
        out.append({
            "kind": kind,
            "title": it.get("trackName") or it.get("collectionName") or it.get("artistName"),
            "artists": [it.get("artistName")] if it.get("artistName") else [],
            "album": it.get("collectionName"),
            "year": int((it.get("releaseDate") or "0000")[:4]) or None,
            "provider": "itunes",
            "provider_id": str(it.get("trackId") or it.get("collectionId") or it.get("artistId") or ""),
            "cover": cover,
        })
    return out


def netease(q, kind="track", limit=5):
    """网易云搜索接口（字段齐全，含专辑与时长）。"""
    typ = {"track": 1, "album": 10, "artist": 100}[kind]
    url = ("https://music.163.com/api/search/get/web?"
           + urllib.parse.urlencode({"s": q, "type": typ, "limit": limit, "offset": 0}))
    doc = _json(url, ua=UA)
    res = (doc.get("result") or {})
    out = []
    for it in (res.get("songs") or res.get("albums") or res.get("artists") or [])[:limit]:
        if kind == "track":
            artists = [a.get("name") for a in (it.get("artists") or [])]
            album = (it.get("album") or {}).get("name")
            year = None
            cover = (it.get("album") or {}).get("picUrl")
            title = it.get("name")
        elif kind == "album":
            artists = [a.get("name") for a in (it.get("artists") or [])]
            album, title, cover = None, it.get("name"), it.get("picUrl")
            year = None
        else:
            artists, album, title, cover, year = [it.get("name")], None, it.get("name"), it.get("picUrl"), None
        out.append({"kind": kind, "title": title, "artists": artists, "album": album,
                    "year": year, "provider": "netease",
                    "provider_id": str(it.get("id")), "cover": cover})
    return out


def deezer(q, kind="track", limit=5):
    ep = {"track": "search", "album": "search/album", "artist": "search/artist"}[kind]
    url = f"https://api.deezer.com/{ep}?" + urllib.parse.urlencode({"q": q, "limit": limit})
    doc = _json(url)
    out = []
    for it in (doc.get("data") or [])[:limit]:
        out.append({"kind": kind, "title": it.get("title") or it.get("name"),
                    "artists": [(it.get("artist") or {}).get("name")] if it.get("artist") else [],
                    "album": (it.get("album") or {}).get("title"),
                    "year": None, "provider": "deezer",
                    "provider_id": str(it.get("id")),
                    "cover": it.get("cover_medium") or it.get("picture_medium")})
    return out


def douban_music(q, kind="album", limit=5):
    """豆瓣音乐联想接口，中文命中率高。"""
    url = "https://music.douban.com/j/subject_suggest?" + urllib.parse.urlencode({"q": q})
    doc = _json(url)
    out = []
    for it in (doc or [])[:limit]:
        out.append({"kind": "album", "title": it.get("title"),
                    "artists": [it.get("author_name")] if it.get("author_name") else [],
                    "album": None, "year": it.get("year"),
                    "provider": "douban-music", "provider_id": str(it.get("id")),
                    "cover": it.get("pic")})
    return out


def qqmusic(q, kind="track", limit=5):
    url = ("https://c.y.qq.com/soso/fcgi-bin/client_search_cp?"
           + urllib.parse.urlencode({"w": q, "format": "json", "n": limit, "p": 1}))
    doc = _json(url)
    songs = (((doc.get("data") or {}).get("song") or {}).get("list") or [])[:limit]
    out = []
    for it in songs:
        singers = [s.get("name") for s in (it.get("singer") or [])]
        out.append({"kind": "track", "title": it.get("songname"), "artists": singers,
                    "album": it.get("albumname"), "year": None,
                    "provider": "qqmusic", "provider_id": str(it.get("songmid") or it.get("songid")),
                    "cover": None})
    return out


def kugou(q, kind="track", limit=5):
    url = ("https://mobilecdn.kugou.com/api/v3/search/song?"
           + urllib.parse.urlencode({"keyword": q, "page": 1, "pagesize": limit}))
    doc = _json(url)
    out = []
    for it in ((doc.get("data") or {}).get("info") or [])[:limit]:
        out.append({"kind": "track", "title": it.get("songname"),
                    "artists": [it.get("singername")] if it.get("singername") else [],
                    "album": it.get("album_name"), "year": None,
                    "provider": "kugou", "provider_id": str(it.get("hash")),
                    "cover": None})
    return out


PROVIDERS = {
    "musicbrainz": musicbrainz,
    "itunes": itunes,
    "netease": netease,
    "deezer": deezer,
    "douban-music": douban_music,
    "qqmusic": qqmusic,
    "kugou": kugou,
}# 契约 v2 的 sources[].license / cover.license 取值（取值表与出处见 docs/scraping.md §3.1）
PROVIDER_LICENSE = {
    "musicbrainz": "cc0-1.0",   # MetaBrainz 核心数据 CC0
    "itunes": "source-terms",    # Apple 目录条款；本工具只取封面地址与元数据
    "netease": "source-terms",
    "deezer": "source-terms",
    "douban-music": "source-terms",
    "qqmusic": "source-terms",
    "kugou": "source-terms",
}COVER_ART_ARCHIVE = "https://coverartarchive.org"


def license_of(provider: str) -> str:
    """源 → license 取值；未登记的源记 none-declared（不臆测许可）。"""
    return PROVIDER_LICENSE.get(provider, "none-declared")


def coverart(release_group_id: str, *, size: int = 500) -> str | None:
    """Cover Art Archive 的前封面地址（按 release-group）；不存在时返回 None。

    只用于 MusicBrainz 命中的专辑（其 provider_id 是 release-group id）。一次 HEAD 探测、
    按 1 req/s 限速；图片版权归原权利人，license 记 owner-copyright。
    """
    if not release_group_id:
        return None
    url = f"{COVER_ART_ARCHIVE}/release-group/{release_group_id}/front-{int(size)}"
    return url if H.url_ok(url, min_gap=1.0) else None
