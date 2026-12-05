#!/usr/bin/env python3
"""G1-13：把公开面数据发布到 git 分支 site-data（GitHub Pages 的数据源，D-06）。

内容 = dist/bundle/<D>/site/ 的全部文件 + site/all.json（搜索索引，withProgrammes 按公开面重算），
直接作为分支根目录（Actions 用 actions/checkout 把它放到 public/epg/）。历史只保留一个提交（避免仓库膨胀）。
用法：python scripts/publish_site_data.py [--date D] [--dry-run]
"""
from __future__ import annotations

import argparse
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
BRANCH = "site-data"


def git(cwd: Path, *args: str, check: bool = True) -> str:
    cmd = ["git", "-c", "user.name=cnepg-bot", "-c", "user.email=cnepg-bot@users.noreply.github.com", *args]
    r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def rmtree(path: Path) -> None:
    """Windows 下 .git/objects 只读文件会让 rmtree 报拒绝访问：先去只读再删。"""
    def onexc(fn, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        fn(p)
    shutil.rmtree(path, onexc=onexc)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    now = datetime.now(TZ)
    D = args.date or now.date().isoformat()
    src = ROOT / "dist" / "bundle" / D / "site"
    if not (src / "index.json").exists():
        print(f"bundle site 不存在：{src}")
        return 2
    work = ROOT / "tmp" / "site-data-wt"
    if work.exists():
        rmtree(work)
    shutil.copytree(src, work)
    all_src = ROOT / "site" / "all.json"
    if all_src.exists():
        doc = json.loads(all_src.read_text(encoding="utf-8"))
        idx = json.loads((src / "index.json").read_text(encoding="utf-8"))
        pub_ids = {c["id"] for c in idx.get("channels", [])}
        doc["withProgrammes"] = len(pub_ids)  # 不加额外字段：all.json schema 禁止未声明键
        (work / "all.json").write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    files = sum(1 for p in work.rglob("*") if p.is_file())
    size = sum(p.stat().st_size for p in work.rglob("*") if p.is_file())
    print(json.dumps({"D": D, "files": files, "bytes": size, "branch": BRANCH, "dry_run": args.dry_run}, ensure_ascii=False))
    if args.dry_run:
        rmtree(work)
        return 0
    git(work, "init", "-q", "-b", BRANCH)
    git(work, "add", "-A")
    git(work, "commit", "-q", "--allow-empty", "-m", f"data: public EPG face {D} (generated {now.isoformat(timespec='seconds')})")
    remote = git(ROOT, "remote", "get-url", "origin")
    git(work, "push", "-q", "--force", remote, f"{BRANCH}:{BRANCH}")
    rmtree(work)
    print(json.dumps({"pushed": BRANCH, "remote": remote}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
