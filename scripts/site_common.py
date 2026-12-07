#!/usr/bin/env python3
"""根 site/ 与 bundle 内 site/ 共用的字段拼装（台标、now/next、频道公共字段）。

两个生成端——scripts/build_unified.py（采集器中间产物 site/）与 scripts/build_bundle.py（归档 bundle 内的 site/）——
使用同一套函数，保证 docs/data-contract.md §4（index.json）与 §6（ch/<id>.json）的字段一致（见 E-6）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector import anchor as A  # noqa: E402  锚点取用：本地优先，缺失时按 CNRTINFOS_REF 从 CDN 回落
from collector.paths import from_env as paths_from_env  # noqa: E402

_PATHS = None
_LOGO_NUMBERS = None


def paths():
    """沿用 collector.paths（CNEPG_RULES_DIR / 台标 / 名录路径），只初始化一次。"""
    global _PATHS
    if _PATHS is None:
        _PATHS = paths_from_env()
    return _PATHS


def logo_numbers() -> set[str]:
    """有台标的台号集合：本地 logos-*.json 索引或 CDN 上同一份索引（见 anchor.logo_numbers）。"""
    global _LOGO_NUMBERS
    if _LOGO_NUMBERS is None:
        _LOGO_NUMBERS = A.logo_numbers(paths())
    return _LOGO_NUMBERS


def logo_path(number) -> str | None:
    """站点内相对路径（本地有 x256 WebP 时）；无本地图但锚点索引里有，仍给出 logoCdn。"""
    if not number:
        return None
    p = paths().logo_dir / (str(number) + ".webp")
    return "/logos/x256/" + str(number) + ".webp" if p.exists() else None


def logo_cdn(number) -> str | None:
    """台标的绝对 CDN 地址（标签锁定）；锚点索引里没有这张图时为 null。

    独立于 logo：CI 只 sparse-checkout 了 cnrtinfos 的 dist/（没有 images/），这时 logo 必为 null，
    而 logoCdn 依旧可用——静态站因此不会出现 404 台标。
    """
    if not number:
        return None
    n = str(number)
    if n not in logo_numbers() and not (paths().logo_dir / (n + ".webp")).exists():
        return None
    return A.logo_url(paths(), n)


def now_next(programmes: list, as_of):
    """按 as_of 落点判定 now/next；生成端计算，客户端不重算。"""
    iso = as_of.isoformat()
    now = nxt = None
    for p in sorted(programmes, key=lambda x: x["s"]):
        if p["e"] <= iso:
            continue
        if p["s"] <= iso:
            now = p
        else:
            nxt = p
            break
    return now, nxt


def channel_fields(meta: dict) -> dict:
    """频道公共字段（index.json 与 ch/<id>.json 共用；字段名与契约 §4 / §6 一致）。"""
    region = meta.get("region") or {}
    number = meta.get("number")
    return {
        "number": number,
        "name": meta.get("name"),
        "mediaType": meta.get("mediaType"),
        "level": meta.get("level"),
        "province": region.get("province"),
        "gb": region.get("gb"),
        "logo": logo_path(number),
        "logoCdn": logo_cdn(number),
    }


if __name__ == "__main__":
    print(__doc__)
