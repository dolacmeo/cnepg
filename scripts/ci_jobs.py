#!/usr/bin/env python3
"""查看公开仓库某工作流最近一次运行的 job / step 结论（无需 token）。

用法：python scripts/ci_jobs.py [workflow=yml 文件名] [--n 3]
"""
from __future__ import annotations

import json
import sys
import urllib.request

REPO = "dolacmeo/cnepg"
H = {"Accept": "application/vnd.github+json", "User-Agent": "cnepg-ci-jobs"}


def get(url: str):
    with urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=30) as r:
        return json.loads(r.read())


def main() -> int:
    args = sys.argv[1:]
    wf = next((a for a in args if not a.startswith("--")), "ci.yml")
    n = int(args[args.index("--n") + 1]) if "--n" in args else 1
    runs = get(f"https://api.github.com/repos/{REPO}/actions/workflows/{wf}/runs?per_page={n}")["workflow_runs"]
    if not runs:
        print(f"{wf}: no runs")
        return 1
    for run in runs:
        print(f"RUN {run['head_sha'][:7]} {run['head_branch']} {run['status']} {run['conclusion']} {run['html_url']}")
        for j in get(run["jobs_url"])["jobs"]:
            bad = [s for s in j["steps"] if s["conclusion"] not in ("success", "skipped", None)]
            print(f"  JOB {j['name']}: {j['conclusion']}")
            for s in bad:
                print(f"      step -> {s['conclusion']}: {s['name']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
