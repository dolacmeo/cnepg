#!/usr/bin/env python3
"""cnepg 采集器：一条命令完成 fetch → merge → quality → bundle → corrections → publish。

按顺序调用仓库里已有的脚本（subprocess，cwd = 仓库根），不改动它们：
  fetch        scripts/run_pipeline.py 步骤表中 crosscheck 之前的步骤：
               cnrtv 枚举/解析（cnrtv_media / cnrtv_regions / cnrtv_batch）、align、cntv、cnr、csztv、tvmao、exec_rules 规则源
  merge        crosscheck（scripts/crosscheck_kuke31.py）+ build（scripts/build_unified.py 合并出片 site/）
  quality      scripts/check_quality.py（硬断言，任一失败 → 退出码 4）
  bundle       scripts/build_bundle.py --date D → dist/bundle/<D>/（窗口 D-1 + D，含 checksums / coverage）
  corrections  scripts/apply_corrections.py --date D（昨日回扑，append-only）
  publish      scripts/archive_release.py --date D [--prune]（GitHub Release：日版 d<yyyymmdd>、最新 latest；周/月/年版由 release-*.yml 生成）

步骤表直接从 scripts/run_pipeline.py 读取（STEPS），新增源只改那边；读取失败时退回本文件内的副本。
不可达的源：抓取步失败或产物为空时，回滚到抓取前的旧产物（来自 /cache 缓存卷或上一次运行），记入摘要后继续，
不中断；合并对缺失的源按「无数据」处理。--strict-fetch 可改为任一抓取步失败即停。
连通性摘要：逐源成败来自 manifest.merge.ruleSources 与 data/raw/<feed>/<D>.meta.json（exec_rules 写），
适配器源（cntv-zh / cnr-cn / csztv-cn / tvmao-zh / cnrtv-cn）来自抓取步的退出码与产物检查。

用法：
  python collector/cli.py                                   # D = 今天（Asia/Shanghai），全流程
  python collector/cli.py --date YYYY-MM-DD --skip-fetch --skip-publish
  python collector/cli.py --proxy http://127.0.0.1:7897 --prune
退出码（与 scripts/daily_run.py 一致）：0 成功；2 参数/预检失败；3 抓取或合并失败；4 质量门失败；
5 bundle 失败；6 发布失败；7 修正链路失败。
环境变量：GITHUB_TOKEN（发布）、CNEPG_REPO（默认 dolacmeo/cnepg）、CNRTINFOS_PATH、CNEPG_*（见 paths.py）。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths as P  # noqa: E402

TZ = timezone(timedelta(hours=P.TZ_HOURS))
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_FETCH = 3
EXIT_QUALITY = 4
EXIT_BUNDLE = 5
EXIT_PUBLISH = 6
EXIT_CORRECTIONS = 7
STAGE_EXIT = {"fetch": EXIT_FETCH, "merge": EXIT_FETCH, "quality": EXIT_QUALITY,
              "bundle": EXIT_BUNDLE, "corrections": EXIT_CORRECTIONS, "publish": EXIT_PUBLISH}

# scripts/run_pipeline.py 的步骤表副本：读取失败时使用（顺序与联网标记须与那边一致）
FALLBACK_STEPS = [
    ("cnrtv_media", "scripts/cnrtv_media_all.py", True),
    ("cnrtv_regions", "scripts/cnrtv_enumerate_regions.py", True),
    ("cnrtv_batch", "scripts/adapters/cnrtv_batch.py", True),
    ("align", "scripts/align_channels.py", False),
    ("cntv", "scripts/adapters/cntv_tv.py", True),
    ("cnr", "scripts/adapters/cnr.py", True),
    ("csztv", "scripts/adapters/csztv.py", True),
    ("tvmao", "scripts/adapters/tvmao_tv.py", True),
    ("rules", "scripts/exec_rules.py --feed rthk-hk --feed tvb-hk --feed mytvsuper-hk --feed pts-tw --feed cts-tw "
              "--feed kuke31-xmltv --feed gdtv-cn --feed hebtv-cn --feed sxrtv-cn --feed ximalaya-radio --force-fetch", True),
    ("crosscheck", "scripts/crosscheck_kuke31.py", False),
    ("build", "scripts/build_unified.py", False),
    ("search", "scripts/build_search_index.py", False),
    ("quality", "scripts/check_quality.py", False),
    ("xmltv", "scripts/export_xmltv.py", False),
]
MERGE_STEPS = ("crosscheck", "build", "search")   # search：build 之后生成 site/all.json（随 bundle 分发）
QUALITY_STEPS = ("quality",)
EXPORT_STEPS = ("xmltv", "xmltv-dtd")   # dist/guide.xml 不进归档：导出与它的 DTD 校验默认不跑，--export-xmltv 开启

# 抓取步的产物（仓库相对路径）：步骤后检查，失败/为空则回滚到抓取前的备份
ARTIFACTS = {
    "cnrtv_media": "tmp/cnrtv-media-all.json",
    "cnrtv_regions": "tmp/cnrtv-extra-stations.json",
    "cnrtv_batch": "tmp/cnrtv-all.json",
    "align": "rules/cnrtv-channel-map.tsv",   # 实际位置随规则根（CNEPG_RULES_DIR / --rules-dir），见 artifact_path()
    "cntv": "tmp/cntv-tv.json",
    "cnr": "tmp/cnr-weekly.json",
    "csztv": "tmp/csztv-tv.json",
    "tvmao": "tmp/tvmao-tv.json",
}
SOURCE_OF_STEP = {
    "cnrtv_media": "cnrtv-cn", "cnrtv_regions": "cnrtv-cn", "cnrtv_batch": "cnrtv-cn", "align": "cnrtv-cn",
    "cntv": "cntv-zh", "cnr": "cnr-cn", "csztv": "csztv-cn", "tvmao": "tvmao-zh",
}
ADAPTER_FEEDS = ("cnr-cn", "cntv-zh", "csztv-cn", "tvmao-zh", "cnrtv-cn")   # 走 tmp/ 适配器产物；build_unified 不读它们的 data/raw
CACHE_EXCLUDE_PREFIXES = ("archive-", "bundle-check-")   # tmp/ 下的大临时目录，不进缓存卷


# ---------- 参数与步骤 ----------
def today_str(now: datetime | None = None) -> str:
    return (now or datetime.now(TZ)).astimezone(TZ).date().isoformat()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="collector/cli.py", description="cnepg 采集器：fetch → merge → quality → bundle → corrections → publish")
    ap.add_argument("--date", help="D（YYYY-MM-DD），默认今天（Asia/Shanghai）；作用于 bundle / corrections / publish 与运行摘要")
    ap.add_argument("--skip-fetch", action="store_true", help="跳过所有联网抓取步，只用已有 tmp/ 与 data/raw/ 产物出片")
    ap.add_argument("--skip-publish", action="store_true", help="不发布 Release")
    ap.add_argument("--prune", action="store_true", help="发布后把日版 release 滚动到只保留最近 7 天（月封存不删）")
    ap.add_argument("--skip-monthly", action="store_true", help="兼容参数：月版改由 release-monthly.yml 的 build_period_release.py 生成，不再逐日追加")
    ap.add_argument("--proxy", default=None,
                    help="HTTP(S) 代理，如 http://127.0.0.1:7897；默认取 ops.json 的 proxy，传空串关闭。端口可达才注入 HTTPS_PROXY/HTTP_PROXY")
    ap.add_argument("--rules-dir", default=None, help="源与规则根目录（含 rules/ sources/ schema/ 与 upstream-*.tsv 等映射表），默认 rules/（环境变量 CNEPG_RULES_DIR）")
    ap.add_argument("--strict-fetch", action="store_true", help="任一抓取步失败即退出（默认：保留旧产物、记录后继续）")
    ap.add_argument("--export-xmltv", action="store_true", help="合并后再跑 scripts/export_xmltv.py 导出 dist/guide.xml（默认不跑）")
    ap.add_argument("--no-cache", action="store_true", help="不与缓存卷（/cache）同步 tmp/")
    ap.add_argument("--no-out", action="store_true", help="不把 bundle 与运行摘要复制到产物卷（/out）")
    args = ap.parse_args(argv)
    if args.date:
        try:
            date.fromisoformat(args.date)
        except ValueError:
            ap.error(f"--date 须为 YYYY-MM-DD：{args.date!r}")
    return args


def phase_of(name: str) -> str:
    if name in MERGE_STEPS:
        return "merge"
    if name in QUALITY_STEPS:
        return "quality"
    if name in EXPORT_STEPS:
        return "export"
    return "fetch"


def load_steps(scripts_dir: Path) -> tuple[list[tuple], str]:
    """读取 scripts/run_pipeline.py 的 STEPS（不改它）；读不到就用内置副本。返回 (步骤表, 来源说明)。"""
    path = Path(scripts_dir) / "run_pipeline.py"
    if path.exists():
        try:
            spec = importlib.util.spec_from_file_location("cnepg_run_pipeline", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
            steps = [tuple(s) for s in mod.STEPS]
            for s in steps:
                if len(s) != 3 or not isinstance(s[0], str) or not isinstance(s[1], str) or not isinstance(s[2], bool):
                    raise ValueError(f"STEPS 条目形状不对：{s!r}")
            return steps, "scripts/run_pipeline.py"
        except Exception as exc:  # noqa: BLE001 —— 读不到就退回副本，原因写进摘要
            return list(FALLBACK_STEPS), f"built-in copy（读取 {path.name} 失败：{exc.__class__.__name__}: {exc}）"
    return list(FALLBACK_STEPS), "built-in copy（scripts/run_pipeline.py 不存在）"


def build_plan(steps: list[tuple], args: argparse.Namespace, D: str) -> list[dict]:
    """把步骤表 + 收尾三步展开成执行计划（顺序即执行顺序）。skip=True 的条目只记录不执行。"""
    plan: list[dict] = []
    for name, script, is_fetch in steps:
        phase = phase_of(name)
        reason = None
        if phase == "fetch" and args.skip_fetch and is_fetch:
            reason = "skip-fetch"
        elif phase == "export" and not args.export_xmltv:
            reason = "export-xmltv-off"
        plan.append({"phase": phase, "name": name, "script": script, "is_fetch": is_fetch,
                     "artifact": ARTIFACTS.get(name), "source": SOURCE_OF_STEP.get(name), "skip": reason})
    extra = [
        ("bundle", f"scripts/build_bundle.py --date {D}"),
        ("corrections", f"scripts/apply_corrections.py --date {D}"),
        ("publish", f"scripts/archive_release.py --date {D}"
                    + (" --prune" if args.prune else "") + (" --skip-monthly" if args.skip_monthly else "")),
    ]
    reasons = {"publish": "skip-publish" if args.skip_publish else None}
    for name, script in extra:
        plan.append({"phase": name, "name": name, "script": script, "is_fetch": False,
                     "artifact": None, "source": None, "skip": reasons.get(name)})
    return plan


def rule_feeds(plan: list[dict]) -> list[str]:
    """exec_rules 步骤里的 --feed 列表（规则源 id）。"""
    out = []
    for item in plan:
        if item["name"] != "rules":
            continue
        parts = item["script"].split()
        for i, tok in enumerate(parts):
            if tok == "--feed" and i + 1 < len(parts):
                out.append(parts[i + 1])
    return out


# ---------- 代理 ----------
def proxy_reachable(url: str, timeout: float = 2.0) -> bool:
    """只做 TCP 连通判断（与 scripts/daily_run.py 一致）：能建连即视为可达。"""
    try:
        u = urlparse(url)
        if not u.hostname:
            return False
        port = u.port or (443 if u.scheme == "https" else 80)
        with socket.create_connection((u.hostname, port), timeout=timeout):
            return True
    except OSError:
        return False


def resolve_proxy(arg: str | None, ops_json: Path | None, reachable=proxy_reachable) -> dict:
    """决定是否注入代理：--proxy 优先（空串 = 关闭），否则 ops.json 的 proxy；可达才注入。"""
    if arg is not None:
        url = arg.strip()
        source = "--proxy"
    else:
        url = ""
        source = "ops.json"
        if ops_json and Path(ops_json).exists():
            try:
                url = str(json.loads(Path(ops_json).read_text(encoding="utf-8")).get("proxy") or "").strip()
            except (OSError, ValueError):
                url = ""
    if not url:
        return {"configured": False, "url": None, "source": source, "reachable": None, "injected": False}
    ok = bool(reachable(url))
    return {"configured": True, "url": url, "source": source, "reachable": ok, "injected": ok}


def build_env(base: dict | None, proxy: dict, rules_root: Path | None) -> dict:
    env = dict(os.environ if base is None else base)
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        env.pop(k, None)
    if proxy.get("injected"):
        env["HTTPS_PROXY"] = env["HTTP_PROXY"] = proxy["url"]
    env.setdefault(P.ENV_REPO, P.DEFAULT_REPO)
    env["PYTHONIOENCODING"] = "utf-8"
    if rules_root is not None:
        env[P.ENV_RULES_DIR] = str(rules_root)
    return env


# ---------- 日志与子进程 ----------
class Log:
    """同时写 stdout 与 logs/<文件> 的简单日志；子进程输出直接追加到同一文件。"""

    def __init__(self, path: Path, echo: bool = True):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a", encoding="utf-8")
        self.echo = echo

    def __call__(self, msg: str) -> None:
        line = f"[{datetime.now(TZ).isoformat(timespec='seconds')}] {msg}"
        if self.echo:
            print(line, flush=True)
        self.fh.write(line + "\n")
        self.fh.flush()

    def section(self, title: str) -> None:
        self.fh.write(f"\n===== {datetime.now(TZ).isoformat(timespec='seconds')} {title} =====\n")
        self.fh.flush()

    def close(self) -> None:
        self.fh.close()


def run_cmd(cmd: list[str], cwd: Path, log: Log, env: dict, capture: bool = False) -> dict:
    """运行一个脚本（cwd=仓库根）；默认把输出流进日志文件，capture=True 时抓取输出（发布步要解析 JSON）。"""
    t0 = time.time()
    log("$ " + " ".join(cmd))
    if capture:
        proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        log.fh.write((proc.stdout or "") + (proc.stderr or ""))
        log.fh.flush()
        out = proc.stdout or ""
    else:
        proc = subprocess.run(cmd, cwd=str(cwd), env=env, stdout=log.fh, stderr=subprocess.STDOUT)
        out = ""
    return {"rc": proc.returncode, "secs": round(time.time() - t0, 1), "stdout": out}


# ---------- 产物守卫（不可达的源保留旧产物） ----------
def artifact_ok(path: Path) -> tuple[bool, str]:
    """产物是否「有意义」：存在、非空；JSON 不能是空对象/空数组，周表列表至少一条有节目；TSV 至少一行数据。"""
    if not path.exists() or path.stat().st_size == 0:
        return False, "missing or empty"
    try:
        if path.suffix == ".json":
            obj = json.loads(path.read_text(encoding="utf-8"))
            if not obj:
                return False, "empty json"
            if isinstance(obj, list) and not any(isinstance(i, dict) and i.get("programmes") for i in obj):
                return False, "no programmes"
        elif path.suffix == ".tsv":
            if not [l for l in path.read_text(encoding="utf-8").splitlines()[1:] if l.strip()]:
                return False, "header only"
    except (OSError, ValueError) as exc:
        return False, f"unreadable: {exc.__class__.__name__}"
    return True, f"{path.stat().st_size} B"


def same_text_modulo_eol(a: Path, b: Path) -> bool:
    """两个文本文件是否只差换行符（容器里写 LF、Windows 上写 CRLF；入库文件不该因此显示为改动）。"""
    try:
        return a.read_bytes().replace(b"\r\n", b"\n") == b.read_bytes().replace(b"\r\n", b"\n")
    except OSError:
        return False


def artifact_path(paths: P.Paths, rel: str) -> Path:
    """步骤产物的实际位置：align 的对齐表在规则根下（随 CNEPG_RULES_DIR / --rules-dir），其余按仓库相对路径。"""
    if rel == ARTIFACTS["align"]:
        return paths.channel_map
    return paths.artifact(rel)


def backup_artifact(paths: P.Paths, name: str) -> Path | None:
    src = artifact_path(paths, ARTIFACTS[name])
    if not src.exists():
        return None
    dst = paths.backup_dir / name / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return dst


def restore_artifact(paths: P.Paths, name: str, backup: Path | None) -> bool:
    if backup is None or not backup.exists():
        return False
    dst = artifact_path(paths, ARTIFACTS[name])
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(backup, dst)
    return True


def execute(plan: list[dict], paths: P.Paths, log: Log, env: dict, strict_fetch: bool = False) -> tuple[list[dict], str]:
    """按计划执行。返回 (每步结果, 失败阶段或 "ok")。抓取步失败保留旧产物后继续；其他阶段失败即停。"""
    results: list[dict] = []
    stage = "ok"
    if paths.backup_dir.exists():
        shutil.rmtree(paths.backup_dir)
    for item in plan:
        res = {k: item[k] for k in ("phase", "name", "source", "skip", "is_fetch")}
        if item["skip"]:
            res.update(status="skipped", rc=None, secs=0, note=item["skip"])
            log(f"[{item['phase']}] {item['name']}: skipped ({item['skip']})")
            results.append(res)
            continue
        log(f"[{item['phase']}] {item['name']} …")
        log.section(f"{item['phase']} / {item['name']}")
        backup = backup_artifact(paths, item["name"]) if item["phase"] == "fetch" and item["artifact"] else None
        res["cmd"] = [sys.executable, *item["script"].split()]
        r = run_cmd(res["cmd"], paths.root, log, env, capture=(item["phase"] == "publish"))
        res.update(rc=r["rc"], secs=r["secs"], status="ok" if r["rc"] == 0 else "failed", note="")
        if item["phase"] == "fetch" and item["artifact"]:
            ok, detail = artifact_ok(artifact_path(paths, item["artifact"]))
            if r["rc"] != 0 or not ok:
                if restore_artifact(paths, item["name"], backup):
                    res["status"], res["note"] = "stale", f"kept old artifact ({detail})"
                else:
                    res["status"], res["note"] = "failed", detail
                    if r["rc"] == 0 and not ok:
                        artifact_path(paths, item["artifact"]).unlink(missing_ok=True)   # 丢掉空产物，别让下游拿空数据出片
                        res["note"] += "; empty artifact discarded"
            elif backup is not None and same_text_modulo_eol(backup, artifact_path(paths, item["artifact"])):
                restore_artifact(paths, item["name"], backup)      # 内容没变：保留原文件字节（Windows 下 CRLF 不被改成 LF）
                res["note"] = "unchanged; kept original bytes"
        if item["phase"] == "publish" and r["stdout"]:
            for line in reversed([l for l in r["stdout"].splitlines() if l.strip()]):
                try:
                    res["output"] = json.loads(line)
                    break
                except ValueError:
                    continue
        log(f"       {res['status']}" + (f" rc={res['rc']}" if res["rc"] else "") + f" ({r['secs']}s)" + (f" — {res['note']}" if res["note"] else ""))
        results.append(res)
        if res["status"] == "failed" and (item["phase"] != "fetch" or strict_fetch):
            stage = item["phase"]
            break
    return results, stage


# ---------- 连通性：逐源成败 ----------
def _status_from_steps(items: list[dict]) -> str:
    fetch = [r for r in items if r.get("is_fetch", True)] or items   # 只看联网步：离线步（align）跑了不代表抓到了数据
    sts = [r["status"] for r in fetch]
    if not sts or all(s == "skipped" for s in sts):
        return "skipped"
    if "failed" in sts:
        return "failed"
    if "stale" in sts:
        return "stale"
    return "ok"


def rule_source_rows(paths: P.Paths, D: str, feeds: list[str], since: datetime | None = None) -> list[dict]:
    """规则源：读 data/raw/<feed>/<D>.meta.json（exec_rules 写）。无当日文件 → 旧产物（stale）或缺失；
    since（本次运行开始时刻）给出时，meta.generatedAt 早于它的文件也算 stale —— 同日重跑失败时 exec_rules 不写新文件，
    留下的是更早一次运行的产物。"""
    rows = []
    folders = {p.name: p for p in paths.raw.glob("*") if p.is_dir()} if paths.raw.exists() else {}
    wanted = {f for f in feeds if f not in ADAPTER_FEEDS}                       # 适配器源另有一张表
    with_data = {f for f, p in folders.items() if f not in ADAPTER_FEEDS and any(p.glob("*.json"))}
    for feed in sorted(wanted | with_data):
        folder = folders.get(feed)
        data_p, meta_p = (folder / f"{D}.json", folder / f"{D}.meta.json") if folder else (None, None)
        row = {"id": feed, "kind": "rule", "status": "missing", "requests": 0, "hit": 0, "stale": 0, "error": 0,
               "offline": 0, "breakerSkip": 0, "channels": 0, "programmes": 0, "errors": [], "dataDate": None}
        older = sorted(p.stem for p in folder.glob("*.json") if not p.name.endswith(".meta.json")) if folder else []
        fresh = True
        if meta_p and meta_p.exists():
            try:
                m = json.loads(meta_p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                m = {}
            if since is not None:
                try:
                    # meta.generatedAt 由 exec_rules 截断到秒；since 带微秒，同一秒内写出会被误判为旧产物
                    fresh = datetime.fromisoformat(str(m.get("generatedAt"))) >= since.replace(microsecond=0)
                except ValueError:
                    fresh = False
            for k_src, k_dst in (("requests", "requests"), ("hit", "hit"), ("stale", "stale"), ("error", "error"),
                                 ("offline", "offline"), ("skipped-breaker", "breakerSkip"), ("channels", "channels"),
                                 ("programmes", "programmes")):
                row[k_dst] = m.get(k_src, 0) or 0
            row["errors"] = [str(e) for e in (m.get("errors") or [])[:3]]
        if data_p is not None and data_p.exists():
            row["dataDate"] = D
            failed_requests = row["error"] or row["offline"] or row["breakerSkip"]
            if not fresh:
                row["status"] = "stale"          # 本次运行没有新产出：保留更早一次运行（或更早一天）的产物
            elif failed_requests:
                row["status"] = "degraded" if (row["hit"] or row["stale"] or row["programmes"]) else "failed"
            else:
                row["status"] = "ok"
        elif older:
            row["dataDate"], row["status"] = older[-1], "stale"
        elif folder is not None and meta_p and meta_p.exists() and (row["error"] or row["offline"]):
            row["status"] = "failed"
        rows.append(row)
    return rows


def collect_sources(paths: P.Paths, D: str, plan: list[dict], results: list[dict], since: datetime | None = None) -> list[dict]:
    """逐源成败：适配器源看抓取步；规则源看 meta；两者都补上 site/manifest.json 的入片统计。"""
    manifest: dict = {}
    mp = paths.site / "manifest.json"
    if mp.exists():
        try:
            manifest = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = {}
    by_source = (manifest.get("coverage") or {}).get("bySource") or {}
    rule_meta = ((manifest.get("merge") or {}).get("ruleSources")) or {}
    rows = []
    by_name = {r["name"]: r for r in results}
    for src in sorted({it["source"] for it in plan if it.get("source")}):
        items = [by_name[it["name"]] for it in plan if it.get("source") == src and it["name"] in by_name]
        rows.append({"id": src, "kind": "adapter", "status": _status_from_steps(items),
                     "inOutput": by_source.get(src, 0), "steps": {r["name"]: r["status"] for r in items}})
    rules_ran = by_name.get("rules", {}).get("status") != "skipped"
    for row in rule_source_rows(paths, D, rule_feeds(plan), since=since if rules_ran else None):
        if not rules_ran:
            row["status"] = "skipped"                              # 没抓取就不计成败、不动连续失败计数
        meta = rule_meta.get(row["id"]) or {}
        row["inOutput"] = meta.get("inOutput", 0)
        row["priority"] = meta.get("priority")
        row["publishable"] = meta.get("publishable")
        row["merge"] = {k: v for k, v in meta.items() if k not in ("inOutput", "priority", "publishable", "fillOnly")}
        rows.append(row)
    return rows


def update_source_state(state_path: Path, rows: list[dict], now: datetime) -> dict:
    """连续失败计数：failed / stale / missing +1；ok / degraded 清零；skipped 不变。≥2 次在摘要里标红。"""
    state = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
    for row in rows:
        s = dict(state.get(row["id"]) or {})
        if row["status"] in ("failed", "stale", "missing"):
            s["consecutiveFailures"] = int(s.get("consecutiveFailures", 0)) + 1
        elif row["status"] in ("ok", "degraded"):
            s["consecutiveFailures"] = 0
            s["lastSuccessAt"] = now.isoformat(timespec="seconds")
        s["lastStatus"] = row["status"]
        s["lastRunAt"] = now.isoformat(timespec="seconds")
        state[row["id"]] = s
        row["consecutiveFailures"] = s.get("consecutiveFailures", 0)
        row["lastSuccessAt"] = s.get("lastSuccessAt")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    return state


# ---------- 摘要 ----------
def _md_escape(v) -> str:
    return str(v).replace("|", "\\|")


def render_markdown(run: dict) -> str:
    cov = run.get("coverage") or {}
    ok = run["rc"] == 0
    lines = [f"## cnepg collect {run['D']} — {'✅ 成功' if ok else '❌ 失败'}（rc={run['rc']}, stage={run['stage']}）", "",
             f"- 运行：{run['startedAt']} → {run['finishedAt']}（{run['durationSec']}s）· 步骤表：{run['stepsSource']}",
             f"- 代理：{_proxy_text(run.get('proxy'))}", ""]
    if cov:
        lines += ["### 覆盖（dist/bundle/" + run["D"] + "/coverage.json）", "", "| 指标 | 值 |", "|---|---|",
                  f"| 规范频道 attempted | {cov.get('attempted', '—')} |",
                  f"| 有节目 withDataAnyFace | {cov.get('withDataAnyFace', '—')} |",
                  f"| 公开面 publishable | {cov.get('publishable', '—')} |",
                  f"| 节目档数（按源合计） | {sum((cov.get('bySourceProgrammes') or {}).values())} |",
                  f"| 仅收集面频道 | {len(cov.get('collectionOnly') or [])} |", ""]
        by_ch = cov.get("bySourceChannels") or {}
        if by_ch:
            lines += ["| 来源 | 入片频道数 |", "|---|---|"] + [f"| {k} | {v} |" for k, v in by_ch.items()] + [""]
    elif run["stage"] in ("bundle", "corrections", "publish", "ok"):
        lines += ["### 覆盖", "", "（未找到 coverage.json）", ""]
    lines += ["### 各源成败", "", "| 源 | 类型 | 状态 | 入片档数 | 频道 | 请求 hit/stale/err/offline/breaker | 连续失败 | 备注 |",
              "|---|---|---|---|---|---|---|---|"]
    for s in run["sources"]:
        mark = "🔴 " if s.get("consecutiveFailures", 0) >= 2 else ""
        if s["kind"] == "rule":
            req = f"{s['requests']} / {s['hit']} / {s['stale']} / {s['error']} / {s['offline']} / {s['breakerSkip']}"
            note = f"数据日期 {s['dataDate'] or '—'}" if s["dataDate"] else "无原始输入"
            if s.get("errors"):
                note += "；" + _md_escape(s["errors"][0])[:80]
            ch = s["channels"]
        else:
            req = "—"
            note = _md_escape(", ".join(f"{k}:{v}" for k, v in (s.get("steps") or {}).items()))
            ch = s.get("inOutput", 0)
        lines.append(f"| {mark}{s['id']} | {s['kind']} | {s['status']} | {s.get('inOutput', 0)} | {ch} | {req} | "
                     f"{s.get('consecutiveFailures', 0)} | {note} |")
    lines += ["", "### 步骤", "", "| 阶段 | 步骤 | 状态 | rc | 秒 | 备注 |", "|---|---|---|---|---|---|"]
    for r in run["steps"]:
        lines.append(f"| {r['phase']} | {r['name']} | {r['status']} | {'' if r['rc'] is None else r['rc']} | {r['secs']} | {_md_escape(r.get('note') or '')} |")
    if run.get("release"):
        lines += ["", f"Release：{run['release'].get('release') or run['release'].get('tag') or run['release']}", ""]
    return "\n".join(lines) + "\n"


def _proxy_text(p: dict | None) -> str:
    if not p or not p.get("configured"):
        return "未配置（直连）"
    if not p.get("reachable"):
        return f"已配置 {p['url']}（{p.get('source')}）但端口不可达 → 不注入，直连"
    return f"已注入 {p['url']}（{p.get('source')}）"


# ---------- 缓存卷 / 产物卷 ----------
def _excluded(rel: Path) -> bool:
    return rel.parts[0].startswith(CACHE_EXCLUDE_PREFIXES)


def sync_cache(paths: P.Paths, mode: str) -> dict:
    """restore：缓存卷 → tmp/，只补 tmp/ 里没有的文件（上一版产物）；persist：tmp/ → 缓存卷，补缺 + 覆盖更新的。"""
    if paths.cache_dir is None:
        return {"mode": mode, "skipped": "no cache dir"}
    if os.path.ismount(paths.tmp):
        return {"mode": mode, "skipped": "tmp is a mount"}
    src, dst = ((paths.cache_dir / "tmp", paths.tmp) if mode == "restore" else (paths.tmp, paths.cache_dir / "tmp"))
    if not src.exists():
        return {"mode": mode, "copied": 0}
    n = 0
    for f in src.rglob("*"):
        if not f.is_file() or _excluded(f.relative_to(src)):
            continue
        t = dst / f.relative_to(src)
        if mode == "restore" and t.exists():
            continue
        if t.exists() and t.stat().st_mtime >= f.stat().st_mtime:
            continue
        t.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, t)
        n += 1
    return {"mode": mode, "copied": n}


def copy_outputs(paths: P.Paths, D: str) -> list[str]:
    """把 dist/bundle/<D>/、run-<D>.json、summary-<D>.md 复制到产物卷（/out），供不挂仓库的消费者取用。"""
    if paths.out_dir is None:
        return []
    copied = []
    src = paths.bundle_dir(D)
    if (src / "manifest.json").exists():
        dst = paths.out_dir / "bundle" / D
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        copied.append(f"bundle/{D}/")
    for p in (paths.run_json(D), paths.summary_md(D)):
        if p.exists():
            paths.out_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, paths.out_dir / p.name)
            copied.append(p.name)
    return copied


# ---------- 主流程 ----------
def preflight(args: argparse.Namespace, paths: P.Paths) -> list[str]:
    errs = []
    if not (paths.scripts / "run_pipeline.py").exists():
        errs.append(f"仓库根下没有 scripts/run_pipeline.py：{paths.root}（可用 CNEPG_ROOT 指定仓库根）")
    if not paths.registry.exists() and not paths.cdn_base:
        # 本地没检出且关闭了回落（CNRTINFOS_CDN 置空）才算预检失败；开着回落时取数阶段自行下载
        errs.append(f"频道名录锚点不存在：{paths.registry}（把 cnrtinfos 挂到 /cnrtinfos、设 CNRTINFOS_PATH，"
                    "或设 CNRTINFOS_CDN 从 CDN 回落）")
    if args.rules_dir:
        for sub in ("rules", "sources"):
            if not (paths.rules_root / sub).is_dir():
                errs.append(f"--rules-dir 下没有 {sub}/：{paths.rules_root}")
    return errs


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    paths = P.from_env(rules_root=args.rules_dir)
    if args.no_cache:
        paths = P.Paths(**{**paths.__dict__, "cache_dir": None})
    if args.no_out:
        paths = P.Paths(**{**paths.__dict__, "out_dir": None})
    errs = preflight(args, paths)
    if errs:
        for e in errs:
            print(f"preflight: {e}", file=sys.stderr)
        return EXIT_USAGE

    D = args.date or today_str()
    started = datetime.now(TZ)
    log = Log(paths.log_file(D))
    log(f"collector start D={D} root={paths.root} rules={paths.rules_root} repo={os.environ.get(P.ENV_REPO, P.DEFAULT_REPO)}"
        f" token={'set' if os.environ.get(P.ENV_TOKEN) else 'missing'}")
    proxy = resolve_proxy(args.proxy, paths.ops_json)
    log(f"proxy: {_proxy_text(proxy)}")
    if not args.skip_publish and not os.environ.get(P.ENV_TOKEN):
        log("warn: 未设置 GITHUB_TOKEN，archive_release.py 只会打印发布计划（dry-run）")
    env = build_env(None, proxy, paths.rules_root)
    steps, steps_source = load_steps(paths.scripts)
    log(f"steps: {len(steps)} from {steps_source}")
    plan = build_plan(steps, args, D)
    if not args.no_cache:
        log(f"cache: {sync_cache(paths, 'restore')}")

    try:
        results, stage = execute(plan, paths, log, env, strict_fetch=args.strict_fetch)
    finally:
        log.close()
    log = Log(paths.log_file(D))
    rc = STAGE_EXIT.get(stage, EXIT_FETCH) if stage != "ok" else EXIT_OK

    sources = collect_sources(paths, D, plan, results, since=started)
    finished = datetime.now(TZ)
    update_source_state(paths.source_state(), sources, finished)
    coverage = {}
    cov_p = paths.bundle_dir(D) / "coverage.json"
    if cov_p.exists():
        try:
            coverage = json.loads(cov_p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            coverage = {}
    release = next((r.get("output") for r in results if r["name"] == "publish" and r.get("output")), None)
    run = {"schema": "cnepg/collector-run/v1", "D": D, "startedAt": started.isoformat(timespec="seconds"),
           "finishedAt": finished.isoformat(timespec="seconds"), "durationSec": round((finished - started).total_seconds(), 1),
           "rc": rc, "stage": stage, "stepsSource": steps_source, "proxy": proxy, "rulesRoot": str(paths.rules_root),
           "steps": results, "sources": sources, "coverage": coverage, "release": release,
           "log": paths.log_file(D).relative_to(paths.root).as_posix()}
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    paths.run_json(D).write_text(json.dumps(run, ensure_ascii=False, indent=1), encoding="utf-8")
    paths.summary_md(D).write_text(render_markdown(run), encoding="utf-8")
    if not args.no_cache:
        log(f"cache: {sync_cache(paths, 'persist')}")
    copied = copy_outputs(paths, D)
    if copied:
        log(f"out: copied {copied} -> {paths.out_dir}")
    log(f"done rc={rc} stage={stage} summary={paths.summary_md(D).relative_to(paths.root).as_posix()} log={run['log']}")
    log.close()
    print(json.dumps({"ok": rc == 0, "rc": rc, "stage": stage, "D": D, "log": run["log"],
                      "summary": paths.summary_md(D).relative_to(paths.root).as_posix()}, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
