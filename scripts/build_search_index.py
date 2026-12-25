#!/usr/bin/env python3
"""生成搜索索引 site/all.json（schema cnepg/search/v1）。

数组化 [id, number, name, facets, aliases, pinyin]：
  facets  = mediaType|level|gb
  aliases = 空格连接
  pinyin  = 拼音首字母（无拼音库时留空串，前端用名称/别名的首字母兜底）
目标 <500KB；覆盖 cnrtinfos 全部 4,540 条（2026-12-25 版），无论有无节目。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from collector import anchor as ANCHOR  # noqa: E402  锚点取用：本地优先，缺失时按 CNRTINFOS_REF 从 CDN 回落
from collector.paths import from_env as anchor_paths  # noqa: E402

_ANCHOR = anchor_paths()
REGISTRY = _ANCHOR.registry       # 本地名录路径；实际读取走 ANCHOR.load_registry（可回落）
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
    data = ANCHOR.load_registry(_ANCHOR)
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
