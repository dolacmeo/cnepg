#!/usr/bin/env python3
"""刮削源可用性探测：音乐 / 视频元数据。

输出 data/probe/<YYYYMMDD>/scrape-<key>.json，记录状态、耗时、样例。
"""
from __future__ import annotations

import json
import ssl
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TZ = timezone(timedelta(hours=8))
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
UA = "cnepg-probe/0.1 (https://github.com/dolacmeo/cnepg)"

MUSIC = [
    ("musicbrainz", "https://musicbrainz.org/ws/2/recording/?query=artist:%E5%91%A8%E6%9D%B0%E4%BC%A6&fmt=json&limit=3"),
    ("audiodb", "https://www.theaudiodb.com/api/v1/json/2/search.php?s=coldplay"),
    ("itunes", "https://itunes.apple.com/search?term=jay+chou&entity=album&limit=3"),
    ("deezer", "https://api.deezer.com/search/album?q=jay%20chou&limit=3"),
    ("douban-music", "https://api.douban.com/v2/music/search?q=%E5%91%A8%E6%9D%B0%E4%BC%A6&count=2"),
    ("netease", "https://music.163.com/api/search/get?s=%E5%91%A8%E6%9D%B0%E4%BC%A6&type=1&limit=2"),
]

VIDEO = [
    ("tmdb", "https://api.themoviedb.org/3/search/movie?query=matrix"),
    ("bangumi", "https://api.bgm.tv/v0/search/subjects?limit=3"),
    ("omdb", "https://www.omdbapi.com/?s=matrix"),
    ("douban-movie", "https://api.douban.com/v2/movie/search?q=%E6%B5%81%E6%B5%AA%E5%9C%B0%E7%90%83&count=2"),
    ("wikidata", "https://www.wikidata.org/w/api.php?action=wbsearchentities&search=Interstellar&language=en&format=json"),
]


def probe(url, method="GET", body=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "application/json"},
                                data=body.encode() if body else None, method=method)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=15, context=CTX) as r:
            raw = r.read(400000).decode("utf-8", "replace")
            return {"status": r.status, "ms": int((time.time() - t0) * 1000),
                    "len": len(raw), "head": raw[:240]}
    except urllib.error.HTTPError as e:
        return {"status": e.code, "ms": int((time.time() - t0) * 1000), "error": "http"}
    except Exception as e:
        return {"status": None, "ms": int((time.time() - t0) * 1000),
                "error": type(e).__name__}


def main():
    today = datetime.now(TZ).strftime("%Y%m%d")
    outdir = ROOT / "data" / "probe" / today
    outdir.mkdir(parents=True, exist_ok=True)
    summary = {}
    for group, items in (("music", MUSIC), ("video", VIDEO)):
        print(f"== {group}")
        rows = {}
        for key, url in items:
            if key == "bangumi":
                res = probe(url, "POST", '{"keyword":"frieren","filter":{"type":[2]}}')
            else:
                res = probe(url)
            rows[key] = res
            flag = "OK " if res.get("status") == 200 else "-- "
            print(f"  {flag}{key:<14} {res.get('status')} {res.get('ms')}ms {res.get('error','')}")
            time.sleep(1.1 if key == "musicbrainz" else 0.3)
        summary[group] = rows
        (outdir / f"scrape-{group}.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    (outdir / "scrape-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print("->", outdir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())