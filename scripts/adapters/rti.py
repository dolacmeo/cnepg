#!/usr/bin/env python3
"""中央廣播電臺（RTI）節目頁解析原型。

现状：programview?uid=4 返回一份节目清单，每条带音频 URL（含日期）与标题，
但页面没有频道选择器，**频道身份尚未确定**，因此只产出候选数据，不进入统一分片。
"""
from __future__ import annotations

import json
import re
import ssl
import time
import urllib.request
from collections import Counter
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent.parent / "tmp" / "rti-programs.json"
URL = "https://www.rti.org.tw/programview?uid=4"
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"}
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE


def fetch(url: str, tries: int = 3) -> str:
    for _ in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=H),
                                        timeout=30, context=CTX) as r:
                raw = r.read(1500000)
            for enc in ("utf-8", "big5"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", "replace")
        except Exception:
            time.sleep(2)
    raise RuntimeError("fetch failed")


def main() -> int:
    html = fetch(URL)
    items = []
    for m in re.finditer(r"preventJump\(event,'([^']+)','([^']*)','(\d+)'\)", html):
        audio, title, pid = m.group(1), m.group(2), m.group(3)
        dm = re.search(r"(20\d{6})_(\d{4})", audio)
        if not dm:
            continue
        items.append({"date": dm.group(1), "time": dm.group(2),
                      "title": title.strip(), "id": pid})
    dates = Counter(i["date"] for i in items)
    print("items:", len(items), "| dates:", dict(dates))
    OUT.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    print("sample:", items[:3])
    print("-> " + str(OUT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())