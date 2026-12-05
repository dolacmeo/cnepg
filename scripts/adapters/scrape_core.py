#!/usr/bin/env python3
"""刮削公共层：置信度打分、字段级互补、熔断、标题清洗。

参考：SimonLYU/MusicScraper 的「置信度算法 + 多源互补 + 熔断保护」思路。
"""
from __future__ import annotations

import difflib
import re
import time

# ---- 熔断 ----
class Breaker:
    """连续失败 N 次后短路，避免对已故障的源反复请求。"""

    def __init__(self, threshold: int = 3, cooldown: float = 300.0):
        self.threshold = threshold
        self.cooldown = cooldown
        self.fails: dict[str, int] = {}
        self.opened_at: dict[str, float] = {}

    def allow(self, name: str) -> bool:
        t = self.opened_at.get(name)
        if t is None:
            return True
        if time.time() - t > self.cooldown:
            self.opened_at.pop(name, None)
            self.fails[name] = 0
            return True
        return False

    def ok(self, name: str) -> None:
        self.fails[name] = 0
        self.opened_at.pop(name, None)

    def fail(self, name: str) -> None:
        self.fails[name] = self.fails.get(name, 0) + 1
        if self.fails[name] >= self.threshold:
            self.opened_at[name] = time.time()

    def state(self) -> dict:
        return {k: {"fails": v, "open": k in self.opened_at} for k, v in self.fails.items()}


# ---- 标题清洗（参考 MusicScraper 的广告过滤）----
AD_WORDS = ("官方", "高音质", "无损", "试听", "完整版", "超清", "独家",
            "首发", "热歌", "dj版", "伴奏", "抢听", "live版", "翻自",
            "official", "audio", "lyric", "lyrics", "remaster", "visualizer",
            "mv", "hq", "hd", "explicit", "clean version")
AD_PATTERNS = [
    r"\s*[-—_]\s*(?:官方|高音质|无损|试听|完整版)\s*$",
    r"\s*(?:试听版|抢听版|完整版)\s*$",
]
BRACKET = re.compile(r"[（(【\[]([^）)】\]]{0,20})[)）】\]]")


def clean_title(text: str) -> str:
    """去掉括号里的广告词与尾部营销后缀；保留正常的曲名括号内容。"""
    s = (text or "").strip()

    def drop(m):
        inner = (m.group(1) or "").lower()
        return "" if any(w in inner for w in AD_WORDS) else m.group(0)

    s = BRACKET.sub(drop, s)
    for pat in AD_PATTERNS:
        s = re.sub(pat, "", s, flags=re.I)
    return re.sub(r"\s{2,}", " ", s).strip()


# ---- 置信度 ----
def _norm(s: str) -> str:
    return re.sub(r"[\W_]+", "", (s or "").lower())


def title_score(a: str, b: str) -> float:
    x, y = _norm(clean_title(a)), _norm(clean_title(b))
    if not x or not y:
        return 0.0
    if x == y:
        return 1.0
    base = difflib.SequenceMatcher(None, x, y).ratio()
    if x in y or y in x:
        base = max(base, 0.85)
    return round(base, 3)


def confidence(item: dict, query: str, year: int | None = None,
               artist: str | None = None) -> float:
    """0–1 打分：标题相似度为主，来源数量、年份、艺人做加权。

    给了 artist 时，同名翻唱会被压下去——这是标题聚类最大的漏洞。
    """
    ts = title_score(item.get("title") or "", query)
    variants = [title_score(v, query) for v in (item.get("titleVariants") or [])]
    ts = max([ts] + variants)
    providers = len({s.get("provider") for s in (item.get("sources") or [])})
    bonus_sources = min(providers, 3) * 0.08
    bonus_year = 0.0
    if year and item.get("year"):
        bonus_year = 0.10 if abs(int(item["year"]) - int(year)) <= 0 else -0.05
    bonus_artist = 0.0
    if artist:
        names = item.get("artists") or []
        best = max([title_score(n, artist) for n in names], default=0.0)
        bonus_artist = 0.25 if best >= 0.8 else (-0.30 if names else 0.0)
    has_cover = 0.04 if item.get("cover") else 0.0
    return round(min(1.0, ts * 0.7 + bonus_sources + bonus_year + bonus_artist + has_cover), 3)


# ---- 字段级互补 ----
FIELD_PRIORITY = {
    "title": ["musicbrainz", "netease", "douban-music", "itunes", "qqmusic", "kugou", "deezer",
              "bangumi", "douban", "tvmaze", "wikidata"],
    "cover": ["itunes", "netease", "douban-music", "douban", "bangumi", "deezer", "tvmaze"],
    "summary": ["bangumi", "douban", "tvmaze", "wikidata"],
    "year": ["musicbrainz", "douban", "bangumi", "itunes", "tvmaze"],
}


def merge_fields(cluster: dict, records: list[dict]) -> dict:
    """按字段优先级从各源补全：谁有就用谁，缺了再看下一个源。"""
    by_provider = {}
    for r in records:
        by_provider.setdefault(r.get("provider"), []).append(r)
    out = {}
    for field, order in FIELD_PRIORITY.items():
        val = cluster.get(field)
        if val:
            out[field] = val
            continue
        for prov in order:
            for r in by_provider.get(prov, []):
                if r.get(field):
                    out[field] = r[field]
                    break
            if out.get(field):
                break
    return out