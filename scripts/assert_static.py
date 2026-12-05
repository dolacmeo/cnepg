#!/usr/bin/env python3
"""G1-10 纯静态断言：构建产物不得直接请求上游域名（运行期直连只允许 runtime.cors 白名单，且当前为空）。

扫描 --dir（默认 web 构建输出 dist/）下 html/js/css/json 中的 http(s):// 主机名：
  - 允许：同站相对路径（无主机）、站点自身域名、schema/规范里的 w3.org、cdn.jsdelivr.net
  - 其余主机一律视为上游直连 → 非零退出
用法：python scripts/assert_static.py [--dir dist] [--allow host1,host2]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST = re.compile(r"https?://([A-Za-z0-9.-]+)")
# 不算上游：规范/命名空间、公共 CDN、本仓库链接、框架文档链接
SKIP = {"www.w3.org", "w3.org", "schema.org", "www.sitemaps.org", "cdn.jsdelivr.net",
        "fonts.googleapis.com", "fonts.gstatic.com", "github.com", "svelte.dev", "astro.build", "icons.getbootstrap.com"}
EXTS = {".html", ".js", ".mjs", ".css", ".json", ".xml", ".txt", ".webmanifest"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(ROOT / "dist" / "web"))
    ap.add_argument("--allow", default="")
    ap.add_argument("--self", default="", help="站点自身域名，逗号分隔")
    args = ap.parse_args()
    allow = SKIP | {h.strip() for h in (args.allow + "," + args.self).split(",") if h.strip()}
    d = Path(args.dir)
    if not d.exists():
        print(f"目录不存在：{d}")
        return 2
    hits = {}
    files = 0
    for p in d.rglob("*"):
        if not p.is_file() or p.suffix not in EXTS or "epg/" in p.as_posix().split("/dist/")[-1]:
            continue
        files += 1
        text = p.read_text(encoding="utf-8", errors="ignore")
        for h in HOST.findall(text):
            if h not in allow:
                hits.setdefault(h, set()).add(p.relative_to(d).as_posix())
    for h, fs in sorted(hits.items()):
        print(f"UPSTREAM {h}  in {sorted(fs)[:3]}{' …' if len(fs) > 3 else ''}")
    print(json.dumps({"dir": str(d), "files": files, "upstreamHosts": len(hits)}, ensure_ascii=False))
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
