#!/usr/bin/env python3
"""采集 → 对齐 → 出片 全流程编排（调度入口）。

用法：python scripts/run_pipeline.py [--from STEP] [--only STEP] [--skip-fetch]
  --from N     从第 N 步开始（1-based）
  --only NAME  只跑名字匹配的步骤
  --skip-fetch 跳过所有联网抓取步，只用已有 tmp/ 产物出片
退出码：0 全部成功；3 有步骤失败（state 文件里有失败明细）。
每步的 stdout/stderr 追加到 logs/pipeline-<D>.log，状态写 tmp/pipeline-state.json。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TZ = timezone(timedelta(hours=8))
PY = sys.executable

STEPS = [
    ("cnrtv_media",   "scripts/cnrtv_media_all.py",            True),
    ("cnrtv_regions", "scripts/cnrtv_enumerate_regions.py",    True),
    ("cnrtv_batch",   "scripts/adapters/cnrtv_batch.py",       True),
    ("align",         "scripts/align_channels.py",             False),
    ("cntv",          "scripts/adapters/cntv_tv.py",           True),
    ("cnr",           "scripts/adapters/cnr.py",               True),
    ("csztv",         "scripts/adapters/csztv.py",             True),
    ("tvmao",         "scripts/adapters/tvmao_tv.py",          True),
    ("rules",         "scripts/exec_rules.py --feed rthk-hk --feed tvb-hk --feed mytvsuper-hk --feed pts-tw --feed cts-tw --feed kuke31-xmltv --feed gdtv-cn --feed hebtv-cn --feed sxrtv-cn --feed ximalaya-radio --force-fetch", True),
    ("crosscheck",    "scripts/crosscheck_kuke31.py",           False),
    ("build",         "scripts/build_unified.py",              False),  # 用 tmp/ 产物出片；仅对未缓存的 cnrtv 页按需抓取
    ("search",        "scripts/build_search_index.py",         False),  # 搜索索引 site/all.json（随 bundle 与 a 分支的 s.json 分发）
    ("quality",       "scripts/check_quality.py",              False),
    ("xmltv",         "scripts/export_xmltv.py",               False),
    ("xmltv-dtd",     "scripts/validate_xmltv.py dist/guide.xml --dtd", False),  # 官方 DTD 校验（不联网抓取；--skip-fetch 时也跑；离线且无 DTD 缓存时自动跳过）
]


# 步骤策略：optional=True 的步骤失败只告警不中断（其产物有历史缓存可复用）；timeout 秒到即终止子进程。
STEP_POLICY = {
    "cnrtv_regions": {"optional": True, "timeout": 900},   # 600 次地区页枚举，上游限速时可能长时间无响应
    "cnrtv_batch": {"timeout": 1800},
    "tvmao": {"timeout": 3600},
    "rules": {"timeout": 1800},
    "xmltv-dtd": {"timeout": 600},
}


def parse_args(argv):
    opts = {"from": 1, "only": None, "skip_fetch": False}
    i = 0
    while i < len(argv):
        if argv[i] == "--from":
            opts["from"] = int(argv[i + 1]); i += 2
        elif argv[i] == "--only":
            opts["only"] = argv[i + 1]; i += 2
        elif argv[i] == "--skip-fetch":
            opts["skip_fetch"] = True; i += 1
        else:
            i += 1
    return opts


def main() -> int:
    opts = parse_args(sys.argv[1:])
    now = datetime.now(TZ)
    D = now.date().isoformat()
    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    log = log_dir / f"pipeline-{D}.log"
    state_path = ROOT / "tmp" / "pipeline-state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state = {"D": D, "startedAt": now.isoformat(timespec="seconds"), "steps": {}, "ok": None}
    failed = []
    for idx, (name, script, is_fetch) in enumerate(STEPS, 1):
        if idx < opts["from"]:
            continue
        if opts["only"] and opts["only"] not in name:
            continue
        if opts["skip_fetch"] and is_fetch:
            state["steps"][name] = {"status": "skipped"}
            continue
        t0 = time.time()
        print(f"[{idx:>2}/{len(STEPS)}] {name} …", flush=True)
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"\n===== {now.isoformat(timespec='seconds')} step {idx} {name} =====\n")
            fh.flush()
            policy = STEP_POLICY.get(name, {})
            try:
                proc = subprocess.run([PY, *script.split()], cwd=str(ROOT), stdout=fh, stderr=subprocess.STDOUT,
                                      timeout=policy.get("timeout"))
            except subprocess.TimeoutExpired:
                fh.write(f"\n!!! step {name} timed out after {policy.get('timeout')}s\n")
                proc = subprocess.CompletedProcess(args=script, returncode=124)
        secs = round(time.time() - t0, 1)
        ok = proc.returncode == 0
        state["steps"][name] = {"status": "ok" if ok else "failed", "rc": proc.returncode, "secs": secs}
        print(f"       {'ok' if ok else 'FAILED rc=' + str(proc.returncode)} ({secs}s)", flush=True)
        if not ok and policy.get("optional"):
            state["steps"][name]["status"] = "optional-failed"
            print(f"       optional step failed (kept previous artifacts): {name}", flush=True)
            continue
        if not ok:
            failed.append(name)
            break
    state["finishedAt"] = datetime.now(TZ).isoformat(timespec="seconds")
    state["ok"] = not failed
    state["failed"] = failed
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"ok": state["ok"], "failed": failed, "log": str(log)}, ensure_ascii=False))
    return 0 if not failed else 3


if __name__ == "__main__":
    raise SystemExit(main())
