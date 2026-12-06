#!/usr/bin/env python3
"""通用执行器：规则层（rules/rules/<feed_id>.yaml）→ 原始节目单（data/raw/<feed>/<D>.json）。

流程：fetch（缓存 TTL / 限流 throttleMs / 重试 retries / 熔断 breaker / UA；runtime.render: true 时用 Playwright 取渲染后的 HTML）→ parse（json-path / xmltv / html-regex）
      → normalize（ISO 8601 +08:00；跨零点归起始日；e<=s 则 e+1 天；只有开始时间时结束取下一档开始，最后一档 +30 分钟）
      → 落 data/raw/<feed>/<D>.json，结构与现 adapter 产物一致：{channel_id: [{s, e, title}]}（另写 <D>.meta.json 记请求统计）。

用法：
  python scripts/exec_rules.py                     # 跑全部纯 DSL 源（adapter 为 null 的规则）
  python scripts/exec_rules.py --feed cntv-zh      # 只跑指定源（可重复）
  python scripts/exec_rules.py --dry-run           # 只打印计划（请求清单 / 缓存命中 / 输出路径），不联网、不落盘
  python scripts/exec_rules.py --check             # 只校验规则（schema + 语义），任一不过非零退出
  python scripts/exec_rules.py --offline           # 只用缓存，不联网（缓存缺失或过期的源记为 skipped）
  python scripts/exec_rules.py --today YYYY-MM-DD  # 指定 D（默认 +08:00 当前日期；对拍时与 adapter 产物对齐）
  python scripts/exec_rules.py --force-fetch       # 越过管线门禁强制联网

缓存固定在 tmp/exec-cache/<feed>/，与 adapters 的 tmp/cnrtv-cache、tmp/tvmao-cache 隔离，后台采集管线运行期间互不写入。
联网门禁：tmp/pipeline-state.json 的 ok 不为 true 时视为「后台采集管线仍在运行」，不发请求（--force-fetch 越过；--offline 永不联网）。
熔断：同一源连续 breaker 次请求失败 → 余下请求跳过；状态记在 tmp/exec-cache/_breaker.json，breaker_cooldown 秒内的下一次运行直接跳过该源。

DSL 只收三类取数（json-path / xmltv / html-regex）；html-regex 可用 parse.group.json 取「JSON 包 HTML」的频道块（RTHK），
requests.per=day 按天请求（一页含全部频道），xmltv 的 .gz 直链按魔数自动解压（kuke31）。
更复杂的源（Nuxt devalue payload、XHR、签名等）在规则里 adapter 填 Python handler 模块名（scripts/adapters/<adapter>.py，
契约见 AdapterContext）：本执行器负责缓存 / 限流 / 重试 / 熔断 / UA 与落盘，取数与解析交给 handler。
依赖：仅标准库；有 pyyaml + jsonschema 时用完整实现，否则回退到 gen_sources_tsv.py 同款的标准库子集解析 / 校验器。
渲染型源：规则 runtime.render: true 时取数改用 Playwright（headless chromium，UA = runtime.ua，locale zh-CN）加载页面后取 page.content()，
      再走既有 parse。可选 runtime.render_click（CSS 选择器，多个用 " && " 连接，支持 {key} / {date} / {offset} 占位）在取 HTML 前依次点击频道 / 日期，
      render_selector 等待节目表容器出现，render_wait_ms 为每次点击后的等待；同一 URL 不同点击序列分别缓存。
      媒体请求（video/audio 资源与 .m3u8 / .ts / .mp4 等直链）一律拦截：只取节目单元数据，不下载媒体，不取播放地址。
      浏览器复用本机 %LOCALAPPDATA%/ms-playwright（pip install playwright==1.63.0 对应 chromium-1243，不下载浏览器）；未安装时只有渲染型源报错。
      runtime.no_data_statuses（如 "404 502"）：这些 HTTP 状态视为「该日期无节目表」，记 empty，不重试、不计熔断、不写缓存。
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))
from collector.paths import resolve_rules_root  # noqa: E402  规则根目录（CNEPG_RULES_DIR，默认 <仓库根>/rules/）
TZ = timezone(timedelta(hours=8))
RULES_ROOT = resolve_rules_root(ROOT)
RULES_DIR = RULES_ROOT / "rules"
SCHEMA_PATH = RULES_ROOT / "schema" / "rule.schema.json"
SOURCES_DIR = RULES_ROOT / "sources"
CACHE_ROOT = ROOT / "tmp" / "exec-cache"
OUT_ROOT = ROOT / "data" / "raw"
PIPELINE_STATE = ROOT / "tmp" / "pipeline-state.json"
BREAKER_STATE = CACHE_ROOT / "_breaker.json"
UA_DEFAULT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
RUNTIME_DEFAULTS = {
    "cache_ttl": 21600, "throttleMs": 300, "retries": 3, "retry_backoff": 1.0, "timeout": 25.0,
    "breaker": 5, "breaker_cooldown": 21600, "ua": UA_DEFAULT, "headers": {}, "tls_verify": True,
    # 渲染型源；默认值全部等于「不渲染」，既有源行为不变
    "render": False, "render_click": "", "render_selector": "", "render_wait_ms": 1000, "render_timeout_ms": 45000,
    "render_until": "networkidle", "no_data_statuses": "",
}
RENDER_MEDIA_RE = re.compile(r"\.(m3u8|ts|m2ts|mp4|m4v|flv|webm|mp3|m4a|aac|ogg)(\?|#|$)", re.I)
PARSE_TYPES = ("json-path", "xmltv", "html-regex")
WEEKDAY_CHARS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
EXIT_FAIL = 1


class RuleError(Exception):
    pass


class RenderError(RuntimeError):
    """Playwright 渲染失败（未安装 / 导航超时 / 点不到元素等）。"""


class NoData(Exception):
    """HTTP 状态在 runtime.no_data_statuses 内：该日期无节目表，不算取数失败。"""

    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


def no_data_codes(runtime: dict) -> set[int]:
    return {int(tok) for tok in re.split(r"[\s,]+", str(runtime.get("no_data_statuses") or "").strip()) if tok}


def is_media_request(resource_type: str, url: str) -> bool:
    """渲染时拦截的请求：video / audio 资源，以及流媒体直链（.m3u8 / .ts / .mp4 …）。只取节目单元数据，不下载媒体。"""
    return resource_type == "media" or bool(RENDER_MEDIA_RE.search(url.split("#", 1)[0]))


def click_variant(rule: dict, key: str | None, day: date | None, today: date) -> str:
    """runtime.render_click（" && " 连接的 CSS 选择器）按请求代入 {key} / {date} / {offset}（目标日相对 D 的天数）。
    返回值同时作为缓存键后缀：同一 URL 不同点击 = 不同缓存文件。"""
    out = []
    for sel in re.split(r"&&", str((rule.get("runtime") or {}).get("render_click") or "")):
        sel = sel.strip()
        if not sel:
            continue
        sel = sel.replace("{key}", key or "")
        if day is not None:
            sel = sel.replace("{date}", day.isoformat()).replace("{offset}", str((day - today).days))
        out.append(sel)
    return "\n".join(out)


# ---------- 配置读取与校验 ----------

def load_yaml(path: Path) -> dict:
    where = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else str(path)
    try:
        import yaml  # type: ignore
    except ImportError:
        from gen_sources_tsv import SourceError, _stdlib_load  # noqa: PLC0415
        try:
            doc = _stdlib_load(path.read_text(encoding="utf-8"), where)
        except (SourceError, OSError, UnicodeDecodeError) as exc:
            raise RuleError(str(exc)) from exc
    else:
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
            raise RuleError(f"{where}: YAML 解析失败：{exc}") from exc
    if not isinstance(doc, dict):
        raise RuleError(f"{where}: 顶层必须是映射（key: value）")
    return doc


def load_schema() -> dict:
    try:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONError) as exc:
        raise RuleError(f"schema 读取失败 {SCHEMA_PATH.relative_to(ROOT).as_posix()}：{exc}") from exc
    return schema


def _type_ok(value, name: str) -> bool:
    if name == "null":
        return value is None
    if name == "boolean":
        return isinstance(value, bool)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "string":
        return isinstance(value, str)
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    raise RuleError(f"schema: 标准库回退校验器不支持 type {name!r}")


def _resolve_ref(node: dict, root: dict) -> dict:
    if "$ref" in node:
        target = root
        for part in node["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        merged = {k: v for k, v in node.items() if k != "$ref"}
        merged.update({k: v for k, v in target.items() if k not in merged})
        return merged
    return node


def _stdlib_validate(doc, schema: dict, where: str) -> list[str]:
    """标准库回退校验器：type / enum / const / required / properties / additionalProperties / items /
    minimum / maximum / minLength / maxLength / pattern / anyOf / oneOf / allOf / $ref（仅 #/$defs 内部引用）。"""
    supported = {"type", "enum", "const", "required", "properties", "additionalProperties", "items", "minimum", "maximum",
                 "minLength", "maxLength", "pattern", "anyOf", "oneOf", "allOf", "if", "then", "else", "$ref", "$defs", "$schema", "$id", "title",
                 "description", "default"}
    bad = set(schema) - supported
    if bad:
        raise RuleError(f"schema: 标准库回退校验器不支持关键字 {sorted(bad)}（请安装 jsonschema）")

    def check(value, node, path) -> list[str]:
        node = _resolve_ref(node, schema)
        at = f"{where}: {path or '<root>'}"
        errors: list[str] = []
        if "type" in node:
            types = node["type"] if isinstance(node["type"], list) else [node["type"]]
            if not any(_type_ok(value, t) for t in types):
                return [f"{at}: {value!r} 不是 {node['type']}"]
        if "enum" in node and not any(type(value) is type(i) and value == i for i in node["enum"]):
            errors.append(f"{at}: {value!r} 不在枚举 {node['enum']} 中")
        if "const" in node and value != node["const"]:
            errors.append(f"{at}: {value!r} 应为常量 {node['const']!r}")
        if isinstance(value, str):
            if "minLength" in node and len(value) < node["minLength"]:
                errors.append(f"{at}: 长度 {len(value)} < minLength {node['minLength']}")
            if "maxLength" in node and len(value) > node["maxLength"]:
                errors.append(f"{at}: 长度 {len(value)} > maxLength {node['maxLength']}")
            if "pattern" in node and not re.search(node["pattern"], value):
                errors.append(f"{at}: {value!r} 不匹配 {node['pattern']!r}")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in node and value < node["minimum"]:
                errors.append(f"{at}: {value!r} < minimum {node['minimum']}")
            if "maximum" in node and value > node["maximum"]:
                errors.append(f"{at}: {value!r} > maximum {node['maximum']}")
        if isinstance(value, dict):
            for key in node.get("required", []):
                if key not in value:
                    errors.append(f"{at}: 缺少必填字段 {key!r}")
            props = node.get("properties", {})
            for key, child in value.items():
                if key in props:
                    errors += check(child, props[key], f"{path}/{key}" if path else key)
                elif "additionalProperties" in node:
                    extra = node["additionalProperties"]
                    if extra is False:
                        errors.append(f"{at}: 不允许的字段 {key!r}")
                    elif isinstance(extra, dict):
                        errors += check(child, extra, f"{path}/{key}" if path else key)
        if isinstance(value, list) and isinstance(node.get("items"), dict):
            for i, item in enumerate(value):
                errors += check(item, node["items"], f"{path}/{i}")
        for key in ("anyOf", "oneOf"):
            if key in node:
                hits = [sub for sub in node[key] if not check(value, sub, path)]
                if (key == "anyOf" and not hits) or (key == "oneOf" and len(hits) != 1):
                    errors.append(f"{at}: 不满足 {key}（匹配 {len(hits)} 个分支）")
        if "allOf" in node:
            for sub in node["allOf"]:
                errors += check(value, sub, path)
        if "if" in node:                                    # JSON Schema 条件：if 成立走 then，否则走 else
            branch = node["then"] if not check(value, node["if"], path) else node.get("else", {})
            errors += check(value, branch, path)
        return errors

    return check(doc, schema, "")


