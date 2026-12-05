#!/usr/bin/env python3
"""河南广播网（pubmod.hntv.tv）适配器：拉取 115 个频道的当前节目。

签名：请求头 timestamp=unix秒, sign=SHA256("6ca114a836ac7d73" + timestamp)。
"""
from __future__ import annotations

import hashlib
import json
import ssl
import time
import urllib.request
from pathlib import Path

BASE = "https://pubmod.hntv.tv/program"
SECRET = "6ca114a836ac7d73"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
OUT = Path(__file__).resolve().parent.parent.parent / "tmp" / "hntv-current.json"

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE


def call(path: str):
    ts = str(int(time.time()))
    headers = {
        "User-Agent": UA,
        "Referer": "https://www.hndt.com/",
        "Origin": "https://www.hndt.com",
        "timestamp": ts,
        "sign": hashlib.sha256((SECRET + ts).encode()).hexdigest(),
    }
    req = urllib.request.Request(BASE + path, headers=headers)
    with urllib.request.urlopen(req, timeout=25, context=CTX) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def main() -> int:
    channels = {}
    for group in (1, 2, 3, 4):
        try:
            for item in call(f"/getAuth/live/class/program/{group}"):
                cid = str(item.get("cid"))
                channels.setdefault(cid, {
                    "cid": cid,
                    "group": group,
                    "name": item.get("name"),
                    "fm": item.get("FM"),
                    "now": item.get("live"),
                    "slot": item.get("time"),
                    "hasSchedule": item.get("isprograms"),
                    "description": item.get("description"),
                })
        except Exception as exc:
            print(f"group {group} failed: {type(exc).__name__}")
        time.sleep(0.3)
    data = sorted(channels.values(), key=lambda x: int(x["cid"]))
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    with_now = [c for c in data if c.get("now")]
    print(f"channels: {len(data)}  withCurrentProgramme: {len(with_now)}  -> {OUT}")
    for c in data[:8]:
        print(f"  {c['cid']:>4} {str(c['name'])[:16]:<18} {c['slot'] or '':<12} {c['now'] or ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())