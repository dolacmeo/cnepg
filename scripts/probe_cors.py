#!/usr/bin/env python3
"""CORS 可达性探测：对 rules/sources/*.yaml 里 status=pilot/candidate 的源，用浏览器同样的 Origin 头发请求，
看响应是否带 Access-Control-Allow-Origin（* 或回显 Origin）。先直连，失败再走本地代理（仅用于判断上游是否发 CORS 头）。

用法：python scripts/probe_cors.py [--origin https://dolacmeo.github.io] [--proxy http://127.0.0.1:7897] [--out data/probe/<date>/cors-probe.json]
"""
from __future__ import annotations

import argparse
import json
import re
import ssl
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from collector.paths import resolve_rules_root  # noqa: E402  规则根目录（CNEPG_RULES_DIR，默认 <仓库根>/rules/）
TZ = timezone(timedelta(hours=8))
CTX = ssl.create_default_context()
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"


def fill(url: str, d: str) -> str:
    return (url.replace("{date}", d.replace("-", "")).replace("{YYYYMMDD}", d.replace("-", ""))
            .replace("{day}", d).replace("{N}", "1").replace("{code}", "J").replace("{id}", "1")
            .replace("{key}", "cctv1").replace("{type}", "1"))


def probe(url: str, origin: str, proxy: str | None):
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Origin": origin, "Accept": "*/*"})
    try:
        with opener.open(req, timeout=20) as r:
            return {"status": r.status, "acao": r.headers.get("Access-Control-Allow-Origin")}
    except urllib.error.HTTPError as e:
        return {"status": e.code, "acao": e.headers.get("Access-Control-Allow-Origin")}
    except Exception as e:
        return {"status": None, "error": type(e).__name__}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--origin", default="https://dolacmeo.github.io")
    ap.add_argument("--proxy", default="http://127.0.0.1:7897")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    today = datetime.now(TZ).date().isoformat()
    rows = []
    for f in sorted((resolve_rules_root(ROOT) / "sources").glob("*.yaml")):
        doc = yaml.safe_load(f.read_text(encoding="utf-8"))
        if doc.get("status") not in ("pilot", "candidate") or not doc.get("url") or doc["url"] in ("-", ""):
            continue
        url = fill(doc["url"], today)
        direct = probe(url, args.origin, None)
        via = probe(url, args.origin, args.proxy) if direct.get("acao") is None else None
        acao = (direct.get("acao") or (via or {}).get("acao"))
        rows.append({"feed": doc["feed_id"], "url": url, "direct": direct, "viaProxy": via,
                     "cors": bool(acao), "acao": acao,
                     "browser": "direct" if direct.get("acao") else ("proxy-only-upstream-sends-cors" if acao else "blocked")})
        print(f"{doc['feed_id']:<18} direct={direct.get('status')} acao={direct.get('acao')}  viaProxy={(via or {}).get('status')} acao={(via or {}).get('acao')}")
    ok = [r["feed"] for r in rows if r["direct"].get("acao")]
    out = Path(args.out) if args.out else ROOT / "data" / "probe" / (datetime.now(TZ).date().isoformat().replace("-", "")) / "cors-probe.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"date": today, "origin": args.origin, "browserFetchable": ok, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"total": len(rows), "browserFetchable": len(ok), "ok": ok, "out": str(out)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
