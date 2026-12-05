#!/usr/bin/env python3
"""从 rules/upstream-tvmao-channels.tsv 生成 tmp/tvmao-map.json（channel_id -> tvmao slug）。

tvmao_tv.py / tvmao_from_cache.py 依赖 tmp/tvmao-map.json，此前没有生成器，丢失即断链。
规则：一个 channel_id 只取第一条（TSV 顺序即证据优先级：manual 在前）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from collector.paths import resolve_rules_root  # noqa: E402  规则根目录（CNEPG_RULES_DIR，默认 <仓库根>/rules/）
TSV = resolve_rules_root(ROOT) / "upstream-tvmao-channels.tsv"
OUT = ROOT / "tmp" / "tvmao-map.json"


def main() -> int:
    mapping: dict[str, str] = {}
    rows = 0
    for line in TSV.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 5 or not parts[4]:
            continue
        rows += 1
        mapping.setdefault(parts[4], parts[1])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"rows={rows} channels={len(mapping)} -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
