#!/usr/bin/env python3
"""cnrtinfos 锚点的取用：本地检出优先，缺失时按 `CNRTINFOS_REF` 从 `CNRTINFOS_CDN` 取。

为什么要这一层：cnrtinfos 从 20261206 起把 `dist/` 与 `images/` 作为自包含产物按不可变标签发布到
jsDelivr（`@<ref>/full|min/`；早期标签为日期，当前 Release `20261225` 为内容哈希），所以「频道名录」
不再只能来自一份本地检出。取用时遵守三条：

  1. `CNRTINFOS_PATH`（本地检出）永远优先——离线、可审计，采集与构建的默认路径不变；
  2. 本地缺失才走 CDN，并落盘到 `<仓库根>/tmp/cnrtinfos/<ref>/`（tmp/ 已 gitignore），带 TTL 复用；
  3. 地址一律用**不可变标签**拼，不读产物里的 `version.json.base`——那份文件在标签上仍指向 `@latest`，
     照它拼会随发布漂移（20261206 实测如此）。

环境变量（都可用 `Paths` 字段覆盖，见 paths.py）：
  CNRTINFOS_PATH      本地检出目录（其下 `dist/cnrtinfos.json`）
  CNRTINFOS_REF       产物标签，默认 20261225（2026-12-25 版）；构建链路必须用不可变标签，`latest` 只适合只读展示
  CNRTINFOS_CDN       CDN 基址，默认 https://cdn.jsdelivr.net/gh/dolacmeo/cnrtinfos；置空则关闭回落
  CNRTINFOS_TTL_HOURS 远端产物缓存时长（小时），默认 12（jsDelivr 分支缓存同量级）
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

try:  # 作为包导入（scripts/ 经 `from collector import anchor`）
    from collector import paths as P
except ImportError:  # 直接运行 collector/cli.py 时 sys.path[0] 是 collector/
    import paths as P  # type: ignore[no-redef]

UA = "cnepg-anchor/0.1 (+https://github.com/dolacmeo/cnepg)"
TZ = timezone.utc
LOGO_INDEX = ("logos-tv.json", "logos-radio.json")


class AnchorError(RuntimeError):
    """本地没有锚点、CDN 又取不到。"""


def cdns(paths: P.Paths) -> str:
    return (paths.cdn or "").rstrip("/")


def registry_url(paths: P.Paths) -> str:
    """名录地址：`<cdn>@<ref>/min/cnrtinfos.json`（标签锁定，不用 version.json 的 base）。"""
    return f"{cdns(paths)}@{paths.ref}/min/{paths.registry.name}"


def logo_url(paths: P.Paths, number: str, ext: str = "webp") -> str:
    """单张台标的绝对地址：`<cdn>@<ref>/images/channels/x256/<台号>.<ext>`。"""
    return f"{cdns(paths)}@{paths.ref}/images/channels/x256/{number}.{ext}"


def _fetch(url: str, timeout: float = 30.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 —— 固定 https 基址
        return r.read()


def _fresh(meta: Path, ttl_hours: float) -> bool:
    try:
        doc = json.loads(meta.read_text(encoding="utf-8"))
        at = datetime.fromisoformat(doc["fetchedAt"])
    except (OSError, ValueError, KeyError):
        return False
    return (datetime.now(TZ) - at).total_seconds() < ttl_hours * 3600


def _download(paths: P.Paths, url: str, dest: Path, refresh: bool = False, ttl_hours: float | None = None) -> Path:
    """按 TTL 取一个远端产物到 dest；成功即原子落盘并写 <dest>.meta.json。"""
    meta = dest.with_suffix(dest.suffix + ".meta.json")
    ttl = paths.ttl_hours if ttl_hours is None else ttl_hours
    if dest.is_file() and not refresh and _fresh(meta, ttl):
        return dest
    data = _fetch(url)
    json.loads(data)  # 只收 JSON；分片/截断的响应不许进缓存
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(dest)
    meta.write_text(json.dumps({
        "url": url,
        "fetchedAt": datetime.now(TZ).isoformat(timespec="seconds"),
        "bytes": len(data),
        "sha256": sha256(data).hexdigest(),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dest


def ensure_registry(paths: P.Paths, refresh: bool = False) -> Path:
    """频道名录文件：本地 `<anchor>/dist/cnrtinfos.json` 优先，否则从 CDN 取到 tmp 缓存。"""
    local = paths.registry
    if local.is_file():
        return local
    if not cdns(paths):
        raise AnchorError(
            f"频道名录锚点不存在：{local}（挂载 cnrtinfos 或设 CNRTINFOS_PATH；"
            "也可设 CNRTINFOS_CDN 从 CDN 回落）"
        )
    url = registry_url(paths)
    dest = paths.anchor_cache / paths.registry.name
    try:
        return _download(paths, url, dest, refresh=refresh)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise AnchorError(f"频道名录取不到：{url}（{exc}）；本地锚点 {local} 也不存在") from exc


def load_registry(paths: P.Paths, refresh: bool = False) -> dict:
    return json.loads(ensure_registry(paths, refresh).read_text(encoding="utf-8"))


def logo_numbers(paths: P.Paths, refresh: bool = False) -> set[str]:
    """有台标的台号集合：取 `logos-tv.json` / `logos-radio.json` 的 `logos` 键（本地 `dist/` 优先）。

    取不到时返回空集并告警——台标缺失不应让构建失败，但要让调用方看得见。
    """
    numbers: set[str] = set()
    for name in LOGO_INDEX:
        local = paths.anchor / "dist" / name
        doc = None
        if local.is_file():
            try:
                doc = json.loads(local.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                doc = None
        if doc is None and cdns(paths):
            try:
                doc = json.loads(_download(paths, f"{cdns(paths)}@{paths.ref}/min/{name}",
                                           paths.anchor_cache / name, refresh=refresh).read_text(encoding="utf-8"))
            except (urllib.error.URLError, OSError, ValueError) as exc:
                print(f"anchor: 台标索引取不到 {name}（{exc}）", file=sys.stderr)
                continue
        if isinstance(doc, dict) and isinstance(doc.get("logos"), dict):
            numbers.update(str(n) for n in doc["logos"])
    return numbers
