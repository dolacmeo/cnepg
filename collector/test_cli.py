#!/usr/bin/env python3
"""collector/cli.py 的离线单元测试（unittest，不联网）。

覆盖：参数解析、步骤顺序、退出码映射、代理可达性判断、日志落盘、产物守卫（保留旧产物）、
逐源成败与连续失败计数、缓存卷同步、以及用假脚本仓库跑通一次 main()。
运行：python -m unittest discover -s collector -p "test_*.py"   或   python collector/test_cli.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cli  # noqa: E402
import paths as P  # noqa: E402

D = "2026-12-05"

FAKE_RUN_PIPELINE = '''
STEPS = [
    ("cnrtv_media", "scripts/fake_step.py cnrtv_media", True),
    ("align", "scripts/fake_step.py align", False),
    ("cntv", "scripts/fake_step.py cntv", True),
    ("rules", "scripts/fake_rules.py --feed feed-a --feed feed-b --force-fetch", True),
    ("crosscheck", "scripts/fake_step.py crosscheck", False),
    ("build", "scripts/fake_step.py build", False),
    ("quality", "scripts/fake_step.py quality", False),
]
'''
FAKE_STEP = r'''
import json, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
name = sys.argv[1]
D = os.environ.get("FAKE_D", "2026-12-05")
if name in ("cnrtv_media", "cntv"):
    if name == "cntv" and os.environ.get("FAKE_CNTV") == "empty":      # 模拟：源不可达但脚本仍返回 0，写出空产物
        (ROOT / "tmp").mkdir(exist_ok=True)
        (ROOT / "tmp" / "cntv-tv.json").write_text("{}", encoding="utf-8")
        print("cntv: nothing")
    else:
        out = {"ch1": [{"s": "x", "e": "y", "title": "t"}]}
        (ROOT / "tmp").mkdir(exist_ok=True)
        (ROOT / "tmp" / ("cnrtv-media-all.json" if name == "cnrtv_media" else "cntv-tv.json")).write_text(json.dumps(out), encoding="utf-8")
        print(name, "ok")
elif name == "align":
    out = Path(os.environ.get("CNEPG_RULES_DIR", str(ROOT / "rules"))) / "cnrtv-channel-map.tsv"   # 与真实 align_channels.py 一致：随 CNEPG_RULES_DIR
    out.write_text("eid\tname\tbroadcast\tchannel_id\tchannel_name\tevidence\tscore\tprovince\n"
                   "e1\tn1\tb\tc1\tcn\texact\t4\t\n", encoding="utf-8")
elif name == "crosscheck":
    print("crosscheck ok")
elif name == "build":
    site = ROOT / "site"
    site.mkdir(exist_ok=True)
    (site / "manifest.json").write_text(json.dumps({
        "coverage": {"bySource": {"cntv-zh": 5, "feed-b": 7}},
        "merge": {"ruleSources": {"feed-a": {"priority": 2, "inOutput": 0}, "feed-b": {"priority": 1, "inOutput": 7}}}}), encoding="utf-8")
    print("build ok")
elif name == "quality":
    rc = int(os.environ.get("FAKE_QUALITY_RC", "0"))
    print("quality rc", rc)
    sys.exit(rc)
'''
FAKE_RULES = r'''
import json, os, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
D = os.environ.get("FAKE_D", "2026-12-05")
NOW = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
feeds = [sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == "--feed"]
rc = 0
for f in feeds:
    d = ROOT / "data" / "raw" / f
    d.mkdir(parents=True, exist_ok=True)
    if f == os.environ.get("FAKE_RULES_FAIL_FEED"):                 # 模拟：该源全部请求失败，不写当日文件
        rc = 1
        continue
    (d / f"{D}.json").write_text(json.dumps({"c": [{"s": "x", "e": "y", "title": "t"}]}), encoding="utf-8")
    meta = {"requests": 3, "hit": 2, "stale": 1, "miss": 0, "error": 0, "offline": 0, "skipped-breaker": 0,
            "channels": 1, "programmes": 3, "errors": [], "generatedAt": NOW}
    if f == os.environ.get("FAKE_RULES_DEGRADED_FEED"):              # 模拟：部分请求出错但仍写出数据
        meta.update(error=1, hit=1)
    (d / f"{D}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
    print(f, "ok")
sys.exit(rc)
'''
FAKE_TAIL = r'''
import json, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
D = next((sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == "--date"), "2026-12-05")
name = Path(sys.argv[0]).stem
if name == "build_bundle":
    b = ROOT / "dist" / "bundle" / D
    b.mkdir(parents=True, exist_ok=True)
    (b / "manifest.json").write_text(json.dumps({"schema": "cnepg/bundle/v1", "D": D}), encoding="utf-8")
    (b / "coverage.json").write_text(json.dumps({"D": D, "attempted": 10, "withDataAnyFace": 6, "publishable": 4,
                                                  "bySourceProgrammes": {"cntv-zh": 5, "feed-b": 7}, "bySourceChannels": {"cntv-zh": 1, "feed-b": 1},
                                                  "collectionOnly": ["c9"]}), encoding="utf-8")
    (b / "checksums.json").write_text("{}", encoding="utf-8")
    print(json.dumps({"bundle": str(b), "D": D}))
else:
    print(json.dumps({"step": name, "D": D, "dry_run": name == "archive_release"}))
'''


def make_fake_repo(base: Path) -> Path:
    """假仓库：scripts/ 用上面的小脚本顶替真实管线，产物路径与真实脚本一致。"""
    repo = base / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "rules" / "rules").mkdir(parents=True)
    (repo / "rules" / "sources").mkdir(parents=True)
    (repo / "scripts" / "run_pipeline.py").write_text(FAKE_RUN_PIPELINE, encoding="utf-8")
    (repo / "scripts" / "fake_step.py").write_text(FAKE_STEP, encoding="utf-8")
    (repo / "scripts" / "fake_rules.py").write_text(FAKE_RULES, encoding="utf-8")
    for n in ("build_bundle.py", "apply_corrections.py", "archive_release.py"):
        (repo / "scripts" / n).write_text(FAKE_TAIL, encoding="utf-8")
    anchor = base / "cnrtinfos"
    (anchor / "dist").mkdir(parents=True)
    (anchor / "dist" / "cnrtinfos.json").write_text("{}", encoding="utf-8")
    return repo


class RepoCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.repo = make_fake_repo(self.base)
        self.out = io.StringIO()

    def tearDown(self):
        self._tmp.cleanup()

    def env(self, **extra):
        env = {"CNEPG_ROOT": str(self.repo), "CNRTINFOS_PATH": str(self.base / "cnrtinfos"),
               "CNEPG_CACHE_DIR": self.base / "cache", "CNEPG_OUT_DIR": self.base / "out",
               "FAKE_D": D, "PYTHONIOENCODING": "utf-8"}
        env.update(extra)
        return {k: str(v) for k, v in env.items()}

    def run_main(self, argv, **extra):
        with mock.patch.dict(os.environ, self.env(**extra), clear=False), contextlib.redirect_stdout(self.out):
            rc = cli.main(argv)
        return rc

    def paths(self):
        return P.from_env(self.env())


class TestArgs(unittest.TestCase):
    def test_defaults(self):
        a = cli.parse_args([])
        self.assertIsNone(a.date)
        for flag in ("skip_fetch", "skip_publish", "prune", "skip_monthly", "strict_fetch", "export_xmltv", "no_cache", "no_out"):
            self.assertFalse(getattr(a, flag), flag)
        self.assertIsNone(a.proxy)
        self.assertIsNone(a.rules_dir)

    def test_flags_and_date(self):
        a = cli.parse_args(["--date", D, "--skip-fetch", "--skip-publish", "--prune", "--proxy", "http://127.0.0.1:7897",
                            "--rules-dir", "rules", "--strict-fetch"])
        self.assertEqual((a.date, a.skip_fetch, a.skip_publish, a.prune, a.strict_fetch), (D, True, True, True, True))
        self.assertEqual(a.proxy, "http://127.0.0.1:7897")
        self.assertEqual(a.rules_dir, "rules")
        self.assertEqual(cli.parse_args(["--proxy", ""]).proxy, "")

    def test_bad_date_is_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            cli.parse_args(["--date", "2026/12/05"])
        self.assertEqual(cm.exception.code, 2)

    def test_today_is_shanghai_date(self):
        self.assertEqual(cli.today_str(datetime.fromisoformat("2026-12-04T17:00:00+00:00")), "2026-12-05")


class TestPlan(RepoCase):
    def test_load_steps_reads_run_pipeline(self):
        steps, source = cli.load_steps(self.repo / "scripts")
        self.assertEqual(source, "scripts/run_pipeline.py")
        self.assertEqual([s[0] for s in steps][:4], ["cnrtv_media", "align", "cntv", "rules"])
        self.assertEqual(steps[3][1].split()[0], "scripts/fake_rules.py")

    def test_load_steps_falls_back(self):
        steps, source = cli.load_steps(self.base / "nope")
        self.assertTrue(source.startswith("built-in copy"))
        self.assertEqual(steps, cli.FALLBACK_STEPS)
        self.assertEqual([s[0] for s in steps][:3], ["cnrtv_media", "cnrtv_regions", "cnrtv_batch"])
        self.assertTrue(all(len(s) == 3 for s in steps))

    def test_plan_order(self):
        steps, _ = cli.load_steps(self.repo / "scripts")
        args = cli.parse_args(["--date", D])
        plan = cli.build_plan(steps, args, D)
        names = [(p["phase"], p["name"]) for p in plan]
        self.assertEqual(names[-3:], [("bundle", "bundle"), ("corrections", "corrections"), ("publish", "publish")])
        phases = [p["phase"] for p in plan]
        self.assertEqual(phases, sorted(phases, key=["fetch", "merge", "quality", "export", "bundle", "corrections", "publish"].index))
        self.assertEqual([n for ph, n in names if ph == "merge"], ["crosscheck", "build"])
        self.assertEqual(names[-1][0], "publish")
        self.assertIn("--date " + D, plan[-3]["script"])
        self.assertNotIn("--prune", plan[-1]["script"])
        self.assertFalse(any(p["skip"] for p in plan))

    def test_plan_skips(self):
        steps, _ = cli.load_steps(self.repo / "scripts")
        plan = cli.build_plan(steps, cli.parse_args(["--date", D, "--skip-fetch", "--skip-publish", "--prune"]), D)
        by = {p["name"]: p for p in plan}
        self.assertEqual(by["cnrtv_media"]["skip"], "skip-fetch")
        self.assertEqual(by["cntv"]["skip"], "skip-fetch")
        self.assertEqual(by["rules"]["skip"], "skip-fetch")
        self.assertIsNone(by["align"]["skip"])          # 离线步不跳
        self.assertIsNone(by["build"]["skip"])
        self.assertEqual(by["publish"]["skip"], "skip-publish")
        self.assertIn("--prune", by["publish"]["script"])
        # xmltv 默认不跑；--export-xmltv 才跑
        fb = cli.build_plan(cli.FALLBACK_STEPS, cli.parse_args([]), D)
        self.assertEqual(fb[-4]["skip"], "export-xmltv-off")
        fb2 = cli.build_plan(cli.FALLBACK_STEPS, cli.parse_args(["--export-xmltv"]), D)
        self.assertIsNone(fb2[-4]["skip"])
        self.assertEqual(cli.rule_feeds(fb), ["rthk-hk", "tvb-hk", "mytvsuper-hk", "pts-tw", "cts-tw", "kuke31-xmltv",
                                              "gdtv-cn", "hebtv-cn", "sxrtv-cn", "ximalaya-radio"])


class TestExitCodes(unittest.TestCase):
    def test_stage_exit_matches_daily_run(self):
        self.assertEqual((cli.EXIT_OK, cli.EXIT_USAGE, cli.EXIT_FETCH, cli.EXIT_QUALITY, cli.EXIT_BUNDLE, cli.EXIT_PUBLISH, cli.EXIT_CORRECTIONS),
                         (0, 2, 3, 4, 5, 6, 7))
        self.assertEqual(cli.STAGE_EXIT, {"fetch": 3, "merge": 3, "quality": 4, "bundle": 5, "corrections": 7, "publish": 6})

    def test_execute_stops_at_merge_failure(self):
        with tempfile.TemporaryDirectory() as t:
            log = cli.Log(Path(t) / "l.log", echo=False)
            (Path(t) / "tmp").mkdir()
            (Path(t) / "tmp" / "cntv-tv.json").write_text('[{"programmes": 1}]', encoding="utf-8")   # 旧产物：抓取步失败时回滚用
            env = dict(os.environ)
            plan = [{"phase": "fetch", "name": "cntv", "script": "scripts/x.py", "is_fetch": True, "artifact": "tmp/cntv-tv.json", "source": "cntv-zh", "skip": None},
                    {"phase": "merge", "name": "build", "script": "x.py", "is_fetch": False, "artifact": None, "source": None, "skip": None}]
            paths = P.Paths(root=Path(t), rules_root=Path(t) / "rules", anchor=Path(t), cache_dir=None, out_dir=None)
            with mock.patch.object(cli.sys, "executable", sys.executable),                  mock.patch.object(cli, "run_cmd", side_effect=[{"rc": 0, "secs": 0.1, "stdout": ""}, {"rc": 1, "secs": 0.1, "stdout": ""}]):
                results, stage = cli.execute(plan, paths, log, env)
            self.assertEqual(stage, "merge")
            self.assertEqual([r["status"] for r in results], ["ok", "failed"])
            log.close()


class TestProxy(unittest.TestCase):
    def test_reachable_on_open_port_and_refused_on_closed(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port = s.getsockname()[1]
        try:
            self.assertTrue(cli.proxy_reachable(f"http://127.0.0.1:{port}", timeout=1))
        finally:
            s.close()
        self.assertFalse(cli.proxy_reachable(f"http://127.0.0.1:{port}", timeout=1))
        self.assertFalse(cli.proxy_reachable("http://127.0.0.1:1", timeout=0.5))
        self.assertFalse(cli.proxy_reachable("not a url"))
        self.assertFalse(cli.proxy_reachable("ftp://127.0.0.1:1"))

    def test_resolve_proxy_precedence(self):
        with tempfile.TemporaryDirectory() as t:
            ops = Path(t) / "ops.json"
            ops.write_text(json.dumps({"proxy": "http://127.0.0.1:7897"}), encoding="utf-8")
            yes = lambda url: True  # noqa: E731
            no = lambda url: False  # noqa: E731
            r = cli.resolve_proxy(None, ops, yes)
            self.assertEqual((r["configured"], r["injected"], r["source"]), (True, True, "ops.json"))
            r = cli.resolve_proxy(None, ops, no)
            self.assertEqual((r["configured"], r["injected"], r["reachable"]), (True, False, False))
            r = cli.resolve_proxy("http://10.0.0.1:1", ops, yes)
            self.assertEqual((r["url"], r["source"]), ("http://10.0.0.1:1", "--proxy"))
            r = cli.resolve_proxy("", ops, yes)
            self.assertEqual((r["configured"], r["injected"]), (False, False))
            r = cli.resolve_proxy(None, Path(t) / "missing.json", yes)
            self.assertEqual(r["configured"], False)

    def test_build_env_injects_or_clears(self):
        base = {"HTTPS_PROXY": "http://old:1", "http_proxy": "http://old:1", "PATH": "/bin"}
        env = cli.build_env(base, {"injected": True, "url": "http://127.0.0.1:7897"}, None)
        self.assertEqual((env["HTTPS_PROXY"], env["HTTP_PROXY"]), ("http://127.0.0.1:7897",) * 2)
        self.assertNotIn("http_proxy", env)
        self.assertEqual(env[P.ENV_REPO], P.DEFAULT_REPO)
        env = cli.build_env(base, {"injected": False}, Path("/r"))
        self.assertNotIn("HTTPS_PROXY", env)
        self.assertEqual(env[P.ENV_RULES_DIR], str(Path("/r")))


class TestLog(unittest.TestCase):
    def test_log_lines_and_subprocess_output_land_in_file(self):
        with tempfile.TemporaryDirectory() as t:
            lp = Path(t) / "logs" / "collector-x.log"
            log = cli.Log(lp, echo=False)
            log("hello")
            log.section("step")
            r = cli.run_cmd([sys.executable, "-c", "import os; print('cwd=' + os.getcwd()); print('v=' + os.environ['V'])"],
                            Path(t), log, {**os.environ, "V": "1"})
            self.assertEqual(r["rc"], 0)
            r2 = cli.run_cmd([sys.executable, "-c", "print('captured')"], Path(t), log, dict(os.environ), capture=True)
            self.assertEqual(r2["stdout"].strip(), "captured")
            log.close()
            text = lp.read_text(encoding="utf-8")
            self.assertIn("] hello", text)
            self.assertIn("===== ", text)
            self.assertIn("cwd=" + t, text)
            self.assertIn("v=1", text)
            self.assertIn("captured", text)
            self.assertRegex(text.splitlines()[0], r"^\[\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00\] hello$")


class TestArtifactGuard(unittest.TestCase):
    def test_artifact_ok(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "a.json"
            self.assertFalse(cli.artifact_ok(p)[0])
            p.write_text("{}", encoding="utf-8")
            self.assertEqual(cli.artifact_ok(p), (False, "empty json"))
            p.write_text('[{"error": "X"}]', encoding="utf-8")
            self.assertEqual(cli.artifact_ok(p), (False, "no programmes"))
            p.write_text('[{"programmes": 3}]', encoding="utf-8")
            self.assertTrue(cli.artifact_ok(p)[0])
            p.write_text("{not json", encoding="utf-8")
            self.assertFalse(cli.artifact_ok(p)[0])
            tsv = Path(t) / "m.tsv"
            tsv.write_text("h1\th2\n", encoding="utf-8")
            self.assertEqual(cli.artifact_ok(tsv), (False, "header only"))
            tsv.write_text("h1\th2\na\tb\n", encoding="utf-8")
            self.assertTrue(cli.artifact_ok(tsv)[0])

    def test_same_text_modulo_eol(self):
        with tempfile.TemporaryDirectory() as t:
            a, b, c = Path(t) / "a", Path(t) / "b", Path(t) / "c"
            a.write_bytes(b"1\r\n2\r\n")
            b.write_bytes(b"1\n2\n")
            c.write_bytes(b"1\n3\n")
            self.assertTrue(cli.same_text_modulo_eol(a, b))
            self.assertFalse(cli.same_text_modulo_eol(a, c))
            self.assertFalse(cli.same_text_modulo_eol(a, Path(t) / "missing"))

    def test_backup_and_restore(self):
        with tempfile.TemporaryDirectory() as t:
            paths = P.Paths(root=Path(t), rules_root=Path(t) / "rules", anchor=Path(t), cache_dir=None, out_dir=None)
            self.assertIsNone(cli.backup_artifact(paths, "cntv"))
            art = paths.artifact("tmp/cntv-tv.json")
            art.parent.mkdir(parents=True)
            art.write_text('{"c": []}', encoding="utf-8")
            bk = cli.backup_artifact(paths, "cntv")
            self.assertEqual(bk, paths.backup_dir / "cntv" / "cntv-tv.json")
            art.write_text("{}", encoding="utf-8")
            self.assertTrue(cli.restore_artifact(paths, "cntv", bk))
            self.assertEqual(art.read_text(encoding="utf-8"), '{"c": []}')
            self.assertFalse(cli.restore_artifact(paths, "cntv", None))


class TestSources(unittest.TestCase):
    def test_rule_source_rows_statuses(self):
        with tempfile.TemporaryDirectory() as t:
            paths = P.Paths(root=Path(t), rules_root=Path(t), anchor=Path(t), cache_dir=None, out_dir=None)
            meta = {"requests": 3, "hit": 3, "error": 0, "offline": 0, "skipped-breaker": 0, "channels": 1, "programmes": 3, "errors": []}
            for feed, m, data in (("ok-feed", meta, True),
                                  ("degraded-feed", {**meta, "error": 2, "hit": 1}, True),
                                  ("old-feed", None, False)):
                d = paths.raw_feed_dir(feed)
                d.mkdir(parents=True)
                if data:
                    (d / f"{D}.json").write_text("{}", encoding="utf-8")
                (d / f"{D}.meta.json").write_text(json.dumps(m or meta), encoding="utf-8")
            paths.raw_feed_dir("old-feed").joinpath("2026-12-04.json").write_text("{}", encoding="utf-8")
            paths.raw_feed_dir("empty-folder").mkdir()                               # 空目录且不在 --feed 列表：不是源，不列
            paths.raw_feed_dir("tvmao-zh").mkdir()
            paths.raw_feed_dir("tvmao-zh").joinpath(f"{D}.json").write_text("{}", encoding="utf-8")   # 适配器源：走另一张表
            paths.raw_feed_dir("dead-feed").mkdir()
            paths.raw_feed_dir("dead-feed").joinpath(f"{D}.meta.json").write_text(json.dumps({**meta, "hit": 0, "error": 3}), encoding="utf-8")
            rows = {r["id"]: r for r in cli.rule_source_rows(paths, D, ["ok-feed", "degraded-feed", "old-feed", "dead-feed", "ghost-feed", "cntv-zh"])}
            self.assertNotIn("empty-folder", rows)
            self.assertNotIn("tvmao-zh", rows)
            self.assertNotIn("cntv-zh", rows)
            self.assertEqual(rows["ok-feed"]["status"], "ok")
            self.assertEqual(rows["degraded-feed"]["status"], "degraded")
            self.assertEqual((rows["old-feed"]["status"], rows["old-feed"]["dataDate"]), ("stale", "2026-12-04"))
            self.assertEqual(rows["dead-feed"]["status"], "failed")
            self.assertEqual(rows["ghost-feed"]["status"], "missing")
            self.assertEqual(rows["ok-feed"]["programmes"], 3)

    def test_consecutive_failures_state(self):
        with tempfile.TemporaryDirectory() as t:
            sp = Path(t) / "state.json"
            rows = [{"id": "a", "status": "failed"}, {"id": "b", "status": "ok"}, {"id": "c", "status": "skipped"}]
            now = datetime.fromisoformat("2026-12-05T03:30:00+08:00")
            cli.update_source_state(sp, rows, now)
            cli.update_source_state(sp, rows, now)
            st = json.loads(sp.read_text(encoding="utf-8"))
            self.assertEqual(st["a"]["consecutiveFailures"], 2)
            self.assertEqual(st["b"]["consecutiveFailures"], 0)
            self.assertEqual(st["b"]["lastSuccessAt"], "2026-12-05T03:30:00+08:00")
            self.assertEqual(rows[0]["consecutiveFailures"], 2)
            self.assertEqual(st["c"]["lastStatus"], "skipped")
            self.assertNotIn("lastSuccessAt", st["c"])

    def test_markdown_marks_red_and_lists_coverage(self):
        run = {"D": D, "rc": 4, "stage": "quality", "startedAt": "a", "finishedAt": "b", "durationSec": 1, "stepsSource": "x",
               "proxy": {"configured": True, "url": "http://p:1", "source": "ops.json", "reachable": False, "injected": False},
               "sources": [{"id": "feed-a", "kind": "rule", "status": "failed", "inOutput": 0, "requests": 3, "hit": 0, "stale": 0,
                            "error": 3, "offline": 0, "breakerSkip": 0, "channels": 0, "errors": ["boom"], "dataDate": None,
                            "consecutiveFailures": 3},
                           {"id": "cntv-zh", "kind": "adapter", "status": "ok", "inOutput": 5, "steps": {"cntv": "ok"}, "consecutiveFailures": 0}],
               "coverage": {"attempted": 10, "withDataAnyFace": 6, "publishable": 4, "bySourceProgrammes": {"cntv-zh": 5},
                            "bySourceChannels": {"cntv-zh": 1}, "collectionOnly": []},
               "steps": [{"phase": "quality", "name": "quality", "status": "failed", "rc": 1, "secs": 0.5, "note": ""}], "release": None}
        md = cli.render_markdown(run)
        self.assertIn("❌ 失败（rc=4, stage=quality）", md)
        self.assertIn("| 规范频道 attempted | 10 |", md)
        self.assertIn("🔴 feed-a", md)
        self.assertIn("| cntv-zh | adapter | ok |", md)
        self.assertIn("boom", md)
        self.assertIn("端口不可达", md)


class TestCacheAndOut(unittest.TestCase):
    def test_sync_cache_restore_then_persist(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / "repo"
            (root / "tmp" / "exec-cache").mkdir(parents=True)
            (root / "tmp" / "archive-2026-12-05").mkdir()
            (root / "tmp" / "exec-cache" / "a.json").write_text("{}", encoding="utf-8")
            (root / "tmp" / "archive-2026-12-05" / "site.tar.gz").write_text("x", encoding="utf-8")
            paths = P.Paths(root=root, rules_root=root / "rules", anchor=root, cache_dir=Path(t) / "cache", out_dir=None)
            self.assertEqual(cli.sync_cache(paths, "restore"), {"mode": "restore", "copied": 0})
            self.assertEqual(cli.sync_cache(paths, "persist"), {"mode": "persist", "copied": 1})
            self.assertTrue((Path(t) / "cache" / "tmp" / "exec-cache" / "a.json").exists())
            self.assertFalse((Path(t) / "cache" / "tmp" / "archive-2026-12-05").exists())
            # 新仓库：restore 只补缺失文件，不覆盖本地已有的
            root2 = Path(t) / "repo2"
            (root2 / "tmp" / "exec-cache").mkdir(parents=True)
            (root2 / "tmp" / "exec-cache" / "a.json").write_text('{"local": 1}', encoding="utf-8")
            paths2 = P.Paths(root=root2, rules_root=root2 / "rules", anchor=root2, cache_dir=Path(t) / "cache", out_dir=None)
            paths2.artifact("tmp/exec-cache/b.json").write_text("{}", encoding="utf-8")
            self.assertEqual(cli.sync_cache(paths2, "restore"), {"mode": "restore", "copied": 0})   # a 已存在，缓存里没有 b
            self.assertEqual(paths2.artifact("tmp/exec-cache/a.json").read_text(encoding="utf-8"), '{"local": 1}')
            self.assertEqual(cli.sync_cache(P.Paths(root=root2, rules_root=root, anchor=root, cache_dir=None, out_dir=None), "persist"),
                             {"mode": "persist", "skipped": "no cache dir"})

    def test_copy_outputs(self):
        with tempfile.TemporaryDirectory() as t:
            paths = P.Paths(root=Path(t), rules_root=Path(t), anchor=Path(t), cache_dir=None, out_dir=Path(t) / "out")
            self.assertEqual(cli.copy_outputs(paths, D), [])
            paths.bundle_dir(D).mkdir(parents=True)
            (paths.bundle_dir(D) / "manifest.json").write_text("{}", encoding="utf-8")
            paths.state_dir.mkdir(parents=True)
            paths.run_json(D).write_text("{}", encoding="utf-8")
            paths.summary_md(D).write_text("# s", encoding="utf-8")
            copied = cli.copy_outputs(paths, D)
            self.assertEqual(sorted(copied), sorted([f"bundle/{D}/", f"run-{D}.json", f"summary-{D}.md"]))
            self.assertTrue((Path(t) / "out" / "bundle" / D / "manifest.json").exists())
            self.assertTrue((Path(t) / "out" / f"summary-{D}.md").exists())


class TestMainEndToEnd(RepoCase):
    def test_full_run_without_publish_token(self):
        rc = self.run_main(["--date", D])
        self.assertEqual(rc, 0, self.out.getvalue())
        run = json.loads((self.repo / "tmp" / "collector" / f"run-{D}.json").read_text(encoding="utf-8"))
        self.assertEqual(run["rc"], 0)
        self.assertEqual(run["stage"], "ok")
        self.assertEqual([s["name"] for s in run["steps"]][-3:], ["bundle", "corrections", "publish"])
        self.assertEqual({s["status"] for s in run["steps"]}, {"ok"})
        srcs = {s["id"]: s for s in run["sources"]}
        self.assertEqual(srcs["cntv-zh"]["status"], "ok")
        self.assertEqual(srcs["feed-a"]["status"], "ok")
        self.assertEqual(srcs["feed-b"]["inOutput"], 7)
        self.assertEqual(run["coverage"]["attempted"], 10)
        self.assertTrue(run["release"]["dry_run"])                     # 没有 GITHUB_TOKEN → archive_release 只打印计划
        self.assertTrue((self.repo / "tmp" / "collector" / f"summary-{D}.md").exists())
        self.assertTrue((self.repo / "logs" / f"collector-{D}.log").exists())
        self.assertTrue((self.base / "out" / "bundle" / D / "manifest.json").exists())
        self.assertTrue((self.base / "cache" / "tmp" / "cntv-tv.json").exists())
        self.assertIn('"ok": true', self.out.getvalue())
        self.assertIn("--date " + D, (self.repo / "logs" / f"collector-{D}.log").read_text(encoding="utf-8"))

    def test_skip_fetch_and_skip_publish(self):
        rc = self.run_main(["--date", D, "--skip-fetch", "--skip-publish", "--no-cache", "--no-out"])
        self.assertEqual(rc, 0, self.out.getvalue())
        run = json.loads((self.repo / "tmp" / "collector" / f"run-{D}.json").read_text(encoding="utf-8"))
        st = {s["name"]: s["status"] for s in run["steps"]}
        self.assertEqual((st["cnrtv_media"], st["cntv"], st["rules"]), ("skipped",) * 3)
        self.assertEqual(st["align"], "ok")
        self.assertEqual(st["publish"], "skipped")
        self.assertFalse((self.base / "cache").exists())
        self.assertFalse((self.base / "out").exists())
        self.assertFalse((self.repo / "tmp" / "cntv-tv.json").exists())
        srcs = {s["id"]: s for s in run["sources"]}
        self.assertEqual(srcs["cntv-zh"]["status"], "skipped")
        self.assertEqual(srcs["feed-a"]["status"], "skipped")            # 规则步没跑：不计成败
        self.assertEqual(srcs["cnrtv-cn"]["status"], "skipped")          # 只看联网步，align 跑了不算抓到数据

    def test_quality_gate_failure_maps_to_4_and_stops(self):
        rc = self.run_main(["--date", D, "--no-cache", "--no-out"], FAKE_QUALITY_RC="1")
        self.assertEqual(rc, 4)
        run = json.loads((self.repo / "tmp" / "collector" / f"run-{D}.json").read_text(encoding="utf-8"))
        self.assertEqual(run["stage"], "quality")
        self.assertEqual([s["name"] for s in run["steps"]][-1], "quality")
        self.assertNotIn("bundle", {s["name"] for s in run["steps"]})

    def test_unreachable_source_keeps_old_artifact_and_continues(self):
        # 第一轮：正常，留下旧产物；第二轮：cntv 返回 0 但写出空产物 → 回滚旧产物、记 stale、流程继续
        self.assertEqual(self.run_main(["--date", D, "--no-out", "--skip-publish"]), 0, self.out.getvalue())
        old = (self.repo / "tmp" / "cntv-tv.json").read_text(encoding="utf-8")
        # meta.generatedAt 截断到秒：隔开一秒，第二轮才一定能判出「旧产物」
        time.sleep(1.1)
        rc = self.run_main(["--date", D, "--no-cache", "--no-out", "--skip-publish"], FAKE_CNTV="empty", FAKE_RULES_FAIL_FEED="feed-a")
        self.assertEqual(rc, 0, self.out.getvalue())
        self.assertEqual((self.repo / "tmp" / "cntv-tv.json").read_text(encoding="utf-8"), old)   # 旧产物保留
        run = json.loads((self.repo / "tmp" / "collector" / f"run-{D}.json").read_text(encoding="utf-8"))
        st = {s["name"]: s for s in run["steps"]}
        self.assertEqual(st["cntv"]["status"], "stale")
        self.assertIn("kept old artifact", st["cntv"]["note"])
        self.assertEqual(st["rules"]["status"], "failed")           # exec_rules 对失败源返回非零
        srcs = {s["id"]: s for s in run["sources"]}
        self.assertEqual(srcs["cntv-zh"]["status"], "stale")
        self.assertEqual(srcs["feed-a"]["status"], "stale")        # 同日重跑：本次无新产出，保留更早一次运行的产物（meta 早于本次开始）
        self.assertEqual(srcs["feed-a"]["consecutiveFailures"], 1)
        self.assertEqual(srcs["feed-b"]["status"], "ok")
        self.assertIn("| feed-a | rule | stale |", (self.repo / "tmp" / "collector" / f"summary-{D}.md").read_text(encoding="utf-8"))

    def test_strict_fetch_stops_with_3(self):
        rc = self.run_main(["--date", D, "--no-cache", "--no-out", "--skip-publish", "--strict-fetch"], FAKE_RULES_FAIL_FEED="feed-a")
        self.assertEqual(rc, 3)
        run = json.loads((self.repo / "tmp" / "collector" / f"run-{D}.json").read_text(encoding="utf-8"))
        self.assertEqual(run["stage"], "fetch")
        self.assertEqual([s["name"] for s in run["steps"]][-1], "rules")

    def test_preflight_errors_are_usage_exit(self):
        with mock.patch.dict(os.environ, {"CNEPG_ROOT": str(self.base / "nowhere"), "CNRTINFOS_PATH": str(self.base / "noanchor")}), \
             contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--date", D]), 2)
        with mock.patch.dict(os.environ, self.env(), clear=False), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--date", D, "--rules-dir", str(self.base / "norules")]), 2)
        with mock.patch.dict(os.environ, self.env(), clear=False), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                cli.main(["--date", "bad"])
            self.assertEqual(cm.exception.code, 2)


class TestPaths(unittest.TestCase):
    def test_defaults_and_overrides(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / "repo"
            (root / "rules" / "rules").mkdir(parents=True)
            (root / "rules" / "sources").mkdir()
            p = P.from_env({"CNEPG_ROOT": str(root), "CNEPG_CACHE_DIR": "", "CNEPG_OUT_DIR": ""})
            self.assertEqual(p.rules_root, root / "rules")                                   # 默认规则根 = <仓库根>/rules
            self.assertEqual(p.rules_dir, root / "rules" / "rules")
            self.assertEqual(p.sources_dir, root / "rules" / "sources")
            self.assertEqual(p.channel_map, root / "rules" / "cnrtv-channel-map.tsv")
            self.assertEqual(p.ops_json, root / "epg" / "ops.json")                    # 运行配置仍在 epg/
            p3 = P.from_env({"CNEPG_ROOT": str(root), "CNEPG_RULES_DIR": str(root / "elsewhere"), "CNEPG_CACHE_DIR": "", "CNEPG_OUT_DIR": ""})
            self.assertEqual((p3.rules_root, p3.ops_json), ((root / "elsewhere").resolve(), root / "epg" / "ops.json"))   # CNEPG_RULES_DIR 只改规则根
            self.assertEqual(p.anchor, root.parent / "cnrtinfos")
            self.assertIsNone(p.cache_dir)
            self.assertIsNone(p.out_dir)
            p2 = P.from_env({"CNEPG_ROOT": str(root), "CNEPG_RULES_DIR": str(root / "rules"), "CNEPG_OUT_DIR": str(root / "o")}, rules_root=root / "x")
            self.assertEqual((p2.rules_root, p2.rules_dir, p2.schema_dir), (root / "x", root / "x" / "rules", root / "x" / "schema"))
            self.assertEqual(p2.artifact("tmp/a/b.json"), root / "tmp" / "a" / "b.json")
            self.assertEqual(p2.bundle_dir(D), root / "dist" / "bundle" / D)
            self.assertEqual(p2.log_file(D).name, f"collector-{D}.log")


if __name__ == "__main__":
    unittest.main(verbosity=2)
