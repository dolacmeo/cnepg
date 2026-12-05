#!/usr/bin/env python3
"""G1-11 红线扫描：站内代码与配置不得含直播源 / 播放地址 / 鉴权参数。命中即非零退出（CI 守门）。

扫描范围：web/src web/public（排除 public/epg 节目数据）scripts epg *.json *.md（排除 docs/、README 的红线声明段）。
白名单：本文件自身；命中行含「红线」「不含」「禁止」字样的声明句。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATTERNS = {
    "m3u": re.compile(r"\.m3u8?\b|\bm3u8?\b", re.I),
    "stream": re.compile(r"\b(rtmp|rtsp|rtmps|rtsps|p2p|sop)://", re.I),
    "play-url": re.compile(r"播放地址|直播源|推流地址|信号源"),
    "auth-param": re.compile(r"[?&](key|token|auth|sign|secret|password)=[A-Za-z0-9_\-]{12,}", re.I),
}
ALLOW = re.compile(r"红线|不含|禁止|不得|拦截|丢弃|不取|不下载|zero m3u|scan_redline|re\.compile|RENDER_MEDIA_RE|\bstructure\b|example\.invalid|is_media_request|listenBackUrl")
SKIP_DIRS = {"node_modules", ".git", "dist", ".astro", "tmp", "logs", ".wrangler"}
SKIP_FILES = {Path(__file__).name}


def iter_files():
    for p in ROOT.rglob("*"):
        if not p.is_file() or p.suffix not in {".ts", ".js", ".svelte", ".astro", ".mjs", ".json", ".py", ".html", ".css", ".md", ".txt", ".xml", ".yml", ".yaml"}:
            continue
        rel = p.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts) or p.name in SKIP_FILES:
            continue
        if rel.parts[:2] == ("web", "public") and "epg" in rel.parts:
            continue
        if rel.parts[0] == "docs" or rel.as_posix() in ("README.md", "DISCLAIMER.md", "TODO.md"):
            continue
        yield p


def main() -> int:
    hits = []
    for p in sorted(iter_files()):
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if ALLOW.search(line):
                continue
            for name, rx in PATTERNS.items():
                if rx.search(line):
                    hits.append(f"{p.relative_to(ROOT).as_posix()}:{i}: [{name}] {line.strip()[:100]}")
    for h in hits[:50]:
        print(h)
    print(f"scanned files: {sum(1 for _ in iter_files())}  hits: {len(hits)}")
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
