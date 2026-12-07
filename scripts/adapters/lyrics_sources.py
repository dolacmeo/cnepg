#!/usr/bin/env python3
"""歌词来源：LRCLIB（开放、无 Key）。

只取歌词文本（含 LRC 时间轴），不下载音频、不缓存歌词全文到站点产物之外的地方。
许可：歌词文本的版权归原权利人；LRCLIB 自身未声明数据库许可，因此统一记 license=none-declared
（取值表见 docs/scraping.md §3.1「契约 v2 的 license 取值」）。

对外接口：
  lyrics_for(title, artist="", album="", duration=None, *, timeout=20) -> dict | None
      成功返回 {"format":"lrc"|"text", "synced":bool, "lines":[{"at":秒,"text":str}], "source":"lrclib", "license":"none-declared"}
      找不到或单源失败返回 None（不抛异常，交给上层记 errors / 熔断）。
  parse_lrc(text) -> [{"at": 秒, "text": 行文本}]
"""
from __future__ import annotations

import re
import urllib.parse

import http_client as H

LRCLIB = "https://lrclib.net/api"
SOURCE = "lrclib"
LICENSE = "none-declared"
MIN_GAP = 1.0  # 秒；LRCLIB 无官方硬限速，按 1 req/s 保守使用

_LRC = re.compile(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]")


def parse_lrc(text: str) -> list[dict]:
    """LRC 文本 → [{"at": 秒(float), "text": 行文本}]，按时间升序；一行可有多个时间标签。"""
    out: list[dict] = []
    for raw in (text or "").splitlines():
        stamps = _LRC.findall(raw)
        body = _LRC.sub("", raw).strip()
        if not stamps:
            continue
        for mm, ss, frac in stamps:
            millis = int(frac.ljust(3, "0")[:3]) if frac else 0
            at = int(mm) * 60 + int(ss) + millis / 1000
            out.append({"at": round(at, 2), "text": body})
    out.sort(key=lambda x: (x["at"], x["text"]))
    return out


def _get_url(title: str, artist: str, album: str, duration) -> str:
    q = {"track_name": title, "artist_name": artist}
    if album:
        q["album_name"] = album
    if duration:
        q["duration"] = str(int(round(float(duration))))
    return f"{LRCLIB}/get?" + urllib.parse.urlencode(q)


def _search_url(title: str, artist: str) -> str:
    return f"{LRCLIB}/search?" + urllib.parse.urlencode({"q": " ".join(x for x in (title, artist) if x)})


def _norm(s: str) -> str:
    return re.sub(r"[\W_]+", "", (s or "").lower())


def _pick(candidates: list[dict], title: str, artist: str) -> dict | None:
    """按 (标题, 艺人) 归一化相等优先，其次标题包含关系；要求至少有歌词文本。"""
    want, who = _norm(title), _norm(artist)
    best, best_key = None, None
    for c in candidates or []:
        if not isinstance(c, dict) or c.get("instrumental"):
            continue
        if not (c.get("syncedLyrics") or c.get("plainLyrics")):
            continue
        got, got_who = _norm(c.get("trackName") or ""), _norm(c.get("artistName") or "")
        if not got:
            continue
        exact = got == want
        contains = bool(got) and (got in want or want in got)
        artist_ok = bool(who) and bool(got_who) and (got_who == who or who in got_who or got_who in who)
        if not (exact or contains):
            continue
        key = (2 if exact else 1, 1 if artist_ok else 0, bool(c.get("syncedLyrics")))
        if best_key is None or key > best_key:
            best, best_key = c, key
    return best


def lyrics_for(title: str, artist: str = "", album: str = "", duration=None, *, timeout: float = 20) -> dict | None:
    """查 LRCLIB 并归一化成契约 v2 的 lyrics 对象；无结果返回 None。"""
    if not title:
        return None
    hit = None
    if album and duration:
        hit = H.get_json(_get_url(title, artist, album, duration), min_gap=MIN_GAP, timeout=timeout)
        if isinstance(hit, dict) and not (hit.get("syncedLyrics") or hit.get("plainLyrics")):
            hit = None
    if not isinstance(hit, dict):
        found = H.get_json(_search_url(title, artist), min_gap=MIN_GAP, timeout=timeout)
        hit = _pick(found if isinstance(found, list) else [], title, artist)
    if not isinstance(hit, dict):
        return None
    synced_text = hit.get("syncedLyrics") or ""
    plain_text = hit.get("plainLyrics") or ""
    if synced_text.strip():
        lines = parse_lrc(synced_text)
        if lines:
            return {"format": "lrc", "synced": True, "lines": lines, "source": SOURCE, "license": LICENSE}
    if plain_text.strip():
        lines = [{"text": ln.strip()} for ln in plain_text.splitlines() if ln.strip()]
        if lines:
            return {"format": "text", "synced": False, "lines": lines, "source": SOURCE, "license": LICENSE}
    return None