def validate_rule(doc: dict, schema: dict, where: str) -> tuple[list[str], str]:
    try:
        import jsonschema  # type: ignore
    except ImportError:
        return _stdlib_validate(doc, schema, where), "stdlib fallback（未用 pyyaml/jsonschema）"
    validator_cls = jsonschema.validators.validator_for(schema)
    validator_cls.check_schema(schema)
    errors = sorted(validator_cls(schema).iter_errors(doc), key=lambda e: list(e.absolute_path))
    return [f"{where}: {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in errors], "jsonschema"


def semantic_check(doc: dict, path: Path) -> list[str]:
    """schema 表达不了的约束。"""
    where = path.relative_to(ROOT).as_posix()
    errors: list[str] = []
    feed_id = doc.get("feed_id")
    if feed_id != path.stem:
        errors.append(f"{where}: feed_id {feed_id!r} 与文件名 {path.stem!r} 不一致")
    source = doc.get("source", feed_id)
    if not (SOURCES_DIR / f"{source}.yaml").exists():
        errors.append(f"{where}: 源登记 rules/sources/{source}.yaml 不存在")
    parse, time_cfg, mapping, req = doc.get("parse", {}), doc.get("time", {}), doc.get("mapping", {}), doc.get("requests", {})
    if doc.get("adapter") is None:
        if parse.get("type") == "json-path" and not parse.get("items"):
            errors.append(f"{where}: json-path 需要 parse.items")
        if parse.get("days") and (parse.get("type") != "json-path" or "{day}" not in (parse.get("items") or "")):
            errors.append(f"{where}: parse.days 只用于 json-path，且 parse.items 需含 {{day}} 占位符")
        if parse.get("type") == "html-regex" and not (parse.get("row") or {}).get("regex"):
            errors.append(f"{where}: html-regex 需要 parse.row.regex")
        if parse.get("type") == "html-regex" and parse.get("fallback") and not (parse.get("expand") or {}).get("columns"):
            errors.append(f"{where}: parse.fallback 需要配合 parse.expand（回退行按单标题铺满）")
        if parse.get("jsonp") and parse.get("type") != "json-path":
            errors.append(f"{where}: parse.jsonp 只用于 json-path")
    if time_cfg.get("mode") in ("relative", "cross-day") and not time_cfg.get("end"):
        errors.append(f"{where}: time.mode={time_cfg.get('mode')} 需要 time.end")
    if time_cfg.get("mode") == "absolute" and time_cfg.get("start") is None:
        errors.append(f"{where}: absolute 需要 time.start")
    if time_cfg.get("anchor") == "monday" and doc.get("adapter") is None:
        anchored = (parse.get("day") or {}).get("anchor") or parse.get("expand")
        if not anchored:
            errors.append(f"{where}: time.anchor=monday 需要 parse.day.anchor 或 parse.expand 提供日期锚点")
    method = mapping.get("method")
    if method == "manual" and not (mapping.get("file") and mapping.get("key_column") and mapping.get("channel_column")) \
            and not mapping.get("channels"):
        errors.append(f"{where}: mapping.method=manual 需要 file+key_column+channel_column 或 channels")
    if method in ("name", "name-norm", "contain") and not mapping.get("registry"):
        errors.append(f"{where}: mapping.method={method} 需要 mapping.registry")
    if method == "manual" and mapping.get("file") and not mapping.get("channels") and req.get("per") == "feed" \
            and doc.get("adapter") is None \
            and not (parse.get("group") or {}).get("split") and not (parse.get("group") or {}).get("json") \
            and parse.get("type") != "xmltv":
        errors.append(f"{where}: per=feed 且用映射文件时需要 parse.group 把文档切成频道块（xmltv 除外：键取自 channel id）")
    if (parse.get("group") or {}).get("json") and parse.get("type") != "html-regex":
        errors.append(f"{where}: parse.group.json 只用于 html-regex")
    if (parse.get("group") or {}).get("json") and (parse.get("group") or {}).get("split"):
        errors.append(f"{where}: parse.group 的 split 与 json 只能二选一")
    url = req.get("url", "")
    if "{week}" in url and req.get("week_index") != "iso":
        errors.append(f"{where}: url 含 {{week}} 需要 requests.week_index: iso")
    if "{date}" in url and req.get("per") not in ("channel-day", "day"):
        errors.append(f"{where}: url 含 {{date}} 只在 requests.per=channel-day / day 下有意义")
    if req.get("per") in ("channel-day", "day") and not (req.get("days") or _source_days(source)):
        errors.append(f"{where}: per={req.get('per')} 需要 requests.days 或源登记的 days")
    if req.get("per") == "day" and "{date}" not in url:
        errors.append(f"{where}: per=day 的 url 需要含 {{date}}")
    if req.get("per") == "day" and time_cfg.get("anchor") == "monday" and not (parse.get("day") or {}).get("split"):
        errors.append(f"{where}: per=day 且 time.anchor=monday 时需要 parse.day.split 提供天块")
    if req.get("index") and req.get("per") != "channel":
        errors.append(f"{where}: requests.index 只配合 per=channel")
    click = str((doc.get("runtime") or {}).get("render_click") or "")
    if "{key}" in click and req.get("per") not in ("channel", "channel-day"):
        errors.append(f"{where}: runtime.render_click 含 {{key}} 需要 requests.per=channel / channel-day")
    if ("{date}" in click or "{offset}" in click) and req.get("per") not in ("channel-day", "day"):
        errors.append(f"{where}: runtime.render_click 含 {{date}} / {{offset}} 需要 requests.per=channel-day / day")
    return errors


def _source_days(feed_id: str):
    path = SOURCES_DIR / f"{feed_id}.yaml"
    if not path.exists():
        return None
    try:
        return load_yaml(path).get("days")
    except RuleError:
        return None


def load_rule(feed_id: str, schema: dict | None = None) -> dict:
    path = RULES_DIR / f"{feed_id}.yaml"
    if not path.exists():
        raise RuleError(f"规则文件不存在 rules/rules/{feed_id}.yaml")
    doc = load_yaml(path)
    errors, _ = validate_rule(doc, schema or load_schema(), path.relative_to(ROOT).as_posix())
    errors += semantic_check(doc, path)
    if errors:
        raise RuleError("\n".join(errors))
    return doc


def load_rules(feed_ids: list[str] | None = None) -> tuple[dict[str, dict], list[str], str]:
    schema = load_schema()
    files = sorted(RULES_DIR.glob("*.yaml"))
    files = [f for f in files if f.stem != "diff-whitelist" and (not feed_ids or f.stem in feed_ids)]
    rules, errors, validator = {}, [], ""
    for path in files:
        where = path.relative_to(ROOT).as_posix()
        try:
            doc = load_yaml(path)
        except RuleError as exc:
            errors.append(str(exc))
            continue
        found, validator = validate_rule(doc, schema, where)
        errors += found + semantic_check(doc, path)
        if not found:
            rules[doc.get("feed_id", path.stem)] = doc
    for feed_id in feed_ids or []:
        if feed_id not in rules and not any(feed_id in e for e in errors):
            errors.append(f"rules/rules/{feed_id}.yaml: 规则文件不存在")
    return rules, errors, validator


# ---------- 映射 ----------

def read_tsv(path: Path) -> list[dict]:
    """表头 = 首个非空行（允许以 # 开头，如 upstream-channels.tsv）；其后以 # 开头的行是注释。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    rows, header = [], None
    for line in lines:
        if not line.strip():
            continue
        if header is None:
            if line.startswith("#") and "\t" not in line:
                continue
            header = [c.strip() for c in (line[1:] if line.startswith("#") else line).split("\t")]
            continue
        if line.startswith("#"):
            continue
        rows.append(dict(zip(header, line.split("\t"))))
    return rows


def _resolve_registry_path(spec: str) -> Path:
    """规则里的 registry.file：CNRTINFOS_PATH 覆盖目录，否则按规则相对仓库根解析。"""
    import os
    env = os.environ.get("CNRTINFOS_PATH")
    if env:
        return Path(env) / "dist" / Path(spec).name
    return (ROOT / spec).resolve()


def registry_doc(spec: dict) -> dict:
    """读频道名录：本地文件优先，缺失时按 CNRTINFOS_REF 从 CNRTINFOS_CDN 回落（见 collector/anchor.py）。

    回落只在规则真的用到名录（name / name-norm / contain）时发生；离线环境照旧报错。
    """
    path = _resolve_registry_path(spec["file"])
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    from collector import anchor as A
    from collector.paths import from_env
    try:
        return A.load_registry(from_env())
    except A.AnchorError as exc:
        raise RuleError(f"{exc}（也可用环境变量 CNRTINFOS_PATH 指定目录）") from exc


def norm_cnepg(s: str) -> str:
    """与 scripts/build_unified._norm 同款。"""
    s = re.sub(r"节目时间表|时间表|节目表|广播电台|人民广播电台|广播|电台|频率", "", s or "")
    return re.sub(r"[\s·・\-—_()（）]", "", s).lower()


NORMS = {"none": lambda s: (s or "").strip(), "cnepg": norm_cnepg}


def page_name(rule: dict, raw_name: str) -> str:
    spec = rule.get("mapping", {}).get("name_from") or {}
    if spec.get("regex"):
        m = re.search(spec["regex"], raw_name or "")
        if m:
            return m.group(1)
    strip = spec.get("else_strip")
    return (raw_name or "").replace(strip, "") if strip else (raw_name or "")


def build_mapping(rule: dict) -> tuple[dict[str, str], dict[str, str]]:
    """返回 (上游键 → channel_id, 上游键 → 上游名)。name / name-norm / contain 的映射在解析后按页面名进行，
    此时上游键 → 键本身（占位），真正的 channel_id 由 map_by_name() 给出。"""
    mapping = rule.get("mapping", {})
    method = mapping["method"]
    if method in ("name", "name-norm", "contain"):
        return {}, {}
    channels = mapping.get("channels")
    if channels:
        return dict(channels), {}
    if method == "id-equal":
        return {}, {}
    path = ROOT / mapping["file"]
    if not path.exists():
        raise RuleError(f"映射文件不存在 {mapping['file']}")
    key_col, cid_col, where = mapping["key_column"], mapping["channel_column"], mapping.get("where") or {}
    first_wins, out, seen_cids = mapping.get("first_wins", True), {}, set()
    for row in read_tsv(path):
        if any(str(row.get(k, "")) != str(v) for k, v in where.items()):
            continue
        key, cid = (row.get(key_col) or "").strip(), (row.get(cid_col) or "").strip()
        if not key or not cid:
            continue
        if first_wins and cid in seen_cids:
            continue
        seen_cids.add(cid)
        out.setdefault(key, cid)
    return out, {}


def load_registry(rule: dict) -> list[dict]:
    spec = rule["mapping"]["registry"]
    doc = registry_doc(spec)
    channels = doc[spec.get("channels", "channels")]
    return channels if isinstance(channels, list) else list(channels.values())


def map_by_name(rule: dict, names: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """name / name-norm / contain：上游键 → channel_id；返回 (映射结果, 上游键 → 用于匹配的名)。"""
    mapping = rule["mapping"]
    norm = NORMS[mapping.get("norm", "none")]
    method = mapping["method"]
    index: dict[str, list[str]] = {}
    for ch in load_registry(rule):
        names_ = [ch.get(mapping["registry"].get("name", "name"))] + list(ch.get(mapping["registry"].get("aliases", "aliases")) or [])
        for name in names_:
            if name:
                index.setdefault(norm(str(name)), []).append(ch[mapping["registry"].get("id", "id")])
    out, used = {}, {}
    for key, raw in names.items():
        needle = norm(page_name(rule, raw))
        if not needle:
            continue
        cids = []
        if method != "contain":
            cids = index.get(needle, [])
        else:
            hits = {cid for name, ids in index.items() if name and (name in needle or needle in name) for cid in ids}
            cids = sorted(hits, key=lambda c: -len(c))
        if cids:
            out[key] = cids[0]
            used[key] = needle
    return out, used


# ---------- 请求计划 ----------

@dataclass
class Request:
    url: str
    key: str | None = None       # 上游键；索引页为 None
    date: date | None = None     # channel-day 的目标日期
    label: str = ""              # 缓存文件名前缀（可读）
    variant: str = ""            # 渲染点击序列（runtime.render_click 代入占位符后），也用作缓存键后缀


def week_index(day: date, today: date) -> int:
    """tvmao 式周序号：ISO 周内序号（周一=1）+ 7 × 相对 today 所在周的周差；w1=周一 … w8 起为下周。"""
    monday_today = today - timedelta(days=today.isoweekday() - 1)
    monday_day = day - timedelta(days=day.isoweekday() - 1)
    return day.isoweekday() + 7 * ((monday_day - monday_today).days // 7)


def monday_of(day: date) -> date:
    return day - timedelta(days=day.isoweekday() - 1)


def plan_requests(rule: dict, keys: list[str], today: date, index_request: Request | None = None) -> list[Request]:
    req = rule["requests"]
    per, url = req["per"], req["url"]
    out: list[Request] = [index_request] if index_request else []
    if per == "feed":
        out.append(Request(url, None, None, "feed", click_variant(rule, None, None, today)))
    elif per == "channel":
        out += [Request(url.replace("{key}", k), k, None, _safe_name(k), click_variant(rule, k, None, today)) for k in keys]
    elif per == "day":
        days = int(req.get("days") or _source_days(rule.get("source", rule["feed_id"])) or 1)
        fmt = req.get("date_format", "%Y%m%d")
        offset = int(req.get("start_offset", 0) or 0)      # 负数 = 从 D 之前起算（归档窗口含 D-1，当天一次运行即可覆盖）
        for i in range(days):
            d = today + timedelta(days=i + offset)
            out.append(Request(url.replace("{date}", d.strftime(fmt)), None, d, f"day-{d.isoformat()}", click_variant(rule, None, d, today)))
    else:
        days = int(req.get("days") or _source_days(rule.get("source", rule["feed_id"])) or 1)
        fmt = req.get("date_format", "%Y%m%d")
        offset = int(req.get("start_offset", 0) or 0)
        for k in keys:
            for i in range(days):
                d = today + timedelta(days=i + offset)
                u = url.replace("{key}", k).replace("{date}", d.strftime(fmt)).replace("{week}", str(week_index(d, today)))
                out.append(Request(u, k, d, f"{_safe_name(k)}-{d.isoformat()}", click_variant(rule, k, d, today)))
    return out


def _safe_name(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z._-]+", "_", s)[:80]


# ---------- 取数 ----------

@dataclass
class FetchResult:
    text: str | None
    status: str            # hit / stale / miss / error / offline / skipped-breaker / empty
    detail: str = ""


class Transport:
    """缓存 + 限流 + 重试 + 熔断。子类覆写 remote_get() 以便离线测试。"""

    def __init__(self, cache_dir: Path, runtime: dict, offline: bool = False, allow_net: bool = True,
                 sleep=time.sleep, clock=time.time):
        self.cache_dir, self.runtime, self.offline, self.allow_net = cache_dir, runtime, offline, allow_net
        self.sleep, self.clock = sleep, clock
        self.consecutive_failures = 0
        self.breaker_open = False
        self.calls = 0
        self.write_cache = True       # 对拍工具只读 adapters 的缓存目录时置 False，避免复制一份
        self.failed_urls: set[str] = set()
        self._pw = self._browser = self._context = None   # Playwright（仅 runtime.render 为 true 时启动）

    # -- 缓存 --
    @staticmethod
    def _cache_key(url: str, variant: str = "") -> str:
        """缓存键 = URL（+ 渲染点击序列：同一 URL 不同点击是不同的页面状态）。"""
        return url + ("\n#render_click=" + variant if variant else "")

    def _paths(self, url: str, variant: str = ""):
        digest = hashlib.sha1(self._cache_key(url, variant).encode("utf-8")).hexdigest()
        return self.cache_dir / f"{digest}.body", self.cache_dir / f"{digest}.json"

    def _read_cache(self, url: str, variant: str = ""):
        body, meta = self._paths(url, variant)
        if not (body.exists() and meta.exists()):
            return None
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return body.read_bytes(), info

    def _write_cache(self, url: str, data: bytes, content_type: str, variant: str = "") -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        body, meta = self._paths(url, variant)
        body.write_bytes(data)
        meta.write_text(json.dumps({"url": url, "fetchedAt": datetime.now(TZ).isoformat(timespec="seconds"),
                                    "contentType": content_type, "bytes": len(data),
                                    **({"renderClick": variant} if variant else {})}, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def decode(data: bytes, content_type: str = "") -> str:
        m = re.search(r"charset=([\w-]+)", content_type or "", re.I)
        for enc in filter(None, [m.group(1) if m else None, "utf-8", "gb18030"]):
            try:
                return data.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return data.decode("utf-8", "replace")

    # -- 网络 --
    def remote_get(self, url: str, variant: str = "") -> tuple[bytes, str]:
        if self.runtime.get("render"):
            return self.render_get(url, variant)
        headers = {"User-Agent": self.runtime["ua"], **self.runtime.get("headers", {})}
        req = urllib.request.Request(url, headers=headers)
        ctx = None
        if not self.runtime.get("tls_verify", True):
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        elif not self.runtime.get("tls_x509_strict", False):
            # Python 3.15 起默认开 VERIFY_X509_STRICT，会拒绝缺 SubjectKeyIdentifier 的证书（如 schedule.pts.org.tw）；
            # 默认回到 ≤3.14 口径：仍校验证书链与主机名，只是不按 X.509 严格模式
            ctx = ssl.create_default_context()
            ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
        with urllib.request.urlopen(req, timeout=self.runtime["timeout"], context=ctx) as resp:
            return resp.read(), resp.headers.get("Content-Type", "")

    # -- 渲染 --
    def _render_context(self):
        """按需启动 Playwright（headless chromium，UA = runtime.ua）；同一 Transport 内复用，close() 释放。"""
        if self._context is not None:
            return self._context
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except ImportError as exc:
            raise RenderError("未安装 playwright：pip install playwright==1.63.0（对应本机 chromium-1243，不下载浏览器）") from exc
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._context = self._browser.new_context(user_agent=self.runtime["ua"], viewport={"width": 1366, "height": 900},
                                                  locale="zh-CN", timezone_id="Asia/Shanghai")
        self._context.route("**/*", lambda route: route.abort() if is_media_request(route.request.resource_type, route.request.url)
                            else route.continue_())
        return self._context

    def render_get(self, url: str, variant: str = "") -> tuple[bytes, str]:
        """Playwright 取渲染后的 HTML：goto → 依次点击 variant 里的选择器（每步等 render_wait_ms）→ 可选等待 render_selector → page.content()。"""
        page = self._render_context().new_page()
        timeout = int(self.runtime.get("render_timeout_ms", 45000))
        wait = int(self.runtime.get("render_wait_ms", 1000))
        status = None
        try:
            resp = page.goto(url, wait_until=self.runtime.get("render_until") or "networkidle", timeout=timeout)
            status = resp.status if resp else None
            for sel in [s for s in variant.split("\n") if s.strip()]:
                page.click(sel, timeout=timeout)
                page.wait_for_timeout(wait)
            if self.runtime.get("render_selector"):
                page.wait_for_selector(self.runtime["render_selector"], timeout=timeout)
            page.wait_for_timeout(wait)
            text = page.content()
        except Exception as exc:                         # playwright 的 TimeoutError / Error 等，统一归为渲染失败
            raise RenderError(f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}") from exc
        finally:
            page.close()
        if status in no_data_codes(self.runtime):
            raise NoData(status)
        return text.encode("utf-8"), "text/html; charset=utf-8"

    def close(self) -> None:
        """释放 Playwright（非渲染源为空操作）。"""
        steps = (lambda: self._context.close(), lambda: self._browser.close(), lambda: self._pw.stop())
        for resource, step in zip((self._context, self._browser, self._pw), steps):
            if resource is not None:
                try:
                    step()
                except Exception:
                    pass
        self._context = self._browser = self._pw = None

    def get(self, url: str, variant: str = "") -> FetchResult:
        cached = self._read_cache(url, variant)
        ttl = int(self.runtime.get("cache_ttl", 0))
        if cached:
            data, info = cached
            age = self.clock() - datetime.fromisoformat(info["fetchedAt"]).timestamp()
            if ttl <= 0 or age <= ttl or self.offline or not self.allow_net:
                return FetchResult(self.decode(data, info.get("contentType", "")), "hit" if (ttl <= 0 or age <= ttl) else "stale")
        if self.offline:
            self.failed_urls.add(url)
            return FetchResult(None, "offline", "缓存缺失且 --offline")
        if not self.allow_net:
            self.failed_urls.add(url)
            return FetchResult(None, "offline", "缓存缺失且管线门禁未开（--force-fetch 可越过）")
        if self.breaker_open:
            self.failed_urls.add(url)
            return FetchResult(None, "skipped-breaker", f"连续 {self.consecutive_failures} 次失败，熔断打开")
        attempts = int(self.runtime.get("retries", 0)) + 1
        last = ""
        for n in range(attempts):
            try:
                self.calls += 1
                data, ctype = self.remote_get(url) if not variant else self.remote_get(url, variant)
                if data[:2] == b"\x1f\x8b":       # .gz 直链（如 all.xml.gz）：按魔数解压，Content-Type 不可靠
                    data = gzip.decompress(data)
            except NoData as exc:
                return FetchResult(None, "empty", f"{exc}（规则声明为无数据状态）")
            except urllib.error.HTTPError as exc:          # 规则声明的「无数据」状态（如 gdtv 超出可得日期的 502）：不重试、不计熔断
                if exc.code in no_data_codes(self.runtime):
                    return FetchResult(None, "empty", f"HTTP {exc.code}（规则声明为无数据状态）")
                last = f"{type(exc).__name__}: {exc}"
                self.sleep(float(self.runtime.get("throttleMs", 0)) / 1000)
                if n < attempts - 1:
                    self.sleep(float(self.runtime.get("retry_backoff", 1.0)) * (2 ** n))
                continue
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, RenderError) as exc:
                last = f"{type(exc).__name__}: {exc}"
                self.sleep(float(self.runtime.get("throttleMs", 0)) / 1000)
                if n < attempts - 1:
                    self.sleep(float(self.runtime.get("retry_backoff", 1.0)) * (2 ** n))
                continue
            self.sleep(float(self.runtime.get("throttleMs", 0)) / 1000)
            self.consecutive_failures = 0
            self.failed_urls.discard(url)
            if self.write_cache:
                self._write_cache(url, data, ctype, variant)
            return FetchResult(self.decode(data, ctype), "miss")
        self.consecutive_failures += 1
        if self.consecutive_failures >= int(self.runtime.get("breaker", 5)):
            self.breaker_open = True
        self.failed_urls.add(url)
        return FetchResult(None, "error", last)


def pipeline_gate() -> tuple[bool, str]:
    """后台采集管线（tmp/pipeline-state.json）未报 ok 之前不联网。"""
    if not PIPELINE_STATE.exists():
        return False, "tmp/pipeline-state.json 不存在（后台采集管线尚未结束）"
    try:
        state = json.loads(PIPELINE_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, "tmp/pipeline-state.json 无法解析"
    if state.get("ok") is True:
        return True, "后台采集管线已 ok"
    return False, f"tmp/pipeline-state.json ok={state.get('ok')!r}"


def load_breaker() -> dict:
    if BREAKER_STATE.exists():
        try:
            return json.loads(BREAKER_STATE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
    return {}


def save_breaker(state: dict) -> None:
    BREAKER_STATE.parent.mkdir(parents=True, exist_ok=True)
    BREAKER_STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------- 解析 ----------

def json_path_items(doc, path: str, key: str | None) -> list:
    """json-path 子集：点分路径，{key} 替换为上游键，段名带 [] 表示取列表并展开其元素（可连续，如 data.list[].schedules[]）。"""
    nodes = doc if isinstance(doc, list) else [doc]      # 根为数组时，路径可写成 [].a[].b[] 或 a[].b[]
    for seg in path.removeprefix("$.").split("."):
        seg = seg.replace("{key}", key or "")
        take_list = seg.endswith("[]")
        seg = seg.removesuffix("[]")
        if not seg:
            continue
        found = []
        for node in nodes:
            if isinstance(node, dict) and seg in node:
                found.append(node[seg])
            elif isinstance(node, list) and take_list:
                found.extend(item.get(seg) for item in node if isinstance(item, dict))
        nodes = []
        if take_list:
            for node in found:
                nodes.extend(node if isinstance(node, list) else [])
        else:
            nodes = found
    return [node for node in nodes if isinstance(node, dict)]


def json_path_value(item, path) -> object:
    if isinstance(path, int):
        return None
    node = item
    for seg in str(path).removeprefix("$.").split("."):
        if isinstance(node, dict) and seg in node:
            node = node[seg]
        else:
            return None
    return node


def _flags(spec: str | None) -> int:
    flags = 0
    for ch in spec or "":
        flags |= {"S": re.S, "M": re.M, "I": re.I}[ch]
    return flags


def clean_text(text: str, steps: str | None) -> str:
    for step in (steps or "").split():
        if step == "strip-tags":
            text = re.sub(r"<[^>]+>", "", text)
        elif step == "strip-ws":
            text = text.strip()
        elif step == "collapse-ws":
            text = re.sub(r"\s+", " ", text)
        elif step == "remove-ws":
            text = re.sub(r"\s+", "", text)
        elif step == "remove-nbsp":
            text = text.replace("&nbsp;", "")
        elif step == "html-unescape":
            text = html.unescape(text)
        else:
            raise RuleError(f"未知的清洗步骤 {step!r}")
    return text


@dataclass
class RawItem:
    key: str
    anchor: date | None
    start: object
    end: object
    title: object
    desc: object = None
    category: object = None


def _field(spec, row_text: str, row_match, row_flags: int, *, multi=False):
    """按取值写法取字段：int=行正则捕获组；{regex, group}=行内子正则；str=json-path（不在此处）。"""
    if spec is None:
        return [] if multi else None
    if isinstance(spec, int):
        if not row_match or spec > row_match.re.groups:
            return [] if multi else None
        return [row_match.group(spec)] if multi else row_match.group(spec)
    regex, group = spec.get("regex"), int(spec.get("group", 1))
    if not regex:
        if "group" in spec and row_match and group <= row_match.re.groups:
            value = row_match.group(group)
            return [value] if multi else value
        return [] if multi else None
    flags = _flags(spec.get("flags")) | row_flags
    if multi:
        return [m.group(group) if row_match is None else m.group(group) for m in re.finditer(regex, row_text, flags)]
    m = re.search(regex, row_text, flags)
    return m.group(group) if m else None


def _html_rows(block: str, parse: dict):
    row_cfg = parse["row"]
    flags = _flags(row_cfg.get("flags"))
    return [(m.group(0), m) for m in re.finditer(row_cfg["regex"], block, flags)]


def text_timetable_rows(html_text: str) -> list[dict]:
    """cnr 纯文本时间表回退（与 scripts/adapters/cnr.py parse_text 同款）。"""
    body = html_text[html_text.find("<body"):] if "<body" in html_text else html_text
    text = re.sub(r"<[^>]+>", " ", body)
    text = text.replace("：", ":").replace("－", "-").replace("—", "-").replace("～", "~")
    text = re.sub(r"\s+", " ", text)
    tokens = list(re.finditer(r"(\d{1,2}:\d{2})(?:\s*[-~至]\s*(\d{1,2}:\d{2}))?", text))
    items = []
    for i, m in enumerate(tokens):
        start, end = m.group(1), m.group(2)
        tail_start = m.end()
        tail_end = tokens[i + 1].start() if i + 1 < len(tokens) else min(len(text), tail_start + 40)
        title = re.sub(r"[|｜]", " ", text[tail_start:tail_end]).strip(" -~")
        title = re.sub(r"\s+", " ", title)[:40].strip()
        if not title or len(title) < 2:
            continue
        if not end:
            end = (tokens[i + 1].group(1) if i + 1 < len(tokens) else None) or start
        items.append({"start": start, "end": end, "titles": [title]})

    def mins(t):
        h, m_ = t.split(":")
        return int(h) * 60 + int(m_)

    for i, it in enumerate(items):
        if mins(it["end"]) <= mins(it["start"]):
            nxt = next((x["start"] for x in items[i + 1:] if mins(x["start"]) > mins(it["start"])), None)
            it["end"] = nxt or it["start"]
    merged = []
    for it in items:
        if merged and merged[-1]["titles"][0].endswith("（"):
            merged[-1]["titles"][0] += it["titles"][0].replace("）", "")
            merged[-1]["end"] = it["end"]
        elif mins(it["end"]) > mins(it["start"]):
            merged.append(it)
    return merged


def parse_html(rule: dict, text: str, key: str | None, req_date: date | None, today: date) -> list[RawItem]:
    """html-regex：文档 → 频道块（group）→ 天块（day）→ 行（row）→ 字段 → 展开（expand）。"""
    parse, time_cfg, fields = rule["parse"], rule["time"], rule["fields"]
    monday = monday_of(today)
    # 1) 频道块
    group_cfg = parse.get("group")
    if group_cfg and group_cfg.get("json"):
        # 「JSON 包 HTML」：文档是 JSON，parse.group.json 指向对象数组，每个对象一个频道块（key 字段 = 上游键，html 字段 = 块内容）
        try:
            doc = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuleError(f"JSON 解析失败（parse.group.json）：{exc}") from exc
        blocks = []
        for item in json_path_items(doc, group_cfg["json"], key):
            block_key = str(item.get(group_cfg.get("key", "name"), "") or "").strip()
            block_html = item.get(group_cfg.get("html", "data")) or ""
            if block_key and block_html:
                blocks.append((block_key, block_html))
    elif group_cfg:
        parts = re.split(group_cfg["split"], text)[1:]
        if group_cfg.get("key") == "index":
            blocks = [(str(i), p) for i, p in enumerate(parts)]
        else:
            flags = _flags(group_cfg.get("flags"))
            blocks = []
            for p in parts:
                m = re.search(group_cfg["regex"], p, flags)
                if m:
                    blocks.append((m.group(int(group_cfg.get("group", 1))), p))
    else:
        blocks = [(key or "", text)]
    items: list[RawItem] = []
    expand = parse.get("expand")
    for block_key, block in blocks:
        # 2) 天块
        day_cfg = parse.get("day")
        if day_cfg:
            body = block
            if day_cfg.get("after"):
                body = block.split(day_cfg["after"], 1)[1] if day_cfg["after"] in block else ""
            parts = []
            if day_cfg.get("split"):
                flags = _flags(day_cfg.get("flags"))
                parts = [(m.group(1) if m.groups() else m.group(0)) for m in re.finditer(day_cfg["split"], body, flags)]
                if not parts and day_cfg.get("fallback", "whole") == "whole":
                    parts = [body]
            day_blocks = []
            for i, part in enumerate(parts):
                anchor = None
                if day_cfg.get("anchor") == "index":
                    anchor = monday + timedelta(days=i)
                elif day_cfg.get("anchor") == "weekday-name":
                    m = re.search(day_cfg["regex"], part)
                    if m and m.group(1)[-1] in WEEKDAY_CHARS:
                        anchor = monday + timedelta(days=WEEKDAY_CHARS[m.group(1)[-1]])
                    elif not day_cfg.get("skip_unanchored"):
                        anchor = monday + timedelta(days=i)
                if anchor is not None:
                    day_blocks.append((anchor, part))
        else:
            day_blocks = [(req_date if time_cfg.get("anchor", "request") == "request" else monday, block)]
        # 3) 行（先按 row 正则；整块一条都解不出且声明了 fallback 时，走纯文本时间表回退）
        rows_per_day = []
        for anchor, part in day_blocks:
            rows_per_day.append((anchor, _html_rows(part, parse)))
        block_items = _rows_to_items(rule, rows_per_day, block_key, monday)
        if not block_items and parse.get("fallback") == "text-timetable":
            text_rows = [(anchor, [(r["start"], None, r) for r in text_timetable_rows(part)]) for anchor, part in day_blocks]
            block_items = _rows_to_items(rule, text_rows, block_key, monday)
        items += block_items
    return items


def _rows_to_items(rule: dict, rows_per_day, block_key: str, monday: date) -> list[RawItem]:
    """把 (锚点日期, 行块列表) 转成 RawItem：取字段 → 清洗 → 展开为多天（expand）。"""
    parse, time_cfg, fields = rule["parse"], rule["time"], rule["fields"]
    expand = parse.get("expand")
    row_flags = _flags(parse["row"].get("flags"))
    items: list[RawItem] = []
    for anchor, rows in rows_per_day:
        for row in rows:
            text_row, row_match, raw_row = (row[0], None, row[2]) if len(row) == 3 else (row[0], row[1], None)
            if raw_row is not None:                       # 纯文本时间表回退的行
                start_v, end_v, titles = raw_row["start"], raw_row["end"], list(raw_row["titles"])
            else:
                start_v = _field(time_cfg.get("start"), text_row, row_match, row_flags)
                end_v = _field(time_cfg.get("end"), text_row, row_match, row_flags)
                if start_v is None:
                    continue
                title_spec = fields["title"]
                want_multi = bool(expand) or bool(isinstance(title_spec, dict) and title_spec.get("multi"))
                titles = _field(title_spec, text_row, row_match, row_flags, multi=want_multi)
                if not titles and isinstance(title_spec, dict) and title_spec.get("fallback") == "text-tail" \
                        and isinstance(time_cfg.get("start"), dict):
                    m = re.search(time_cfg["start"]["regex"], text_row, row_flags | _flags(time_cfg["start"].get("flags")))
                    if m:
                        tail = re.sub(r"<[^>]+>", " ", text_row[m.end():])
                        tail = re.sub(r"\s+", " ", tail).strip(" |")
                        if tail:
                            titles = [tail[:int(title_spec.get("max", 40))]]
                if not titles:
                    continue
                if isinstance(titles, str):
                    titles = [titles]
                clean = title_spec.get("clean") if isinstance(title_spec, dict) else None
                titles = [t for t in (clean_text(t, clean) for t in titles) if t]
            if not titles:
                continue
            if expand:                                    # 一行展开为多天：≥columns 个标题逐日取，否则首个铺满
                cols = int(expand["columns"])
                if len(titles) >= cols:
                    day_titles = [(monday + timedelta(days=i), titles[i]) for i in range(cols)]
                elif expand.get("fallback", "first") == "first":
                    day_titles = [(monday + timedelta(days=i), titles[0]) for i in range(cols)]
                else:
                    continue
            else:
                day_titles = [(anchor, titles[0])]
            desc_v = _field(fields.get("desc"), text_row, row_match, row_flags) if fields.get("desc") and raw_row is None else None
            cat_v = _field(fields.get("category"), text_row, row_match, row_flags) if fields.get("category") and raw_row is None else None
            for anchor_day, title in day_titles:
                items.append(RawItem(block_key, anchor_day, start_v, end_v, title, desc_v, cat_v))
    return items


def parse_json(rule: dict, text: str, key: str | None, today: date | None = None) -> list[RawItem]:
    """json-path：文档 → items[] 条目 → 字段。parse.days 存在时按「多日桶」取：items 路径里的 {day} 依次替换为桶名
    （如喜马拉雅 getProgramSchedules 的 yesterdaySchedules / todaySchedules / tomorrowSchedules），该桶条目的日期锚点 = D + 偏移天数；
    否则锚点为空（时间须为 absolute）。"""
    parse, time_cfg, fields = rule["parse"], rule["time"], rule["fields"]
    if parse.get("jsonp"):                               # JSONP 外壳：cb([...]) → [...]
        text = re.sub(r"^\s*[\w$.]+\s*\(", "", text, count=1)
        text = re.sub(r"\)\s*;?\s*$", "", text, count=1)
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuleError(f"JSON 解析失败：{exc}") from exc
    buckets: list[tuple[str, date | None]] = [(parse["items"], None)]
    if parse.get("days"):
        if today is None:
            raise RuleError("parse.days 需要 D 作为日期锚点")
        buckets = [(parse["items"].replace("{day}", bucket), today + timedelta(days=int(offset))) for bucket, offset in parse["days"].items()]
    out = []
    for path, anchor in buckets:
        for item in json_path_items(doc, path, key):
            if not isinstance(item, dict):
                continue
            start_v = json_path_value(item, time_cfg["start"])
            if start_v is None:
                continue
            title = json_path_value(item, fields["title"])
            out.append(RawItem(key or "", anchor, start_v, json_path_value(item, time_cfg.get("end")), title,
                               json_path_value(item, fields.get("desc")) if fields.get("desc") else None,
                               json_path_value(item, fields.get("category")) if fields.get("category") else None))
    return out


def parse_xmltv(rule: dict, text: str) -> list[RawItem]:
    """xmltv：<programme start stop channel> + <title>/<desc>/<category>；channel id 即上游键（mapping 决定 channel_id）。"""
    fields = rule["fields"]
    out = []
    for m in re.finditer(r"<programme\b([^>]*)>(.*?)</programme>", text, re.S):
        attrs = dict(re.findall(r'([\w:-]+)="([^"]*)"', m.group(1)))
        body = m.group(2)

        def child(path):
            node = body
            for seg in str(path).removeprefix("$.").split("."):
                m2 = re.search(rf"<{re.escape(seg)}(?:\s[^>]*)?>(.*?)</{re.escape(seg)}>", node, re.S)
                if not m2:
                    return None
                node = m2.group(1)
            return re.sub(r"<[^>]+>", "", str(node)).strip()

        title = child(fields["title"]) if isinstance(fields["title"], str) else None
        if not attrs.get("start"):
            continue
        out.append(RawItem(attrs.get("channel", ""), None, attrs["start"], attrs.get("stop"), title,
                           child(fields["desc"]) if fields.get("desc") else None,
                           child(fields["category"]) if fields.get("category") else None))
    return out


def parse_document(rule: dict, text: str, key: str | None, req_date: date | None, today: date) -> list[RawItem]:
    kind = rule["parse"]["type"]
    if kind == "json-path":
        return parse_json(rule, text, key, today)
    if kind == "xmltv":
        return parse_xmltv(rule, text)
    return parse_html(rule, text, key, req_date, today)


# ---------- 归一 ----------

def _zone(zone: str):
    sign = -1 if zone.startswith("-") else 1
    h, m = zone[1:].split(":")
    return timezone(sign * timedelta(hours=int(h), minutes=int(m)))


def parse_clock(value) -> tuple[int, int] | None:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::\d{2})?\s*", str(value))
    return (int(m.group(1)), int(m.group(2))) if m else None


def normalize(items: list[RawItem], time_cfg: dict) -> list[dict]:
    """按 (key, 锚点日期) 分组归一：absolute 解析时间戳/ISO；其余按钟点 + 锚点日期，
    结束 <= 开始 → 结束 +1 天；只有开始时间（或 end 取不到）→ 下一档开始，最后一档 +last_minutes；
    开始小时 >23 或结束小时 >24 的行丢弃（cnr 口径）；标题为空或归一后 e<=s 的条目丢弃。"""
    tz = _zone(time_cfg.get("zone", "+08:00"))
    unit = time_cfg.get("unit", "s")
    groups: dict[tuple, list[RawItem]] = {}
    for it in items:
        groups.setdefault((it.key, it.anchor), []).append(it)
    out = []
    for (_, _), group in groups.items():
        progs = []
        for it in group:
            if time_cfg["mode"] == "absolute":
                try:
                    if unit == "xmltv":
                        raw = str(it.start).strip()
                        s = datetime.strptime(raw, "%Y%m%d%H%M%S %z") if " " in raw else datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=tz)
                        e = None
                        if it.end not in (None, ""):
                            raw_e = str(it.end).strip()
                            e = datetime.strptime(raw_e, "%Y%m%d%H%M%S %z") if " " in raw_e else datetime.strptime(raw_e, "%Y%m%d%H%M%S").replace(tzinfo=tz)
                    elif unit == "iso":
                        s = datetime.fromisoformat(str(it.start).replace("Z", "+00:00"))
                        if s.tzinfo is None:
                            s = s.replace(tzinfo=tz)
                        e = datetime.fromisoformat(str(it.end).replace("Z", "+00:00")) if it.end not in (None, "") else None
                        if e is not None and e.tzinfo is None:
                            e = e.replace(tzinfo=tz)
                    else:
                        s = datetime.fromtimestamp(int(it.start), tz)
                        e = datetime.fromtimestamp(int(it.end), tz) if it.end not in (None, "") else None
                except (ValueError, TypeError, OverflowError, OSError):
                    continue
            else:
                sc = parse_clock(it.start)
                ec = parse_clock(it.end) if it.end not in (None, "") else None
                wrap = bool(time_cfg.get("wrap_hours"))      # csztv 口径：25:55 这类写法按 01:55 归锚点日（adapter 的 hh % 24）
                if sc and wrap and sc[0] >= 24:
                    sc = (sc[0] % 24, sc[1])
                if not sc or sc[0] > 23:
                    continue
                if time_cfg.get("drop_zero_length") and ec == sc:
                    continue                      # 零时长档（如 07:01 ~ 07:01 的「播放国歌」提示）不当作跨零点的长档
                day = it.anchor
                s = datetime(day.year, day.month, day.day, sc[0], sc[1], tzinfo=tz)
                if ec and ec[0] <= 24:
                    e = datetime(day.year, day.month, day.day, 0, ec[1], tzinfo=tz) + timedelta(hours=ec[0] % 24)
                else:
                    e = None
                if it.end not in (None, "") and ec and ec[0] > 24:
                    continue
            title = str(it.title).strip() if it.title is not None else ""
            if not title:
                continue
            prog = {"s": s, "e": e, "title": title}
            if it.desc:
                prog["desc"] = str(it.desc).strip()
            if it.category:
                prog["cat"] = str(it.category).strip()
            progs.append(prog)
        # 补结束：missing_end=+30m → 开始 +30 分钟；next（默认）→ 下一档开始，最后一档 +last_minutes
        # absolute 缺结束时间（tvb / mytvsuper 只有开始时间）同样按此补，不再整档丢弃
        last_minutes = int(time_cfg.get("last_minutes", 30))
        for i, p in enumerate(progs):
            if p["e"] is None:
                if time_cfg.get("missing_end", "next") == "+30m":
                    p["e"] = p["s"] + timedelta(minutes=30)
                elif i + 1 < len(progs):
                    p["e"] = progs[i + 1]["s"]
                else:
                    p["e"] = p["s"] + timedelta(minutes=last_minutes)
            if p["e"] <= p["s"] and time_cfg["mode"] != "absolute":
                # 跨零点归起始日：结束 <= 开始 → 结束 +1 天；start-only 下下一档更早或同刻则按最后一档口径 +last_minutes
                p["e"] = p["e"] + timedelta(days=1) if time_cfg["mode"] != "start-only" else p["s"] + timedelta(minutes=last_minutes)
        for p in progs:
            if p["e"] is not None and p["e"] > p["s"]:
                out.append({"s": p["s"].astimezone(tz).isoformat(), "e": p["e"].astimezone(tz).isoformat(), "title": p["title"],
                            **({"desc": p["desc"]} if "desc" in p else {}), **({"category": p["cat"]} if "cat" in p else {})})
    return out


# ---------- 运行 ----------

def runtime_of(rule: dict) -> dict:
    src = _source_runtime(rule.get("source", rule["feed_id"]))
    cfg = {**RUNTIME_DEFAULTS, **src, **(rule.get("runtime") or {})}
    return cfg


def _source_runtime(feed_id: str) -> dict:
    path = SOURCES_DIR / f"{feed_id}.yaml"
    if not path.exists():
        return {}
    try:
        rt = load_yaml(path).get("runtime") or {}
    except RuleError:
        return {}
    return {k: rt[k] for k in ("throttleMs", "render") if rt.get(k) is not None}   # 源登记的 render 同样生效


@dataclass
class AdapterContext:
    """adapter handler 的入参：规则、D、上游键 → channel_id 映射、经执行器 Transport 的 get(url)（缓存 / 限流 / 重试 / 熔断 / UA）。"""

    rule: dict
    today: date
    keys: dict                      # 上游键 → channel_id（规则 mapping 的解析结果；无映射文件时为空）
    get: object                     # get(url) -> str | None；失败返回 None 并计入 stats
    stats: dict
    unmapped: list = field(default_factory=list)

    def channel_id(self, key: str) -> str | None:
        cid = self.keys.get(key)
        if not cid:
            self.unmapped.append(key)
        return cid


def run_adapter(rule: dict, today: date, transport: Transport, limit: int | None = None) -> dict:
    """adapter 源：规则只登记映射 / 优先级，取数与解析交给 scripts/adapters/<adapter>.py 的 run(ctx)。
    handler 契约：run(ctx: AdapterContext) -> {channel_id: [{s, e, title, ...}]}，时间用 exec_rules.normalize 归一。"""
    name = rule["adapter"]
    path = ROOT / "scripts" / "adapters" / f"{name}.py"
    if not path.exists():
        raise RuleError(f"adapter 模块不存在 scripts/adapters/{name}.py")
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"cnepg_adapter_{name.replace('-', '_')}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    stats = {"feed_id": rule["feed_id"], "adapter": name, "requests": 0, "hit": 0, "stale": 0, "miss": 0, "error": 0,
             "offline": 0, "skipped-breaker": 0, "limited": 0, "errors": []}
    issued = 0

    def get(url: str):
        nonlocal issued
        if limit is not None and issued >= limit:
            stats["limited"] += 1
            return None
        issued += 1
        res = transport.get(url)
        stats[res.status] = stats.get(res.status, 0) + 1
        if res.status == "error":
            stats["errors"].append(f"{url[:80]}: {res.detail}")
        return res.text

    ctx = AdapterContext(rule, today, build_mapping(rule)[0], get, stats)
    data = module.run(ctx) or {}
    stats["requests"] = issued
    for cid in data:
        data[cid].sort(key=lambda x: x["s"])
    stats.update({"channels": len(data), "programmes": sum(len(v) for v in data.values()), "unmapped_keys": ctx.unmapped})
    return {"plan": [], "stats": stats, "data": data, "by_key": {}}


def run_feed(rule: dict, today: date, transport: Transport, dry_run: bool = False, limit: int | None = None) -> dict:
    """跑一个源：计划 → 取数（缓存优先）→ 解析 → 归一 → 映射。返回 {plan, stats, data(按 channel_id), by_key(按上游键)}。"""
    feed_id, method = rule["feed_id"], rule["mapping"]["method"]
    keys_map, _ = build_mapping(rule)
    names: dict[str, str] = {}
    index_cfg = rule["requests"].get("index")
    index_req = Request(index_cfg["url"], None, None, "index") if index_cfg else None
    plan = plan_requests(rule, list(keys_map), today, index_req)
    stats = {"feed_id": feed_id, "adapter": rule.get("adapter"), "requests": len(plan), "hit": 0, "stale": 0, "miss": 0,
             "error": 0, "offline": 0, "skipped-breaker": 0, "limited": 0, "errors": []}
    if dry_run:
        for req in plan:
            cached = transport._read_cache(req.url)
            if not cached:
                stats["offline"] += 1
                continue
            age = transport.clock() - datetime.fromisoformat(cached[1]["fetchedAt"]).timestamp()
            stats["hit" if age <= int(transport.runtime.get("cache_ttl", 0)) else "stale"] += 1
        if index_req:
            stats["note"] = "两段式取数：频道键来自索引页，索引页未缓存时无法预估请求数"
        return {"plan": plan, "stats": stats, "data": {}, "by_key": {}}
    texts: dict[str, str] = {}
    issued = 0

    def fetch(req: Request) -> str | None:
        nonlocal issued
        if limit is not None and issued >= limit:
            stats["limited"] += 1
            return None
        issued += 1
        res = transport.get(req.url, req.variant)
        stats[res.status] = stats.get(res.status, 0) + 1
        if res.status == "error":
            stats["errors"].append(f"{req.label}: {res.detail}")
        return res.text

    for req in plan:
        text = fetch(req)
        if text is not None:
            texts[Transport._cache_key(req.url, req.variant)] = text      # 渲染点击序列不同 = 不同页面状态
    if index_req:
        index_text = texts.pop(Transport._cache_key(index_req.url, index_req.variant), None)
        plan = []
        if index_text is not None:
            for m in re.finditer(index_cfg["regex"], index_text):
                k = m.group(int(index_cfg.get("key_group", 1))).strip()
                if k and k not in names:
                    names[k] = m.group(int(index_cfg["name_group"])) if index_cfg.get("name_group") else ""
            plan = plan_requests(rule, list(names), today)
            for req in plan:
                text = fetch(req)
                if text is not None:
                    texts[Transport._cache_key(req.url, req.variant)] = text
    stats["requests"] = len(plan) + (1 if index_req else 0)
    items: list[RawItem] = []
    for req in plan:
        text = texts.get(Transport._cache_key(req.url, req.variant))
        if text is None:
            continue
        try:
            items += parse_document(rule, text, req.key, req.date, today)
        except RuleError as exc:
            stats["errors"].append(f"{req.label}: {exc}")
    grouped: dict[tuple, list[RawItem]] = {}
    for it in items:
        grouped.setdefault((it.key, it.anchor), []).append(it)
    by_key: dict[str, list[dict]] = {}
    for (key, _anchor), group in grouped.items():
        by_key.setdefault(key, []).extend(normalize(group, rule["time"]))
    if method in ("name", "name-norm", "contain"):
        keys_map, _used = map_by_name(rule, names)
    elif method == "id-equal":
        keys_map = {k: k for k in by_key}
    data, unmapped = {}, []
    for key, plist in by_key.items():
        cid = keys_map.get(key)
        if not cid:
            unmapped.append(key)
            continue
        data.setdefault(cid, []).extend(plist)
    for cid in data:
        data[cid].sort(key=lambda x: x["s"])
    stats.update({"channels": len(data), "programmes": sum(len(v) for v in data.values()), "unmapped_keys": unmapped})
    return {"plan": plan, "stats": stats, "data": data, "by_key": by_key}


def write_output(feed_id: str, data: dict, stats: dict, today: date, out_root: Path = OUT_ROOT) -> Path:
    out_dir = out_root / feed_id
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{today.isoformat()}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    meta = {k: v for k, v in stats.items() if k != "errors"}
    meta["errors"] = stats.get("errors", [])[:50]
    meta["generatedAt"] = datetime.now(TZ).isoformat(timespec="seconds")
    (out_dir / f"{today.isoformat()}.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def _today(arg: str | None) -> date:
    if arg:
        return date.fromisoformat(arg)
    return datetime.now(TZ).date()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="通用执行器：规则层 → data/raw/<feed>/<D>.json")
    ap.add_argument("--feed", action="append", help="只跑指定 feed_id（可重复）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不联网、不落盘")
    ap.add_argument("--check", action="store_true", help="只校验规则（schema + 语义）")
    ap.add_argument("--offline", action="store_true", help="只用缓存，不联网")
    ap.add_argument("--force-fetch", action="store_true", help="越过管线门禁强制联网")
    ap.add_argument("--today", help="指定 D（YYYY-MM-DD），默认 +08:00 当前日期")
    ap.add_argument("--limit", type=int, help="每个源最多发起多少个请求（调试用）")
    ap.add_argument("--cache-dir", default=str(CACHE_ROOT))
    ap.add_argument("--out", default=str(OUT_ROOT))
    args = ap.parse_args(argv)
    try:
        rules, errors, validator = load_rules(args.feed)
        if args.check:
            print(f"schema: {SCHEMA_PATH.relative_to(ROOT).as_posix()} · validator: {validator}")
            if errors:
                print(f"validation failed: {len(errors)} error(s)", file=sys.stderr)
                for e in errors:
                    print(f"  - {e}", file=sys.stderr)
                return EXIT_FAIL
            print(f"{len(rules)} validated: {' '.join(sorted(rules))}")
            return 0
        if errors:
            for e in errors:
                print(f"  - {e}", file=sys.stderr)
            return EXIT_FAIL
        today = _today(args.today)
        allow_net, gate = (False, "--offline") if args.offline else pipeline_gate()
        if args.force_fetch and not args.offline:
            allow_net, gate = True, "--force-fetch（已越过门禁）"
        breaker = load_breaker()
        print(f"D={today.isoformat()} · 联网：{'允许' if allow_net else '禁止'}（{gate}）")
        rc = 0
        for feed_id in sorted(rules):
            rule = rules[feed_id]
            runtime = runtime_of(rule)
            transport = Transport(Path(args.cache_dir) / feed_id, runtime, offline=args.offline, allow_net=allow_net)
            state = breaker.get(feed_id) or {}
            cooldown = int(runtime.get("breaker_cooldown", 0))
            if state.get("openAt") and transport.clock() - state["openAt"] < cooldown:
                print(f"[{feed_id}] 熔断中（{datetime.fromtimestamp(state['openAt'], TZ).isoformat(timespec='seconds')} 打开，"
                      f"{cooldown}s 内跳过；--force-fetch 不清除，需等冷却或删除 {BREAKER_STATE.relative_to(ROOT).as_posix()}）")
                continue
            if state.get("openAt"):
                breaker.pop(feed_id, None)
            if args.dry_run:
                result = run_feed(rule, today, transport, dry_run=True)
                s = result["stats"]
                print(f"[{feed_id}] 计划 {s['requests']} 个请求 · 缓存命中 {s['hit']} / 过期 {s['stale']} / 缺失 {s['offline']}"
                      f" · 映射 {len(build_mapping(rule)[0])} 键 · 输出 {Path(args.out) / feed_id / (today.isoformat() + '.json')}")
                continue
            try:
                if rule.get("adapter"):
                    result = run_adapter(rule, today, transport, limit=args.limit)
                else:
                    result = run_feed(rule, today, transport, limit=args.limit)
            finally:
                transport.close()                           # 释放 Playwright（非渲染源为空操作）
            s = result["stats"]
            if transport.breaker_open:
                breaker[feed_id] = {"openAt": transport.clock(), "consecutiveFailures": transport.consecutive_failures}
                save_breaker(breaker)
            elif s["miss"]:
                breaker.pop(feed_id, None)
                save_breaker(breaker)
            if not s["hit"] and not s["miss"] and (s["offline"] or s["error"] or s.get("empty")):
                print(f"[{feed_id}] 无原始输入（offline {s['offline']} / error {s['error']} / empty {s.get('empty', 0)}），"
                      f"不写 {feed_id}/{today.isoformat()}.json，保留旧产物")
                rc = EXIT_FAIL if (s["offline"] or s["error"]) else rc     # 全部为「无数据」不算失败
                continue
            path = write_output(feed_id, result["data"], s, today, Path(args.out))
            print(f"[{feed_id}] 请求 {s['requests']} · hit {s['hit']} stale {s['stale']} miss {s['miss']} error {s['error']}"
                  f" offline {s['offline']} empty {s.get('empty', 0)} breaker-skip {s['skipped-breaker']} · 频道 {s['channels']} 档 {s['programmes']}"
                  f"{' · 熔断打开' if transport.breaker_open else ''} · 未映射键 {len(s['unmapped_keys'])} -> {path.relative_to(ROOT).as_posix()}")
            for e in s["errors"][:5]:
                print(f"    ! {e}")
            if s["error"] or s["offline"]:
                rc = EXIT_FAIL
        return rc
    except RuleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAIL


if __name__ == "__main__":
    raise SystemExit(main())
