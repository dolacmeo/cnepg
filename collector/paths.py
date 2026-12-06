#!/usr/bin/env python3
"""采集器用到的全部路径集中在这里。

为什么要集中：仓库里的脚本（scripts/*.py）各自把 tmp/、site/、dist/ 写死在仓库根下；源与规则数据在
rules/：rules/、sources/、schema/ 子目录，以及 upstream-*.tsv、cnrtv-channel-map.tsv、sources.tsv。
这个「规则根」只在本模块定义一次：collector/ 经 Paths.rules_root、scripts/ 经 resolve_rules_root()
（或环境变量 CNEPG_RULES_DIR / --rules-dir）解析，换目录时只改这里；epg/ 只留运行配置（ops.json、window.json）与历史账目。

环境变量（都可选；空字符串只对 CNEPG_CACHE_DIR / CNEPG_OUT_DIR 有意义 = 显式关闭）：
  CNEPG_ROOT         仓库根，默认本文件的上两级（collector/paths.py → 仓库根）
  CNEPG_RULES_DIR    「源与规则根目录」，其下应有 rules/、sources/、schema/ 子目录与 upstream-*.tsv 等映射表，默认 <仓库根>/rules
  CNEPG_OPS_JSON     运行参数（proxy 等），默认 <仓库根>/epg/ops.json
  CNEPG_WINDOW_JSON  归档窗口契约，默认 <仓库根>/epg/window.json
  CNRTINFOS_PATH     频道名录锚点仓库（现有脚本已识别的同名变量），默认 <仓库根>/../cnrtinfos
  CNRTINFOS_REF      cnrtinfos 产物标签（默认 20261206）；构建链路用日期标签，不用 latest
  CNRTINFOS_CDN      cnrtinfos 的 jsDelivr 基址；本地锚点缺失时回落到它，置空则关闭回落
  CNRTINFOS_TTL_HOURS 远端锚点缓存时长（小时），默认 12
  CNEPG_CACHE_DIR    tmp 缓存卷，默认 /cache（存在才启用）
  CNEPG_OUT_DIR      产物输出卷，默认 /out（存在才启用）
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
TZ_HOURS = 8  # 全部日期按 Asia/Shanghai（+08:00）计算，与 epg/window.json 一致

ENV_ROOT = "CNEPG_ROOT"
ENV_RULES_DIR = "CNEPG_RULES_DIR"
ENV_OPS_JSON = "CNEPG_OPS_JSON"
ENV_WINDOW_JSON = "CNEPG_WINDOW_JSON"
ENV_CACHE_DIR = "CNEPG_CACHE_DIR"
ENV_OUT_DIR = "CNEPG_OUT_DIR"
ENV_ANCHOR = "CNRTINFOS_PATH"
ENV_REF = "CNRTINFOS_REF"
ENV_CDN = "CNRTINFOS_CDN"
ENV_TTL = "CNRTINFOS_TTL_HOURS"
ENV_REPO = "CNEPG_REPO"
ENV_TOKEN = "GITHUB_TOKEN"
DEFAULT_REPO = "dolacmeo/cnepg"
DEFAULT_CACHE_DIR = "/cache"
DEFAULT_OUT_DIR = "/out"
DEFAULT_RULES_DIRNAME = "rules"   # 「源与规则根目录」的默认目录名
DEFAULT_CDN = "https://cdn.jsdelivr.net/gh/dolacmeo/cnrtinfos"
DEFAULT_REF = "20261206"          # cnrtinfos 首个正式版（日期即版本号）；构建链路锁标签，不用 latest
DEFAULT_TTL_HOURS = 12.0


def _dir_option(env: dict, name: str, default: str) -> Path | None:
    """未设置 → 默认路径（存在才启用）；空串 → None（关闭）；其他 → 该路径。"""
    v = env.get(name)
    if v is None:
        p = Path(default)
        return p if p.is_dir() else None
    if not v.strip():
        return None
    return Path(v).expanduser().resolve()


@dataclass(frozen=True)
class Paths:
    """一次运行用到的全部路径（不可变快照，便于测试注入临时目录）。"""

    root: Path
    rules_root: Path          # 「源与规则根目录」rules/：CNEPG_RULES_DIR / --rules-dir，见 resolve_rules_root()
    anchor: Path              # cnrtinfos 锚点仓库（频道名录 dist/cnrtinfos.json）
    cache_dir: Path | None    # tmp 缓存卷（/cache），None = 不启用
    out_dir: Path | None      # 产物卷（/out），None = 不启用
    ref: str = DEFAULT_REF    # cnrtinfos 产物标签（日期即版本号）
    cdn: str = DEFAULT_CDN    # 本地锚点缺失时的回落基址；空串 = 只用本地
    ttl_hours: float = DEFAULT_TTL_HOURS

    # ---- 规则根下的布局（迁目录时只需改这几行）----
    @property
    def rules_dir(self) -> Path:
        return self.rules_root / "rules"

    @property
    def sources_dir(self) -> Path:
        return self.rules_root / "sources"

    @property
    def schema_dir(self) -> Path:
        return self.rules_root / "schema"

    @property
    def ops_json(self) -> Path:
        return self.root / "epg" / "ops.json"        # 运行配置在 epg/

    @property
    def window_json(self) -> Path:
        return self.root / "epg" / "window.json"

    @property
    def channel_map(self) -> Path:
        """align_channels.py 的输出（入库文件 rules/cnrtv-channel-map.tsv）。"""
        return self.rules_root / "cnrtv-channel-map.tsv"

    @property
    def registry(self) -> Path:
        return self.anchor / "dist" / "cnrtinfos.json"

    # ---- cnrtinfos 远端产物（见 anchor.py）----
    @property
    def cdn_base(self) -> str:
        """CDN 基址，不含标签；空串表示不回落到远端。"""
        return (self.cdn or "").rstrip("/")

    @property
    def anchor_cache(self) -> Path:
        """远端锚点缓存目录（tmp/ 已 gitignore）：tmp/cnrtinfos/<ref>/。"""
        return self.tmp / "cnrtinfos" / (self.ref or "latest")

    @property
    def registry_url(self) -> str:
        """名录地址：<cdn>@<ref>/min/cnrtinfos.json（标签锁定，不用 version.json 的 base）。"""
        return f"{self.cdn_base}@{self.ref}/min/cnrtinfos.json"

    @property
    def logo_dir(self) -> Path:
        """本地台标目录（x256 WebP）；远端回落见 anchor.logo_url。"""
        return self.anchor / "images" / "channels" / "x256"

    # ---- 仓库内固定布局（脚本写死；这里只是单一事实来源）----
    @property
    def scripts(self) -> Path:
        return self.root / "scripts"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def tmp(self) -> Path:
        return self.root / "tmp"

    @property
    def site(self) -> Path:
        return self.root / "site"

    @property
    def dist(self) -> Path:
        return self.root / "dist"

    @property
    def raw(self) -> Path:
        return self.root / "data" / "raw"

    @property
    def data(self) -> Path:
        return self.root / "data"

    # ---- 采集器自己的状态 ----
    @property
    def state_dir(self) -> Path:
        """运行摘要与源成败状态（tmp/ 已 gitignore，不污染仓库）。"""
        return self.tmp / "collector"

    @property
    def backup_dir(self) -> Path:
        """抓取前备份的旧产物：步骤失败或产物为空时用它回滚（不可达的源保留旧产物）。"""
        return self.state_dir / "backup"

    def artifact(self, rel: str) -> Path:
        """按仓库相对路径（posix）取文件，如 artifact("tmp/cntv-tv.json")。"""
        return self.root.joinpath(*rel.split("/"))

    def bundle_dir(self, D: str) -> Path:
        return self.dist / "bundle" / D

    def log_file(self, D: str) -> Path:
        return self.logs / f"collector-{D}.log"

    def run_json(self, D: str) -> Path:
        return self.state_dir / f"run-{D}.json"

    def summary_md(self, D: str) -> Path:
        return self.state_dir / f"summary-{D}.md"

    def source_state(self) -> Path:
        return self.state_dir / "source-state.json"

    def raw_feed_dir(self, feed: str) -> Path:
        return self.raw / feed


def resolve_rules_root(root: Path, env: dict | None = None, override: Path | str | None = None) -> Path:
    """「源与规则根目录」：override（--rules-dir）> 环境变量 CNEPG_RULES_DIR > <仓库根>/rules/。

    scripts/ 下的脚本用同一函数解析（`from collector.paths import resolve_rules_root`）；采集器把 CNEPG_RULES_DIR 传给每个子进程。
    """
    env = os.environ if env is None else env
    rr = override or env.get(ENV_RULES_DIR) or (Path(root) / DEFAULT_RULES_DIRNAME)
    return Path(rr).expanduser().resolve()


def from_env(env: dict | None = None, rules_root: Path | str | None = None) -> Paths:
    """按环境变量组装 Paths。rules_root（--rules-dir）优先于 CNEPG_RULES_DIR，再退回默认 <仓库根>/rules（见 resolve_rules_root）。"""
    env = os.environ if env is None else env
    root = Path(env.get(ENV_ROOT) or HERE.parent).expanduser().resolve()
    anchor = Path(env.get(ENV_ANCHOR) or (root.parent / "cnrtinfos")).expanduser().resolve()
    cdn = env.get(ENV_CDN)
    ref = (env.get(ENV_REF) or DEFAULT_REF).strip()
    try:
        ttl = float(env.get(ENV_TTL) or DEFAULT_TTL_HOURS)
    except ValueError:
        ttl = DEFAULT_TTL_HOURS
    return Paths(
        root=root,
        rules_root=resolve_rules_root(root, env, rules_root),
        anchor=anchor,
        cache_dir=_dir_option(env, ENV_CACHE_DIR, DEFAULT_CACHE_DIR),
        out_dir=_dir_option(env, ENV_OUT_DIR, DEFAULT_OUT_DIR),
        ref=ref or DEFAULT_REF,
        cdn=(DEFAULT_CDN if cdn is None else cdn.strip()),
        ttl_hours=ttl,
    )
