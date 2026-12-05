#!/usr/bin/env python3
"""G2-11：每日运行器（计划任务入口）。一轮 = 采集管线 → 质量门 → bundle → 修正 → 推送数据分支 a（对外布局）→ 归档 → 失败告警/兜底。

退出码：0 成功；3 管线失败；4 质量门失败；5 bundle 失败；6 归档失败（不阻断出站）；7 修正链路失败；9 数据分支 a 推送失败（Actions 据此自动归档，见 .github/workflows/archive.yml）。
状态：tmp/schedule-state.json 记 consecutiveFailures；连续 ≥2 次失败 → 把上一版 bundle 的 site/ 复制到 public/epg/（兜底出站）。
告警：Windows 下用 PowerShell 气泡通知 + logs/daily-<D>.log；非 Windows 只记日志。
用法：python scripts/daily_run.py [--slot 0330|1130] [--skip-fetch] [--skip-archive] [--skip-publish-data]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TZ = timezone(timedelta(hours=8))
STATE = ROOT / "tmp" / "schedule-state.json"
LOGS = ROOT / "logs"
FALLBACK_AFTER = 2


def notify(msg: str) -> None:
    print("[notify]", msg)
    if os.name != "nt":
        return
    ps = ("Add-Type -AssemblyName System.Windows.Forms; "
          "$n = New-Object System.Windows.Forms.NotifyIcon; $n.Icon = [System.Drawing.SystemIcons]::Warning; "
          "$n.Visible = $true; $n.ShowBalloonTip(10000, 'cnepg', '" + msg.replace("'", "''") + "', "
          "[System.Windows.Forms.ToolTipIcon]::Warning); Start-Sleep -Seconds 2; $n.Dispose()")
    try:
        subprocess.run(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command",
                        "Add-Type -AssemblyName System.Drawing; " + ps], timeout=20)
    except Exception:
        pass


def run(cmd: list[str], log) -> int:
    log.write("\n===== " + " ".join(cmd) + " =====\n")
    log.flush()
    return subprocess.run(cmd, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT).returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", default=None)
    ap.add_argument("--skip-fetch", action="store_true")
    ap.add_argument("--skip-archive", action="store_true")
    ap.add_argument("--skip-publish-data", action="store_true", help="不推送 a 分支")
    args = ap.parse_args()
    now = datetime.now(TZ)
    D = now.date().isoformat()
    LOGS.mkdir(exist_ok=True)
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"consecutiveFailures": 0}
    py = sys.executable
    # 代理：ops.json 配置了 proxy 且端口可达时才注入（港澳台源 / GitHub raw 需要）
    proxy = json.loads((ROOT / "epg" / "ops.json").read_text(encoding="utf-8")).get("proxy")
    if proxy:
        import socket
        from urllib.parse import urlparse
        u = urlparse(proxy)
        try:
            with socket.create_connection((u.hostname, u.port or 80), timeout=2):
                os.environ["HTTPS_PROXY"] = os.environ["HTTP_PROXY"] = proxy
                print(f"[proxy] using {proxy}")
        except OSError:
            print(f"[proxy] {proxy} unreachable; running without proxy (HMT sources will breaker-skip)")
    rc = 0
    stage = "ok"
    with open(LOGS / f"daily-{D}.log", "a", encoding="utf-8") as log:
        log.write(f"\n##### daily run {now.isoformat(timespec='seconds')} slot={args.slot} #####\n")
        pipeline = [py, "scripts/run_pipeline.py"] + (["--skip-fetch"] if args.skip_fetch else [])
        if run(pipeline, log) != 0:
            rc, stage = 3, "pipeline"
        elif run([py, "scripts/check_quality.py", "--site", "site"], log) != 0:
            rc, stage = 4, "quality"
        elif run([py, "scripts/build_bundle.py", "--date", D], log) != 0:
            rc, stage = 5, "bundle"
        elif run([py, "scripts/apply_corrections.py", "--date", D], log) not in (0,):
            rc, stage = 7, "corrections"
        elif args.skip_publish_data:
            log.write("publish-bundle-data: skipped (--skip-publish-data)\n")
        elif run([py, "scripts/publish_bundle_branch.py", "--date", D], log) not in (0,):
            rc, stage = 9, "publish-bundle-data"   # 推送 a 分支 → Actions（archive.yml）自动归档；本机 Release 归档仍接着做
        # 站点部署已按用户要求暂停（2026-12-05）：不再推送 site-data；恢复时加回 publish_site_data 步骤与 pages.yml
        elif not args.skip_archive and run([py, "scripts/archive_release.py", "--date", D, "--prune"], log) not in (0,):
            rc, stage = 6, "archive"
        if rc == 0:
            state["consecutiveFailures"] = 0
            state["lastSuccessAt"] = now.isoformat(timespec="seconds")
        else:
            state["consecutiveFailures"] = state.get("consecutiveFailures", 0) + 1
            state["lastFailureAt"] = now.isoformat(timespec="seconds")
            state["lastFailureStage"] = stage
            notify(f"cnepg 每日运行失败（{stage}），连续 {state['consecutiveFailures']} 次，见 logs/daily-{D}.log")
            if state["consecutiveFailures"] >= FALLBACK_AFTER:
                bundles = sorted((ROOT / "dist" / "bundle").glob("*")) if (ROOT / "dist" / "bundle").exists() else []
                if bundles:
                    src = bundles[-1] / "site"
                    dst = ROOT / "public" / "epg"
                    if dst.exists():
                        shutil.rmtree(dst)
                    shutil.copytree(src, dst)
                    state["fallbackFrom"] = bundles[-1].name
                    log.write(f"fallback: copied {src} -> {dst}\n")
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"rc": rc, "stage": stage, "state": state}, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
