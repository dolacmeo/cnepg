#!/usr/bin/env python3
"""G1-02：生成搜索索引 site/all.json（schema cnepg/search/v1）。

数组化 [id, number, name, facets, aliases, pinyin]：
  facets  = mediaType|level|gb
  aliases = 空格连接
  pinyin  = 拼音首字母（无拼音库时留空串，前端用名称/别名的首字母兜底）
目标 <400KB；覆盖 cnrtinfos 全部 2,124 条，无论有无节目。
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CNRTINFOS = Path(os.environ.get("CNRTINFOS_PATH", str(ROOT.parent / "cnrtinfos")))
REGISTRY = CNRTINFOS / "dist" / "cnrtinfos.json"
OUT = ROOT / "site" / "all.json"


def try_pinyin():
    try:
        from pypinyin import lazy_pinyin  # type: ignore
        def f(s: str) -> str:
            return "".join(p[0] for p in lazy_pinyin(s) if p and p[0].isascii() and p[0].isalpha()).lower()
        return f
    except Exception:
        return None


def main() -> int:
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    pinyin = try_pinyin()
    site_index = {}
    ip = ROOT / "site" / "index.json"
    if ip.exists():
        site_index = {c["id"]: c for c in json.loads(ip.read_text(encoding="utf-8")).get("channels", [])}
    items = []
    for c in data["channels"]:
        reg = c.get("region") or {}
        facets = "|".join([c.get("mediaType", ""), c.get("level", ""), str(reg.get("gb", ""))])
        aliases = " ".join(c.get("aliases") or [])
        name = c.get("name") or c.get("nameHans") or c["id"]
        py = pinyin(name) if pinyin else ""
        items.append([c["id"], c.get("number", ""), name, facets, aliases, py])
    items.sort(key=lambda x: (x[1], x[0]))
    doc = {"schema": "cnepg/search/v1", "count": len(items),
           "withProgrammes": sum(1 for i in items if i[0] in site_index), "items": items}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    OUT.write_bytes(raw)
    print(json.dumps({"items": len(items), "withProgrammes": doc["withProgrammes"], "bytes": len(raw),
                      "kb": round(len(raw) / 1024, 1), "pinyin": bool(pinyin)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
