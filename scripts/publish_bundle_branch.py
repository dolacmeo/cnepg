#!/usr/bin/env python3
"""把 dist/bundle/<D>/ 转成对外布局后推送到 git 分支 a —— Actions 自动归档与 jsDelivr 分发的数据源。

日常链路：「本机抓取（scripts/daily_run.py）→ 本脚本推送 a 分支 → .github/workflows/archive.yml 归档到 Release」
（海外 runner 连不上多数国内源，抓取在本机进行）。
做法：复制到临时目录 → git init 单提交 → 强制推送（分支历史只有一个提交，避免仓库膨胀）。
凭据用本机 git 的凭据助手（与推送 main 相同），不依赖 GITHUB_TOKEN。

布局：内部 bundle（dist/bundle/<D>/，服务端读取，保持不变）只在推送时转换成对外布局（to_public_layout）：
  e.xml.gz  e.xml                当天（D）完整节目单，XMLTV（gzip / 未压缩）
  e-1.xml.gz                     前一天（D-1）节目单
  p-<gb>.xml.gz                  按省（市）节目单（原 guide-<gb>.xml.gz）
  a.json                         频道清单（原 site/index.json）
  s.json                         搜索索引（原 site/all.json）
  c/<id>.json                    频道详情（原 site/ch/）
  d/<date>/<id>.json             单日节目（原 site/d/<date>/）
  coverage.json manifest.json corrections.json
  checksums.json                 按对外布局重新计算：除本文件外每个文件的 sha256
  .github/workflows/archive.yml  必须留在分支里，否则 push 不触发归档；scripts/（archive_release.py、release_tags.py、
  publish_bundle_branch.py）一并推送，archive.yml 优先用分支里的这套脚本归档，与推送的数据布局同一版本
推送前仍先按内部 bundle 的 checksums.json 复核源数据（site/index.json 按归一化内容复核，与 build_bundle.py 一致），不符则不推送。
用法：python scripts/publish_bundle_branch.py [--date D] [--bundle-dir DIR] [--branch a] [--dry-run]
退出码：0 成功；2 bundle 缺失 / 校验和不符 / 布局转换失败 / 没有 origin；1 git 失败。
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TZ = timezone(timedelta(hours=8))
BRANCH = "a"
LAYOUT = "a-v1"
# 对外文件名：E = 当天节目单（Epg），E-1 = 前一天，P = 按省，A = 频道清单（all channels），S = 搜索索引，c/ = channel，d/ = day
E, E1, P = "e", "e-1", "p"
CHANNELS, SEARCH = "a.json", "s.json"
DIR_C, DIR_D = "c", "d"
INTERNAL_SCHEMA = "cnepg/checksums/v1"
# 随分支一起推送的归档脚本：archive.yml 在分支里运行它们，保证归档逻辑与本机推送的数据布局同一版本（main 推送前远程 scripts/ 可能还是旧版）
ARCHIVE_SCRIPTS = ("archive_release.py", "release_tags.py", "publish_bundle_branch.py")


def git(cwd: Path, *args: str, check: bool = True, timeout: int | None = None) -> str:
    cmd = ["git", "-c", "user.name=cnepg-bot", "-c", "user.email=cnepg-bot@users.noreply.github.com", "-c", "core.autocrlf=false", *args]
    r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def rmtree(path: Path) -> None:
    """Windows 下 .git/objects 只读文件会让 rmtree 报拒绝访问：先去只读再删。

    `onexc` 是 Python 3.12 才有的参数；3.10 / 3.11 走 `onerror`（仓库声明支持 3.10+）。
    """
    def onexc(fn, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        fn(p)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=onexc)
    else:
        shutil.rmtree(path, onerror=lambda fn, p, _exc: onexc(fn, p, _exc))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalized_sha256(path: Path) -> str:
    """内部 bundle 里 site/index.json 的校验和按归一化内容记（去掉 generatedAt 与 channels[].now/next），规则同 build_bundle.py。"""
    doc = json.loads(path.read_bytes())
    doc.pop("generatedAt", None)
    for c in doc.get("channels", []):
        c.pop("now", None)
        c.pop("next", None)
    return _sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def verify_checksums(bdir: Path) -> tuple[int, list[str]]:
    """按内部 bundle 的 checksums.json 复核；返回 (条目数, 问题列表)。"""
    try:
        files = (json.loads((bdir / "checksums.json").read_text(encoding="utf-8")) or {}).get("files") or {}
    except (OSError, ValueError) as exc:
        return 0, [f"checksums.json: unreadable ({exc.__class__.__name__})"]
    bad = []
    for rel, meta in files.items():
        p = bdir.joinpath(*rel.split("/"))
        if not p.exists():
            bad.append(f"{rel}: missing")
            continue
        try:
            got = normalized_sha256(p) if meta.get("normalized") else _sha256(p.read_bytes())
        except (OSError, ValueError) as exc:
            bad.append(f"{rel}: unreadable ({exc.__class__.__name__})")
            continue
        if got != meta.get("sha256"):
            bad.append(f"{rel}: sha256 mismatch")
        elif not meta.get("normalized") and isinstance(meta.get("bytes"), int) and p.stat().st_size != meta["bytes"]:
            bad.append(f"{rel}: size mismatch")
    return len(files), bad


def _copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def to_public_layout(bdir: Path, out: Path, workflow: Path | None = None) -> dict:
    """内部 bundle 布局 → 对外布局（见模块说明）。out 必须是空目录；返回分组文件数。

    workflow 给定时一并复制为 .github/workflows/<name>（数据分支里必须有归档工作流，push 才触发）。
    """
    if not (bdir / "guide-d0.xml.gz").exists():
        raise ValueError(f"不是内部 bundle 布局（缺 guide-d0.xml.gz）：{bdir}")
    out.mkdir(parents=True, exist_ok=True)
    groups: dict[str, int] = {}
    raw = gzip.decompress((bdir / "guide-d0.xml.gz").read_bytes())
    shutil.copyfile(bdir / "guide-d0.xml.gz", out / f"{E}.xml.gz")
    (out / f"{E}.xml").write_bytes(raw)
    groups["guide"] = 2
    if (bdir / "guide-d1.xml.gz").exists():
        shutil.copyfile(bdir / "guide-d1.xml.gz", out / f"{E1}.xml.gz")
        groups["guide"] += 1
    for p in sorted(bdir.glob("guide-*.xml.gz")):                 # guide-d0 / guide-d1 之外的按省（市）子集
        if p.name in ("guide-d0.xml.gz", "guide-d1.xml.gz"):
            continue
        _copy(p, out / f"{P}-{p.name[len('guide-'):]}")
        groups["province"] = groups.get("province", 0) + 1
    for src, dst in (("site/index.json", CHANNELS), ("site/all.json", SEARCH)):
        if (bdir / src).exists():
            _copy(bdir / src, out / dst)
            groups["root"] = groups.get("root", 0) + 1
    for name in ("coverage.json", "manifest.json", "corrections.json"):
        if (bdir / name).exists():
            _copy(bdir / name, out / name)
            groups["root"] = groups.get("root", 0) + 1
    if (bdir / "site" / "ch").is_dir():                            # 原 site/ch/<id>.json → c/<id>.json
        for p in sorted((bdir / "site" / "ch").glob("*.json")):
            _copy(p, out / DIR_C / p.name)
        groups["c"] = len(list((out / DIR_C).glob("*.json"))) if (out / DIR_C).is_dir() else 0
    groups["d"] = 0
    if (bdir / "site" / "d").is_dir():                             # 原 site/d/<date>/<id>.json → d/<date>/<id>.json
        for day in sorted((bdir / "site" / "d").iterdir()):
            if not day.is_dir():
                continue
            for p in sorted(day.glob("*.json")):
                _copy(p, out / DIR_D / day.name / p.name)
        groups["d"] = sum(1 for _ in (out / DIR_D).rglob("*.json")) if (out / DIR_D).is_dir() else 0
    if workflow is not None:
        _copy(workflow, out / ".github" / "workflows" / workflow.name)
        groups["workflow"] = 1
        for name in ARCHIVE_SCRIPTS:                      # 归档脚本随分支走，archive.yml 优先用 bundle/scripts/
            _copy(Path(__file__).resolve().parent / name, out / "scripts" / name)
        groups["scripts"] = len(ARCHIVE_SCRIPTS)
    # 对外 checksums.json：分支上除本文件外每个文件按实际字节算 sha256（不再需要 index 的归一化规则）
    files = {}
    for p in sorted(out.rglob("*")):
        if p.is_file() and p.name != "checksums.json":
            rel = p.relative_to(out).as_posix()
            data = p.read_bytes()
            files[rel] = {"bytes": len(data), "sha256": _sha256(data)}
    man = json.loads((bdir / "manifest.json").read_text(encoding="utf-8")) if (bdir / "manifest.json").exists() else {}
    (out / "checksums.json").write_text(json.dumps(
        {"layout": LAYOUT, "D": man.get("D"), "generatedAt": man.get("generatedAt"), "algorithm": "sha256", "files": files},
        ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    groups["checksums"] = 1
    return groups


def to_internal_layout(pub: Path, out: Path, D: str) -> dict:
    """对外布局 → 内部布局（to_public_layout 的逆）。Actions 检出的是 a 分支（对外布局），服务端只读内部布局，
    日版 Release 的 server-data-<yyyymmdd>.tar.gz 由此还原：guide-d0/d1、guide-<gb>、site/index.json、site/all.json、site/ch、site/d。
    conflicts-d0.tsv 不在对外布局里，因此 checksums.json 按还原出的文件重新生成（格式同 build_bundle.py：
    schema cnepg/checksums/v1，site/index.json 按归一化内容记）。out 必须是空目录；返回分组文件数。"""
    if not (pub / f"{E}.xml.gz").exists():
        raise ValueError(f"不是对外布局（缺 {E}.xml.gz）：{pub}")
    out.mkdir(parents=True, exist_ok=True)
    groups: dict[str, int] = {}

    def put(src: Path, rel: str):
        _copy(src, out.joinpath(*rel.split("/")))
        key = rel.split("/")[0] if "/" in rel else "root"
        groups[key] = groups.get(key, 0) + 1

    put(pub / f"{E}.xml.gz", "guide-d0.xml.gz")
    if (pub / f"{E1}.xml.gz").exists():
        put(pub / f"{E1}.xml.gz", "guide-d1.xml.gz")
    for p in sorted(pub.glob(f"{P}-*.xml.gz")):                     # p-<gb>.xml.gz → guide-<gb>.xml.gz
        put(p, "guide-" + p.name[len(P) + 1:])
    for src, dst in ((CHANNELS, "site/index.json"), (SEARCH, "site/all.json")):
        if (pub / src).exists():
            put(pub / src, dst)
    for name in ("coverage.json", "manifest.json", "corrections.json"):
        if (pub / name).exists():
            put(pub / name, name)
    if (pub / DIR_C).is_dir():
        for p in sorted((pub / DIR_C).glob("*.json")):
            put(p, f"site/ch/{p.name}")
    if (pub / DIR_D).is_dir():
        for day in sorted((pub / DIR_D).iterdir()):
            if day.is_dir():
                for p in sorted(day.glob("*.json")):
                    put(p, f"site/d/{day.name}/{p.name}")
    files = {}
    for p in sorted(out.rglob("*")):
        if p.is_file() and p.name != "checksums.json":
            rel = p.relative_to(out).as_posix()
            data = p.read_bytes()
            files[rel] = {"sha256": normalized_sha256(p) if rel == "site/index.json" else _sha256(data), "bytes": len(data),
                          **({"normalized": True} if rel == "site/index.json" else {})}
    (out / "checksums.json").write_text(json.dumps({"schema": INTERNAL_SCHEMA, "D": D, "files": files}, ensure_ascii=False, sort_keys=True,
                                                   separators=(",", ":")), encoding="utf-8")
    groups["checksums"] = 1
    return groups


def main() -> int:
    ap = argparse.ArgumentParser(description="推送 dist/bundle/<D>/（转成对外布局）到分支 a")
    ap.add_argument("--date", help="D（YYYY-MM-DD），默认今天（Asia/Shanghai）")
    ap.add_argument("--bundle-dir", help="bundle 目录（内部布局），默认 dist/bundle/<D>")
    ap.add_argument("--branch", default=BRANCH)
    ap.add_argument("--dry-run", action="store_true", help="只校验、转换与统计，不推送")
    args = ap.parse_args()
    now = datetime.now(TZ)
    D = args.date or now.date().isoformat()
    bdir = Path(args.bundle_dir).resolve() if args.bundle_dir else ROOT / "dist" / "bundle" / D
    if not (bdir / "manifest.json").exists() or not (bdir / "checksums.json").exists():
        print(f"bundle 不存在或缺 manifest.json / checksums.json：{bdir}")
        return 2
    man = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
    D = man.get("D") or D                                  # 提交信息以 bundle 自身的 D 为准
    generated_at = man.get("generatedAt") or now.isoformat(timespec="seconds")
    verified, bad = verify_checksums(bdir)
    if bad:
        print(json.dumps({"D": D, "verified": verified, "mismatch": bad[:20], "pushed": False}, ensure_ascii=False))
        return 2
    work = ROOT / "tmp" / "data-wt"
    if work.exists():
        rmtree(work)
    try:
        groups = to_public_layout(bdir, work, ROOT / ".github" / "workflows" / "archive.yml")
    except (OSError, ValueError) as exc:
        print(f"布局转换失败：{exc}")
        if work.exists():
            rmtree(work)
        return 2
    files = sum(1 for p in work.rglob("*") if p.is_file())
    size = sum(p.stat().st_size for p in work.rglob("*") if p.is_file())
    print(json.dumps({"D": D, "generatedAt": generated_at, "layout": LAYOUT, "branch": args.branch, "dry_run": args.dry_run,
                      "source": str(bdir), "verifiedSourceEntries": verified,
                      "files": files, "bytes": size, "groups": groups,
                      "rootFiles": sorted(p.name for p in work.iterdir() if p.is_file() and not p.name.startswith(P + "-")),
                      "checksumEntries": len(json.loads((work / "checksums.json").read_text(encoding="utf-8"))["files"])},
                     ensure_ascii=False))
    if args.dry_run:
        rmtree(work)
        return 0
    try:
        remote = git(ROOT, "remote", "get-url", "origin")
    except RuntimeError as exc:
        print(f"origin 不可用：{exc}")
        rmtree(work)
        return 2
    try:
        git(work, "init", "-q", "-b", args.branch)
        git(work, "add", "-A")
        git(work, "commit", "-q", "--allow-empty", "-m", f"data: EPG guide {D} (generated {generated_at})")
        git(work, "push", "-q", "--force", remote, f"{args.branch}:{args.branch}", timeout=600)  # 网络不通时不无限挂起，避免占住下一次计划任务
    except RuntimeError as exc:
        print(f"推送失败：{exc}")
        rmtree(work)
        return 1
    rmtree(work)
    print(json.dumps({"pushed": args.branch, "remote": remote, "D": D, "generatedAt": generated_at, "files": files}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
