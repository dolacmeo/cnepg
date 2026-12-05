#!/usr/bin/env python3
"""G2-06 对拍：规则路径（rules/rules + scripts/exec_rules.py）vs adapter 路径（scripts/adapters/*.py 的 tmp/ 产物）。

对 5 个 pilot 源逐一比较条数与每条 s / e / title，输出差异表；未解释差异 > 0 的源不得切换到规则路径。
可解释的差异写入 rules/rules/diff-whitelist.yaml（每条必须有 reason），白名单只用于说明，不改变 diff 数。

原始输入优先级：tmp/exec-cache（执行器自己的缓存）→ adapters 的缓存目录只读复用（tvmao-cache / cnrtv-cache）
→ --fetch 时按管线门禁联网（tmp/pipeline-state.json ok=true 才发请求；--force-fetch 越过）。
cntv / cnr / csztv 的 adapter 不留原始缓存：有 --fetch 才能跑规则路径；cntv 另支持从 tmp/cntv-tv.json 反推原始 JSON
做往返对拍（标 raw=reconstructed），只能证明解析/映射/归一链路，不证明抓取。

用法：
  python scripts/diff_rules_vs_adapters.py                     # 全部 5 源，离线（有缓存才跑规则路径）
  python scripts/diff_rules_vs_adapters.py --today 2026-12-04  # 指定 D（默认从 adapter 产物 / 缓存时间推断）
  python scripts/diff_rules_vs_adapters.py --feeds cntv-zh,cnr-cn --fetch
  python scripts/diff_rules_vs_adapters.py --json tmp/diff-rules-vs-adapters.json
退出码：0 = 未解释差异为 0；1 = 仍有未解释差异或有源无法对拍。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "adapters"))
import exec_rules as X  # noqa: E402

TZ = X.TZ
ARTIFACTS = {
    "cntv-zh": ROOT / "tmp" / "cntv-tv.json",
    "tvmao-zh": ROOT / "tmp" / "tvmao-tv.json",
    "cnrtv-cn": ROOT / "tmp" / "cnrtv-all.json",
    "cnr-cn": ROOT / "tmp" / "cnr-weekly.json",
    "csztv-cn": ROOT / "tmp" / "csztv-cn" / "x",  # 占位，下面单独定义
}
ARTIFACTS["csztv-cn"] = ROOT / "tmp" / "csztv-tv.json"
TVMAO_CACHE = ROOT / "tmp" / "tvmao-cache"
CNRTV_CACHE = ROOT / "tmp" / "cnrtv-cache"
EXEC_CACHE = ROOT / "tmp" / "exec-cache"
FEEDS = ["cntv-zh", "tvmao-zh", "cnrtv-cn", "cnr-cn", "csztv-cn"]
WHITELIST = X.RULES_DIR / "diff-whitelist.yaml"
FIELDS = ("s", "e", "title")


# ---------- 原始输入 ----------

class AliasTransport(X.Transport):
    """remote_get 改为：先查执行器缓存，再只读复用 adapter 缓存目录（按 url 推断文件名），都不算网络。"""

    def __init__(self, cache_dir, runtime, url_to_file, allow_net=False, **kw):
        super().__init__(cache_dir, runtime, allow_net=True, sleep=lambda _s: None, **kw)   # 本地来源不算联网
        self.net_allowed = allow_net
        self.url_to_file, self.write_cache, self.net_calls = url_to_file, allow_net, 0   # 联网抓到的才落自己的缓存
        self.source = Counter()

    def remote_get(self, url):
        cached = self._read_cache(url)
        if cached:
            self.source["exec-cache"] += 1
            return cached[0], cached[1].get("contentType", "")
        path = self.url_to_file(url)
        if path and path.exists() and path.stat().st_size > 500:
            self.source["adapter-cache"] += 1
            return path.read_bytes(), "text/html; charset=utf-8"
        if not self.net_allowed:
            raise urllib.error.URLError("无原始输入（执行器缓存与 adapter 缓存都没有）")
        self.net_calls += 1
        self.source["network"] += 1
        return super().remote_get(url)


class DictTransport(X.Transport):
    def __init__(self, cache_dir, runtime, pages, **kw):
        super().__init__(cache_dir, runtime, allow_net=True, sleep=lambda _s: None, **kw)
        self.pages, self.write_cache = pages, False

    def remote_get(self, url):
        if url not in self.pages:
            raise urllib.error.URLError("fixture 缺该 url")
        return self.pages[url], "application/json"


def tvmao_cache_file(url):
    m = re.search(r"m\.tvmao\.com/(.+)-w(\d+)\.html$", url)
    return TVMAO_CACHE / f"{m.group(1).replace('/', '_')}-w{m.group(2)}.html" if m else None


def cnrtv_cache_file(url):
    m = re.search(r"cnrtv\.cn/(epg\d+\.html)$", url)
    return CNRTV_CACHE / (re.sub(r"[^0-9a-zA-Z]+", "_", "/" + m.group(1)) + ".html") if m else None


def cache_mtime_today(cache_dir: Path) -> date | None:
    if not cache_dir.exists():
        return None
    mtimes = [p.stat().st_mtime for p in cache_dir.iterdir() if p.is_file()]
    return datetime.fromtimestamp(max(mtimes), TZ).date() if mtimes else None


def infer_today(feed: str) -> date:
    """adapter 产物 / 缓存时间 → adapter 当时使用的 D。"""
    path = ARTIFACTS[feed]
    if path.exists() and feed != "cnrtv-cn":
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            dates = [p["s"][:10] for v in doc.values() for p in (v if isinstance(v, list) else v.get("programmes", []))]
            if dates:
                return max(date.fromisoformat(d) for d in dates) if feed in ("cnr-cn", "csztv-cn") else min(date.fromisoformat(d) for d in dates)
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            pass
    if feed == "tvmao-zh" and TVMAO_CACHE.exists():
        # 文件名 -w<N>：7 天窗口从 D 起连续，最小 N 即 D 的 ISO 周内序号
        weeks = [int(m.group(1)) for m in (re.search(r"-w(\d+)\.html$", p.name) for p in TVMAO_CACHE.iterdir()) if m]
        if weeks:
            return X.monday_of(datetime.now(TZ).date()) + timedelta(days=min(weeks) - 1)
    today = cache_mtime_today({"cnrtv-cn": CNRTV_CACHE}.get(feed, EXEC_CACHE / feed))
    return today or datetime.now(TZ).date()


# ---------- adapter 路径 ----------

def reconstruct_cntv_pages(artifact: dict, rule: dict, today: date) -> dict[str, bytes]:
    """从 tmp/cntv-tv.json 反推每个 (site_id, day) 的接口 JSON（只用于往返对拍）。"""
    key_of = {}
    for key, cid in X.build_mapping(rule)[0].items():
        key_of.setdefault(cid, key)
    by_day: dict[tuple[str, date], list] = {}
    for cid, progs in artifact.items():
        key = key_of.get(cid)
        if not key:
            continue
        for p in progs:
            s = datetime.fromisoformat(p["s"])
            by_day.setdefault((key, s.date()), []).append(
                {"startTime": int(s.timestamp()), "endTime": int(datetime.fromisoformat(p["e"]).timestamp()), "title": p["title"]})
    pages = {}
    for key in X.build_mapping(rule)[0]:                                 # 其余 site_id（同频道或无数据）给空列表
        for i in range(int(rule["requests"]["days"])):
            by_day.setdefault((key, today + timedelta(days=i)), [])
    for (key, d), items in by_day.items():
        url = (rule["requests"]["url"].replace("{key}", key)
               .replace("{date}", d.strftime(rule["requests"].get("date_format", "%Y%m%d"))))
        pages[url] = json.dumps({"data": {key: {"list": items}}}).encode("utf-8")
    return pages


def adapter_tvmao_by_channel(today: date) -> dict[str, list[dict]]:
    """直接调用 adapter 的 parse_day（同一份缓存 HTML），得到 adapter 路径的频道 → 节目。"""
    import tvmao_tv as T
    mapping = json.loads((ROOT / "tmp" / "tvmao-map.json").read_text(encoding="utf-8"))
    out = {}
    for cid, slug in mapping.items():
        progs = []
        for i in range(7):
            day = today + timedelta(days=i)
            f = TVMAO_CACHE / (slug.replace("/", "_") + f"-w{T.week_index(day, today)}.html")
            if f.exists() and f.stat().st_size > 500:
                progs.extend(T.parse_day(f.read_text(encoding="utf-8"), day))
        if progs:
            progs.sort(key=lambda x: x["s"])
            out[cid] = progs
    return out


def adapter_cnrtv_by_key(today: date) -> dict[str, list[dict]]:
    import cnrtv as A
    monday = X.monday_of(today)
    out = {}
    for f in CNRTV_CACHE.glob("*_epg*_html.html"):
        m = re.search(r"_epg(\d+)_html", f.name)
        if not m:
            continue
        try:
            out[m.group(1)] = A.to_programmes(A.parse_week(f.read_text(encoding="utf-8")), monday)
        except Exception as exc:  # noqa: BLE001 —— adapter 对 24:00 这类行会抛 ValueError，对拍要如实记录
            out[m.group(1)] = {"error": f"{type(exc).__name__}: {exc}"}
    return out


# ---------- 差异 ----------

def diff_lists(rule_progs: list[dict], adapter_progs: list[dict]) -> list[dict]:
    """逐条比较：先按 (s, e, title) 做多重集差；数量相同时按 s 排序配对，给出首个不同的字段。"""
    key = lambda p: (p["s"], p["e"], p["title"])  # noqa: E731
    rc, ac = Counter(key(p) for p in rule_progs), Counter(key(p) for p in adapter_progs)
    diffs = [{"kind": "extra", "programme": dict(zip(FIELDS, k)), "n": n} for k, n in (rc - ac).items()]
    diffs += [{"kind": "missing", "programme": dict(zip(FIELDS, k)), "n": n} for k, n in (ac - rc).items()]
    extra_r = sorted((p for p in rule_progs if not ac.get(key(p))), key=lambda p: p["s"])
    extra_a = sorted((p for p in adapter_progs if not rc.get(key(p))), key=lambda p: p["s"])
    for r, a in zip(extra_r, extra_a):
        kind = next((f for f in FIELDS if r[f] != a[f]), "title")
        diffs.append({"kind": kind, "rule": {f: r[f] for f in FIELDS}, "adapter": {f: a[f] for f in FIELDS}})
    return diffs


def load_whitelist() -> dict:
    if not WHITELIST.exists():
        return {}
    doc = X.load_yaml(WHITELIST) or {}
    return doc.get("entries") or {}


def whitelisted(entries: dict, channel: str, kind: str) -> str | None:
    for entry in (entries or {}).values():
        if not isinstance(entry, dict):
            continue
        if entry.get("channel", "*") not in ("*", channel):
            continue
        if entry.get("kind", "*") in ("*", kind):
            return entry.get("reason", "")
    return None


# ---------- 逐源对拍 ----------

def compare_feed(feed: str, today: date, fetch: bool, force: bool, limit: int | None) -> dict:
    rule = X.load_rule(feed)
    runtime = {**X.runtime_of(rule), "throttleMs": 0 if not fetch else X.runtime_of(rule)["throttleMs"]}
    allow_net = fetch and (force or X.pipeline_gate()[0])
    report = {"feed_id": feed, "today": today.isoformat(), "raw": [], "compared": 0, "rule_programmes": 0,
              "adapter_programmes": 0, "diffs": [], "whitelisted": 0, "unexplained": 0, "notes": []}
    adapter: dict[str, list[dict]] = {}
    transport = None
    if feed == "cntv-zh":
        artifact = json.loads(ARTIFACTS[feed].read_text(encoding="utf-8")) if ARTIFACTS[feed].exists() else {}
        if (EXEC_CACHE / feed).exists() and any((EXEC_CACHE / feed).glob("*.body")):
            transport = AliasTransport(EXEC_CACHE / feed, runtime, lambda u: None, allow_net=allow_net)
            report["raw"].append("exec-cache")
        elif allow_net or not artifact:
            transport = AliasTransport(EXEC_CACHE / feed, runtime, lambda u: None, allow_net=allow_net)
            report["raw"].append("network" if allow_net else "none")
        else:
            pages = reconstruct_cntv_pages(artifact, rule, today)
            transport = DictTransport(EXEC_CACHE / feed, runtime, pages)
            report["raw"].append("reconstructed(tmp/cntv-tv.json 反推接口 JSON；只验证解析/映射/归一链路)")
        adapter = artifact
        key_level = "channel_id"
    elif feed == "tvmao-zh":
        transport = AliasTransport(EXEC_CACHE / feed, runtime, tvmao_cache_file, allow_net=allow_net)
        report["raw"].append("adapter-cache(tmp/tvmao-cache 只读)" if TVMAO_CACHE.exists() else "none")
        if ARTIFACTS[feed].exists():
            adapter = json.loads(ARTIFACTS[feed].read_text(encoding="utf-8"))
            report["adapter"] = "tmp/tvmao-tv.json"
        else:
            adapter = adapter_tvmao_by_channel(today)
            report["adapter"] = "adapter 进程内 parse_day(同一份缓存 HTML)；tmp/tvmao-tv.json 尚未产出"
        key_level = "channel_id"
    elif feed == "cnrtv-cn":
        transport = AliasTransport(EXEC_CACHE / feed, runtime, cnrtv_cache_file, allow_net=allow_net)
        report["raw"].append("adapter-cache(tmp/cnrtv-cache 只读)" if CNRTV_CACHE.exists() else "none")
        adapter = adapter_cnrtv_by_key(today)
        report["adapter"] = "adapter 进程内 parse_week/to_programmes(同一份缓存 HTML)"
        if ARTIFACTS[feed].exists():
            counts = {r["eid"]: r.get("programmes", 0) for r in json.loads(ARTIFACTS[feed].read_text(encoding="utf-8"))}
            report["artifact_counts"] = counts
        key_level = "eid"
    elif feed == "cnr-cn":
        transport = AliasTransport(EXEC_CACHE / feed, runtime, lambda u: None, allow_net=allow_net)
        report["raw"].append("exec-cache" if any((EXEC_CACHE / feed).glob("*.body")) else ("network" if allow_net else "none"))
        if ARTIFACTS[feed].exists():
            adapter = {k: v["programmes"] for k, v in json.loads(ARTIFACTS[feed].read_text(encoding="utf-8")).items()}
        report["adapter"] = "tmp/cnr-weekly.json（按页面 href 比较；channel_id 映射另见 notes）"
        key_level = "href"
    else:  # csztv-cn
        transport = AliasTransport(EXEC_CACHE / feed, runtime, lambda u: None, allow_net=allow_net)
        report["raw"].append("exec-cache" if any((EXEC_CACHE / feed).glob("*.body")) else ("network" if allow_net else "none"))
        if ARTIFACTS[feed].exists():
            adapter = json.loads(ARTIFACTS[feed].read_text(encoding="utf-8"))
        report["adapter"] = "tmp/csztv-tv.json"
        key_level = "channel_id"
    result = X.run_feed(rule, today, transport, limit=limit)
    stats = result["stats"]
    rule_side = result["data"] if key_level == "channel_id" else result["by_key"]
    if feed == "cnr-cn" and result["data"]:
        mapped = X.build_mapping(rule)[0]
        names_ok = len(result["data"])
        report["notes"].append(f"name-norm 映射到 {names_ok} 个 channel_id；未映射页面 {len(stats['unmapped_keys'])} 个：{' '.join(stats['unmapped_keys'][:5])}")
    report["stats"] = {k: v for k, v in stats.items() if k not in ("errors", "unmapped_keys")}
    report["stats"]["errors"] = stats["errors"][:10]
    if isinstance(transport, AliasTransport):
        report["raw_source"] = dict(transport.source)
    if stats.get("offline") or stats.get("error"):
        report["notes"].append(f"规则路径有 {stats.get('offline', 0)} 个请求无原始输入 / {stats.get('error', 0)} 个请求失败（见 stats.errors）")
    if not rule_side and adapter and not stats.get("miss") and not transport.source.get("adapter-cache"):
        report["diffs"].append({"kind": "raw-missing", "channel": "*", "n": len(adapter)})
    entries = load_whitelist().get(feed) or {}
    keys = sorted(set(rule_side) | set(adapter))
    failed = getattr(transport, "failed_urls", set())
    plan = result["plan"]
    cid_of = X.build_mapping(rule)[0] if key_level == "channel_id" else {}
    report["not_compared"] = 0
    for key in keys:
        if feed == "cnr-cn" and key not in adapter:
            continue                                                   # 规则多出的页面没有基准，不计
        own = plan if rule["requests"]["per"] == "feed" else \
            ([r for r in plan if (r.key or "") == key] if key_level != "channel_id" else [r for r in plan if cid_of.get(r.key or "") == key])
        if not own:
            report["adapter_unmapped"] = report.get("adapter_unmapped", 0) + 1   # adapter 有、规则映射表没有的键
            continue
        if any(r.url in failed for r in own):
            report["not_compared"] += 1                               # 规则路径缺原始输入：不可比，不计差异也不算 0 diff
            continue
        rp, ap = rule_side.get(key, []), adapter.get(key, [])
        if isinstance(ap, dict):  # adapter 抛错的站点
            report["notes"].append(f"{key}: adapter 抛错 {ap['error']}；规则路径 {len(rp)} 档")
            report["compared"] += 1
            report["rule_programmes"] += len(rp)
            continue
        if feed == "cnrtv-cn" and "artifact_counts" in report and key in report["artifact_counts"]:
            if report["artifact_counts"][key] != len(ap):
                report["notes"].append(f"{key}: 进程内 adapter {len(ap)} 档 vs tmp/cnrtv-all.json {report['artifact_counts'][key]} 档（缓存与产物时间不同）")
        report["compared"] += 1
        report["rule_programmes"] += len(rp)
        report["adapter_programmes"] += len(ap)
        if len(rp) != len(ap):
            report["diffs"].append({"kind": "count", "channel": key, "rule": len(rp), "adapter": len(ap)})
        for d in diff_lists(rp, ap):
            d["channel"] = key
            report["diffs"].append(d)
    for d in report["diffs"]:
        reason = whitelisted(entries, d["channel"], d["kind"])
        if reason:
            d["whitelisted"] = reason
            report["whitelisted"] += 1
        else:
            report["unexplained"] += 1
    report["key_level"] = key_level
    return report


def render(reports: list[dict]) -> str:
    lines = ["| 源 | 原始输入 | adapter 基准 | 已比较键 | 未比较键 | 档数 规则/adapter | 差异 missing/extra/s/e/title/count/raw | 白名单 | 未解释 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in reports:
        c = Counter(d["kind"] for d in r["diffs"])
        lines.append(f"| {r['feed_id']} | {'; '.join(r['raw'])} | {r.get('adapter', '-')} | {r['compared']} | {r.get('not_compared', 0)} | "
                     f"{r['rule_programmes']} / {r['adapter_programmes']} | "
                     f"{c['missing']}/{c['extra']}/{c['s']}/{c['e']}/{c['title']}/{c['count']}/{c['raw-missing']} | "
                     f"{r['whitelisted']} | **{r['unexplained']}** |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="G2-06 对拍：规则路径 vs adapter 路径")
    ap.add_argument("--feeds", default=",".join(FEEDS))
    ap.add_argument("--today", help="D（YYYY-MM-DD）；默认从 adapter 产物 / 缓存时间推断")
    ap.add_argument("--fetch", action="store_true", help="缺原始输入时联网（仍受管线门禁约束）")
    ap.add_argument("--force-fetch", action="store_true", help="越过管线门禁")
    ap.add_argument("--limit", type=int, help="每源最多请求数（调试）")
    ap.add_argument("--json", help="完整报告写入该 JSON 文件")
    ap.add_argument("--details", type=int, default=6, help="每源最多打印多少条差异明细")
    args = ap.parse_args(argv)
    feeds = [f for f in args.feeds.split(",") if f]
    reports = []
    for feed in feeds:
        today = date.fromisoformat(args.today) if args.today else infer_today(feed)
        try:
            reports.append(compare_feed(feed, today, args.fetch, args.force_fetch, args.limit))
        except X.RuleError as exc:
            reports.append({"feed_id": feed, "today": today.isoformat(), "raw": ["-"], "compared": 0, "rule_programmes": 0,
                            "adapter_programmes": 0, "diffs": [{"kind": "raw-missing", "channel": "*", "n": 1}],
                            "whitelisted": 0, "unexplained": 1, "notes": [f"规则错误：{exc}"]})
    print(f"D 推断：{' '.join(f'{r['feed_id']}={r['today']}' for r in reports)}")
    print(render(reports))
    for r in reports:
        for n in r.get("notes", [])[:8]:
            print(f"  [{r['feed_id']}] {n}")
        for d in [d for d in r["diffs"] if "whitelisted" not in d][: args.details]:
            print(f"  [{r['feed_id']}] {d['kind']} {d['channel']}: " + json.dumps({k: v for k, v in d.items() if k not in ('kind', 'channel')}, ensure_ascii=False)[:200])
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(reports, ensure_ascii=False, indent=1), encoding="utf-8")
    bad = sum(r["unexplained"] for r in reports)
    pending = sum(r.get("not_compared", 0) for r in reports)
    print(f"未解释差异合计：{bad}；未比较键（规则路径缺原始输入）：{pending}"
          + ("（未达 0 diff，不得切换到规则路径）" if bad or pending else "（达到 0 diff）"))
    return 0 if bad == 0 and pending == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
