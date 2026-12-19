#!/usr/bin/env python3
"""把 bundle 目录归档到 GitHub Release（标签体系见 scripts/release_tags.py）。

  目录：默认 dist/bundle/<D>（内部布局）；--bundle-dir 可指向别处，如 Actions 从 a 分支检出的内容（对外布局 a-v1）。
  对外布局直接归档；内部布局先用 publish_bundle_branch.to_public_layout 转成对外布局，因此两种入口产出的资产一致。

  日版   tag d<yyyymmdd>   资产：e.xml.gz（当日）、e.xml、e-1.xml.gz、coverage/manifest/checksums/corrections.json、
                            site-<yyyymmdd>.tar.gz（c/、d/、a.json、s.json，对外布局）；
                            server-data-<yyyymmdd>.tar.gz（内部布局：site/index.json、site/ch、site/d、manifest.json、checksums.json，
                            顶层目录 <D>/，服务端用 CNEPG_BUNDLE_DIRS 指向它即可运行；对外布局入口由 to_internal_layout 还原）；
                            --package-dir 里的 cnepg-server-<os>-<arch>.zip 与 rules.zip（可运行程序包，见 release-bin.yml）。
                            不在该集合里的旧资产会被清掉。
  最新   tag latest（名称「最新节目单」）资产：e.xml.gz、e.xml、a.json + 当日的 server-data 与程序包；每天覆盖同名资产，
         并 PATCH make_latest=true，使 releases/latest/download/<资产> 永远指向它。
  旧标签 自动改名：bundle-<D> → d<yyyymmdd>，archive-<YYYY-MM> → m<yyyymm01>（并删掉改名前遗留的 guide-d0.xml.gz、guide.xml.gz）；
         新标签已存在时删除重复的旧 Release。
  滚动   --prune：按类型分别清理（日 7、周 4、月 12），年版与 latest 不删；周/月/年版由 build_period_release.py 生成。
凭据：环境变量 GITHUB_TOKEN（权限 Contents 读写）。缺失或 --dry-run 时只打印计划，不发请求。
仓库：CNEPG_REPO；缺省读 GITHUB_REPOSITORY（Actions 自带），再退回 dolacmeo/cnepg。
用法：python scripts/archive_release.py [--date D] [--bundle-dir DIR] [--package-dir DIR] [--dry-run] [--prune] [--skip-latest]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tarfile
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_tags import LATEST_TAG, KIND_NAMES, plan_prune, parse_legacy, parse_tag, tag as make_tag  # noqa: E402
from publish_bundle_branch import rmtree, to_internal_layout, to_public_layout  # noqa: E402

TZ = timezone(timedelta(hours=8))
REPO = os.environ.get("CNEPG_REPO") or os.environ.get("GITHUB_REPOSITORY") or "dolacmeo/cnepg"
API = "https://api.github.com"
LATEST_NAME = "最新节目单"
# 对外文件名（与 publish_bundle_branch.py 一致）：e = 当天节目单（gzip / 未压缩），e-1 = 前一天，a.json = 频道清单，s.json = 搜索索引
DAILY_ASSETS = ("e.xml.gz", "e.xml", "e-1.xml.gz", "coverage.json", "manifest.json", "checksums.json", "corrections.json")
LATEST_ASSETS = ("e.xml.gz", "e.xml", "a.json")
SITE_MEMBERS = ("c", "d", "a.json", "s.json")   # site-<D>.tar.gz 的内容（对外布局）
PACKAGE_PREFIX = "cnepg-server-"
RULES_ZIP = "rules.zip"
LEGACY_MONTHLY_LEFTOVERS = ("guide-d0.xml.gz", "guide.xml.gz")   # 月封存改名前遗留，不再属于月版资产集合


# ---------- GitHub API ----------
def api(method: str, path: str, token: str, body=None, typ="application/json"):
    data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    req = urllib.request.Request(path if path.startswith("http") else API + path, data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", **({"Content-Type": typ} if data is not None else {})})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read() or b"null")


def get_release(tag: str, token: str):
    try:
        return api("GET", f"/repos/{REPO}/releases/tags/{tag}", token)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def list_releases(token: str) -> list[dict]:
    """全部 Release（分页），供改名、清理与周期合并使用。"""
    out: list[dict] = []
    for page in range(1, 20):
        batch = api("GET", f"/repos/{REPO}/releases?per_page=100&page={page}", token)
        out.extend(batch)
        if len(batch) < 100:
            break
    return out


def upsert_release(tag: str, token: str, name: str, body: str):
    rel = get_release(tag, token)
    if rel:
        return rel
    return api("POST", f"/repos/{REPO}/releases", token, {"tag_name": tag, "name": name, "body": body, "prerelease": False})


def delete_release(rel: dict, token: str):
    api("DELETE", f"/repos/{REPO}/releases/{rel['id']}", token)


def delete_asset(asset: dict, token: str):
    api("DELETE", f"/repos/{REPO}/releases/assets/{asset['id']}", token)


def upload_asset(rel: dict, path: Path, token: str) -> str:
    # 必须用 release 返回的 upload_url（uploads.github.com）：api.github.com 对资产上传返回 404；网络错误重试 3 次
    url = rel["upload_url"].split("{")[0] + f"?name={path.name}"
    existing = {a["name"]: a["id"] for a in rel.get("assets", [])}
    if path.name in existing:  # 同名资产先删再传，保证可重跑
        api("DELETE", f"/repos/{REPO}/releases/assets/{existing[path.name]}", token)
    data = path.read_bytes()
    for attempt in range(3):
        try:
            api("POST", url, token, data, typ="application/octet-stream")
            break
        except urllib.error.URLError:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
    return path.name


def sync_assets(rel: dict, keep: set[str], token: str, also_keep: tuple = ()) -> list[str]:
    """删掉 release 里不属于本次资产集合的旧资产（布局改版 / 重跑遗留），返回被删名字。also_keep 是即使不在集合里也保留的名字。"""
    removed = []
    for a in rel.get("assets", []):
        if a["name"] not in keep and a["name"] not in also_keep:
            delete_asset(a, token)
            removed.append(a["name"])
    return removed


def download_asset(asset: dict, token: str, out: Path, retries: int = 3) -> Path:
    """按 Release 资产对象下载到 out（browser_download_url；公开仓库不需要 token，带上可提高限额）。"""
    out.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(asset["browser_download_url"], headers={"Authorization": f"Bearer {token}", "User-Agent": "cnepg-release"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=300) as r, open(out, "wb") as fh:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
            return out
        except (urllib.error.URLError, OSError):
            if attempt == retries - 1:
                raise
            time.sleep(2 * (attempt + 1))
    return out


# ---------- 打包 ----------
def tar_members(base: Path, members: list[Path], out: Path):
    """把 base 下的若干文件/目录打包，归档名相对 base（c/…、d/…、a.json、s.json）。"""
    with tarfile.open(out, "w:gz", compresslevel=9) as tf:
        for m in members:
            for p in sorted(m.rglob("*")) if m.is_dir() else [m]:
                if not p.is_file():
                    continue
                ti = tf.gettarinfo(str(p), arcname=p.relative_to(base).as_posix())
                ti.mtime = 0
                ti.uid = ti.gid = 0
                ti.uname = ti.gname = ""
                with open(p, "rb") as fh:
                    tf.addfile(ti, fh)


def server_data_tar(internal: Path, D: str, out: Path) -> list[str]:
    """内部布局 bundle → server-data-<yyyymmdd>.tar.gz（顶层目录 <D>/），内容 = checksums.json 列出的全部文件 + checksums.json + manifest.json。"""
    sums = json.loads((internal / "checksums.json").read_text(encoding="utf-8"))
    names = sorted(set(sums.get("files", {})) | {"checksums.json", "manifest.json"})
    with tarfile.open(out, "w:gz", compresslevel=9) as tf:
        for rel in names:
            p = internal.joinpath(*rel.split("/"))
            if p.is_file():
                ti = tf.gettarinfo(str(p), arcname=f"{D}/{rel}")
                ti.mtime = 0
                ti.uid = ti.gid = 0
                ti.uname = ti.gname = ""
                with open(p, "rb") as fh:
                    tf.addfile(ti, fh)
    return names


def detect_layout(bdir: Path) -> str:
    if (bdir / "e.xml.gz").exists():
        return "a-v1"
    if (bdir / "guide-d0.xml.gz").exists():
        return "internal"
    return ""


def public_tree(bdir: Path, D: str) -> tuple[Path, str]:
    """返回 (对外布局目录, layout)。对外布局直接用；内部布局转换到 tmp/archive-<D>/public/。"""
    layout = detect_layout(bdir)
    if layout == "a-v1":
        return bdir, layout
    pub = ROOT / "tmp" / f"archive-{D}" / "public"
    if pub.exists():
        rmtree(pub)
    to_public_layout(bdir, pub)
    return pub, layout


def internal_tree(bdir: Path, pub: Path, layout: str, D: str, work: Path) -> Path:
    """服务端可读的内部布局目录：内部布局入口就是 bundle 本身；对外布局入口（Actions 检出的 a 分支）按逆映射还原并重算 checksums.json。"""
    if layout == "internal":
        return bdir
    tree = work / "internal" / D
    if tree.exists():
        rmtree(tree)
    to_internal_layout(pub, tree, D)  # 返回的是分组文件数；目录是 tree
    return tree


def package_files(pkg_dir: Path | None) -> list[Path]:
    """程序包资产：cnepg-server-<os>-<arch>.zip（任意平台）+ rules.zip，按文件名排序。"""
    if not pkg_dir or not pkg_dir.is_dir():
        return []
    files = [p for p in pkg_dir.iterdir() if p.is_file() and (p.name.startswith(PACKAGE_PREFIX) or p.name == RULES_ZIP)]
    return sorted(files)


def run_instructions(compact: str, D: str, has_package: bool) -> str:
    lines = [f"**独立运行**：下载 程序包 `cnepg-server-<os>-<arch>.zip` + `rules.zip`（数据源登记、规则、schema、映射表）+ `server-data-{compact}.tar.gz`"
             f"（内部布局：site/index.json、site/ch、site/d、manifest.json、checksums.json），解压后让 `CNEPG_BUNDLE_DIRS` 指向解压出的目录即可：", "",
             "```bash", f"tar xzf server-data-{compact}.tar.gz            # 得到 {D}/ 目录（内部布局）",
             f"CNEPG_BUNDLE_DIRS=./{D} CNEPG_DATA_DIR=./data ./cnepg-server   # Windows: cnepg-server.exe，多个目录用 ; 分隔",
             "curl -s http://127.0.0.1:8080/v1/health                 # 返回 200 即已 ingest", "```", "",
             f"多个日版解压到同一父目录时，`CNEPG_BUNDLE_DIRS` 也可指向该父目录。对外布局（`e.xml.gz`、`site-{compact}.tar.gz`）仅供下载与 jsDelivr 分发，服务端不读它。"]
    if not has_package:
        lines.append("\n程序包与 rules.zip 在 release-bin 工作流成功运行后才出现；本 Release 生成时还没有，可先从源码 `cargo build --release`（server/README.md §2）。")
    return "\n".join(lines)


def migrate_legacy(releases: list[dict], token: str) -> list[dict]:
    """旧标签改名（bundle-<D> → d<yyyymmdd>，archive-<YYYY-MM> → m<yyyymm01>）；新标签已存在则删除重复的旧 Release。
    月版里改名前遗留的 guide-d0.xml.gz / guide.xml.gz 一并删除（只保留当前集合）。"""
    by_tag = {r["tag_name"]: r for r in releases}
    actions = []
    for r in releases:
        t = r["tag_name"]
        p = parse_legacy(t)
        if not p:
            continue
        kind, d = p
        new = make_tag(kind, d)
        if new in by_tag:
            delete_release(r, token)
            actions.append({"from": t, "action": "deleted-duplicate", "kept": new})
            continue
        try:
            api("PATCH", f"/repos/{REPO}/releases/{r['id']}", token, {"tag_name": new, "name": f"EPG {KIND_NAMES[kind]} {d.isoformat()}"})
            actions.append({"from": t, "action": "renamed", "to": new})
        except urllib.error.HTTPError as e:      # 改名失败（如新标签已被 git ref 占用）：留着，日志里可见
            actions.append({"from": t, "action": "rename-failed", "error": str(e)})
    for r in releases:
        if parse_tag(r["tag_name"]) and parse_tag(r["tag_name"])[0] == "m":
            for a in r.get("assets", []):
                if a["name"] in LEGACY_MONTHLY_LEFTOVERS:
                    delete_asset(a, token)
                    actions.append({"tag": r["tag_name"], "action": "removed-asset", "asset": a["name"]})
    return actions


def prune_releases(releases: list[dict], token: str) -> list[str]:
    """滚动清理（规则见 release_tags.plan_prune）：日 7、周 4、月 12；年与 latest 不删。返回被删标签。"""
    pruned = []
    for t in plan_prune([r["tag_name"] for r in releases]):
        rel = next(r for r in releases if r["tag_name"] == t)
        delete_release(rel, token)
        pruned.append(t)
    return pruned


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--bundle-dir", help="bundle 目录，默认 dist/bundle/<D>（内部布局）；Actions 里指向检出的 a 分支内容（对外布局）")
    ap.add_argument("--package-dir", help="程序包目录：cnepg-server-<os>-<arch>.zip 与 rules.zip 所在处（release-bin 产物）；缺省不带")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--prune", action="store_true")
    ap.add_argument("--skip-monthly", action="store_true", help="兼容参数（月版改由 release-monthly.yml 的 build_period_release.py 生成，不再逐日追加）")
    ap.add_argument("--skip-latest", action="store_true", help="不更新「最新节目单」release")
    args = ap.parse_args()
    D = args.date or datetime.now(TZ).date().isoformat()
    bdir = Path(args.bundle_dir).resolve() if args.bundle_dir else ROOT / "dist" / "bundle" / D
    layout = detect_layout(bdir)
    if not (bdir / "manifest.json").exists() or not layout:
        print(f"bundle 不存在、缺 manifest.json，或既无 e.xml.gz（对外布局）也无 guide-d0.xml.gz（内部布局）：{bdir}")
        return 2
    man = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
    D = man.get("D") or D
    compact = D.replace("-", "")
    day = date.fromisoformat(D)
    tag = make_tag("d", day)
    print(json.dumps({"layout": layout, "layoutNote": "对外布局 a-v1，直接归档" if layout == "a-v1"
                      else "内部布局（dist/bundle），先转换成对外布局 a-v1 再归档"}, ensure_ascii=False))
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    work = ROOT / "tmp" / f"archive-{D}"
    work.mkdir(parents=True, exist_ok=True)
    pub, layout = public_tree(bdir, D)
    internal = internal_tree(bdir, pub, layout, D, work)
    site_tar = work / f"site-{compact}.tar.gz"
    members = [pub / n for n in SITE_MEMBERS if (pub / n).exists()]
    tar_members(pub, members, site_tar)
    data_tar = work / f"server-data-{compact}.tar.gz"
    data_members = server_data_tar(internal, D, data_tar)
    package = package_files(Path(args.package_dir) if args.package_dir else None)
    assets = [pub / n for n in DAILY_ASSETS if (pub / n).exists()] + [site_tar, data_tar] + package
    latest_assets = [pub / n for n in LATEST_ASSETS if (pub / n).exists()] + [data_tar] + package
    cov = man["coverage"]
    body = (f"cnepg EPG 日版 `{tag}`：{D}（窗口 {', '.join(man['window'])}）\n\n"
            f"- 规范频道 {cov['attempted']}，有节目 {cov['withDataAnyFace']}，公开面 {cov['publishable']}\n"
            f"- 来源：{', '.join(man['sources'])}\n"
            f"- 对外数据：`e.xml.gz`（当日，XMLTV gzip）、`e.xml`、`e-1.xml.gz`（前一日）、`site-{compact}.tar.gz`（a-v1：c/、d/、a.json、s.json）、coverage/manifest/checksums/corrections.json\n\n"
            + run_instructions(compact, D, bool(package)) +
            "\n\n- 节目单与台标版权归原权利人，见仓库 DISCLAIMER.md")
    latest_body = (f"cnepg 最新节目单（固定地址，每天覆盖）：D = {D}，生成于 {man.get('generatedAt', '—')}\n\n"
                   f"- e.xml.gz / e.xml：当天（D）完整节目单，XMLTV（gzip / 未压缩）\n- a.json：频道清单"
                   f"\n- 固定下载：releases/latest/download/e.xml.gz（亦可在 jsDelivr 取 cdn.jsdelivr.net/gh/{REPO}@a/…）\n\n"
                   + run_instructions(compact, D, bool(package)) +
                   "\n\n- 节目单与台标版权归原权利人，见仓库 DISCLAIMER.md")
    plan = {"tag": tag, "layout": layout, "assets": [a.name for a in assets], "siteTarMembers": [m.name for m in members],
            "serverDataMembers": len(data_members), "serverDataBytes": data_tar.stat().st_size,
            "latest": None if args.skip_latest else {"tag": LATEST_TAG, "name": LATEST_NAME, "assets": [a.name for a in latest_assets]},
            "legacyRename": ["bundle-<D> → d<yyyymmdd>", "archive-<YYYY-MM> → m<yyyymm01>"],
            "prune": "日 7 / 周 4 / 月 12；年与 latest 不删" if args.prune else None}
    if not token or args.dry_run:
        print(json.dumps({"dry_run": True, "reason": None if token else "no GITHUB_TOKEN", **plan}, ensure_ascii=False, indent=1))
        return 0
    releases = list_releases(token)
    migration = migrate_legacy(releases, token)
    rel = upsert_release(tag, token, f"EPG 日版 {D}", body)
    stale = sync_assets(rel, {a.name for a in assets}, token)
    for a in assets:
        upload_asset(rel, a, token)
    latest = None
    if not args.skip_latest:
        # 「最新节目单」：固定 tag，每天覆盖同名资产；最后 PATCH make_latest=true，releases/latest/download/* 才指向它
        latest = upsert_release(LATEST_TAG, token, LATEST_NAME, latest_body)
        keep_pkg = () if package else tuple(a["name"] for a in latest.get("assets", []) if a["name"].startswith(PACKAGE_PREFIX) or a["name"] == RULES_ZIP)
        sync_assets(latest, {a.name for a in latest_assets}, token, also_keep=keep_pkg)
        for a in latest_assets:
            upload_asset(latest, a, token)
        latest = api("PATCH", f"/repos/{REPO}/releases/{latest['id']}", token,
                     {"name": LATEST_NAME, "body": latest_body, "make_latest": "true"})
    pruned = prune_releases(list_releases(token), token) if args.prune else []
    print(json.dumps({"ok": True, "layout": layout, "release": rel["html_url"], "tag": tag, "assets": [a.name for a in assets],
                      "staleAssetsRemoved": stale, "legacyMigration": migration,
                      "latest": latest and latest["html_url"], "latestAssets": [a.name for a in latest_assets],
                      "pruned": pruned}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
