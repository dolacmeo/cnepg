#!/usr/bin/env python3
"""G2-03 源登记 v2：校验 rules/sources/<feed_id>.yaml 并反向生成 rules/sources.tsv。

  rules/sources/*.yaml                 源的唯一事实来源（一源一文件，契约见 rules/schema/source.schema.json）
  rules/sources.tsv                    由全部 YAML 生成：沿用旧表 13 列与表头，null 写作「-」，
                                     LF 行尾、UTF-8 无 BOM、末尾带换行（与仓库内其他文本文件及 git 历史一致；
                                     旧工作区副本曾是 CRLF，属历史遗留，比对同步时按行忽略 CR）

用法：
  python scripts/gen_sources_tsv.py                  # 校验 + 生成；任一 YAML 不过 schema 即非零退出且不写文件
  python scripts/gen_sources_tsv.py --check          # 只校验，并断言 sources.tsv 与 YAML 同步（不同步也非零退出）
  python scripts/gen_sources_tsv.py --sort           # 行按 feed_id 排序；默认保持旧表登记顺序
                                                      # （已在旧表的 feed_id 原位不动，新 feed_id 追加并按 feed_id 排序）
  python scripts/gen_sources_tsv.py --force-stdlib   # 强制走标准库回退路径（见下）

依赖：pyyaml + jsonschema（pip install pyyaml jsonschema）。任一缺失时自动回退到标准库实现并在输出标明。
回退解析器只认本目录 YAML 用到的子集（整行注释、块映射、平文/单引号/双引号标量），回退校验器只认
type / enum / required / properties / additionalProperties / minimum / minLength / pattern；遇到子集以外的
写法直接报错而不是放过。

另有两道 TSV 专属检查不在 schema 里：feed_id 必须与文件名一致；13 列文本不得含制表符或换行。
upstream-feeds.tsv 与 YAML 的 adapter / url / days / priority / status 差异只提示（warn），不改任何文件。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from importlib.metadata import version as pkg_version
from itertools import zip_longest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from collector.paths import resolve_rules_root  # noqa: E402  规则根目录（CNEPG_RULES_DIR，默认 <仓库根>/rules/）
RULES_ROOT = resolve_rules_root(ROOT)
SOURCES_DIR = RULES_ROOT / "sources"
SCHEMA_PATH = RULES_ROOT / "schema" / "source.schema.json"
TSV_PATH = RULES_ROOT / "sources.tsv"
UPSTREAM_PATH = RULES_ROOT / "upstream-feeds.tsv"
COLUMNS = ("feed_id", "name", "channel_tier", "origin", "adapter", "url", "days", "coverage",
           "priority", "status", "license", "probe", "note")
UPSTREAM_COLS = (("adapter", 2), ("url", 3), ("days", 4), ("priority", 5), ("status", 6))
NULL = "-"
EXIT_FAIL = 1


class SourceError(Exception):
    pass


# ---------- 路径 A：pyyaml + jsonschema ----------

def load_full_stack():
    import jsonschema
    import yaml

    schema = load_schema()
    validator_cls = jsonschema.validators.validator_for(schema)
    validator_cls.check_schema(schema)
    validator = validator_cls(schema)

    def load(text: str, where: str) -> dict:
        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise SourceError(f"{where}: YAML 解析失败：{exc}") from exc
        if not isinstance(doc, dict):
            raise SourceError(f"{where}: 顶层必须是映射（key: value）")
        return doc

    def validate(doc: dict, _schema: dict, where: str) -> list[str]:
        errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
        return [f"{where}: {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in errors]

    return f"jsonschema {pkg_version('jsonschema')} + pyyaml {pkg_version('pyyaml')}", load, validate


# ---------- 路径 B：标准库回退（pyyaml / jsonschema 任一缺失，或 --force-stdlib） ----------

_INT = re.compile(r"^-?(?:0|[1-9][0-9]*)$")
_AMBIGUOUS = re.compile(r"^(?:[-+]?[0-9][0-9_]*(?:\.[0-9]*)?(?:[eE][-+]?[0-9]+)?|[-+]?\.[0-9]+"
                        r"|0[xXoObB][0-9a-fA-F_]+|[-+]?\.(?:inf|nan))$")
_RESERVED = {"y", "n", "yes", "no", "on", "off", "true", "false", "null", "~"}
_INDICATORS = "{[&*!|>%@" + chr(96)
_ANNOTATIONS = {"$schema", "$id", "$comment", "title", "description", "default", "examples",
                "deprecated", "readOnly", "writeOnly"}
_KEYWORDS = {"type", "enum", "required", "properties", "additionalProperties", "minimum", "minLength", "pattern"}


def _stdlib_scalar(token: str, at: str):
    if token in ("null", "~"):
        return None
    if token in ("true", "false"):
        return token == "true"
    if _INT.match(token):
        return int(token)
    if token[0] in _INDICATORS or token.lower() in _RESERVED or _AMBIGUOUS.match(token) \
            or ": " in token or token != token.strip():
        raise SourceError(f"{at}: 标准库回退解析器不支持标量 {token!r}（请加引号，或安装 pyyaml）")
    if token[0] == '"':
        try:
            return json.loads(token)
        except json.JSONDecodeError as exc:
            raise SourceError(f"{at}: 双引号标量不是合法的 JSON 字符串：{exc}") from exc
    if token[0] == "'":
        if len(token) < 2 or not token.endswith("'"):
            raise SourceError(f"{at}: 单引号标量未闭合")
        return token[1:-1].replace("''", "'")
    return token


def _stdlib_load(text: str, where: str) -> dict:
    """只支持：整行注释、「key: value」块映射（缩进表示嵌套）、平文/单引号/双引号标量。"""
    root: dict = {}
    stack: list[tuple[int, dict]] = [(-1, root)]
    for line_no, raw in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
        if not raw.strip() or raw.startswith("#"):
            continue
        at = f"{where}:{line_no}"
        if raw != raw.rstrip():
            raise SourceError(f"{at}: 行尾不能有空白")
        stripped = raw.lstrip(" ")
        if stripped.startswith("\t") or stripped[0] in _INDICATORS:
            raise SourceError(f"{at}: 标准库回退解析器不支持该行写法")
        indent = len(raw) - len(stripped)
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):(?: (.*))?$", stripped)
        if not match:
            raise SourceError(f"{at}: 标准库回退解析器只支持「key: value」块映射")
        while stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1]
        key, token = match.groups()
        if key in parent:
            raise SourceError(f"{at}: 重复键 {key!r}")
        if token is None:
            child: dict = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _stdlib_scalar(token, at)

    def settle(value):
        if isinstance(value, dict):
            for key, child in list(value.items()):
                value[key] = None if child == {} else settle(child)   # 空嵌套块 = null，与 PyYAML 一致
        return value

    return settle(root)


def _stdlib_type_ok(value, type_name: str) -> bool:
    if type_name == "null":
        return value is None
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name in ("integer", "number"):
        return isinstance(value, (int, float)) and not isinstance(value, bool) \
            and (type_name == "number" or isinstance(value, int))
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "object":
        return isinstance(value, dict)
    if type_name == "array":
        return isinstance(value, list)
    raise SourceError(f"schema: 标准库回退校验器不支持 type {type_name!r}")


def _stdlib_validate(doc, schema: dict, where: str) -> list[str]:
    unsupported = set(schema) - _KEYWORDS - _ANNOTATIONS
    if unsupported:
        raise SourceError(f"schema: 标准库回退校验器不支持关键字 {sorted(unsupported)}（请安装 jsonschema）")

    def check(value, node: dict, path: str) -> list[str]:
        at = f"{where}: {path}"
        if "type" in node:
            types = node["type"] if isinstance(node["type"], list) else [node["type"]]
            if not any(_stdlib_type_ok(value, t) for t in types):
                return [f"{at}: {value!r} 不是 {node['type']}"]
        errors = []
        if "enum" in node and not any(type(value) is type(item) and value == item for item in node["enum"]):
            errors.append(f"{at}: {value!r} 不在枚举 {node['enum']} 中")
        if isinstance(value, str):
            if "minLength" in node and len(value) < node["minLength"]:
                errors.append(f"{at}: 长度 {len(value)} < minLength {node['minLength']}")
            if "pattern" in node and not re.search(node["pattern"], value):
                errors.append(f"{at}: {value!r} 不匹配 {node['pattern']!r}")
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and "minimum" in node and value < node["minimum"]:
            errors.append(f"{at}: {value!r} < minimum {node['minimum']}")
        if isinstance(value, dict):
            for key in node.get("required", []):
                if key not in value:
                    errors.append(f"{at}: 缺少必填字段 {key!r}")
            properties = node.get("properties", {})
            for key, child in value.items():
                if key in properties:
                    errors += check(child, properties[key], f"{path}/{key}" if path else key)
                elif node.get("additionalProperties", True) is False:
                    errors.append(f"{at}: 不允许的字段 {key!r}")
        return errors

    return check(doc, schema, "<root>")


def load_stdlib_stack():
    return ("stdlib fallback（未用 pyyaml/jsonschema；pip install pyyaml jsonschema 可启用完整实现）",
            _stdlib_load, _stdlib_validate)


def load_schema() -> dict:
    try:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SourceError(f"schema 读取失败 {SCHEMA_PATH.relative_to(ROOT).as_posix()}：{exc}") from exc
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise SourceError("schema 顶层必须是 type=object 的 JSON Schema")
    return schema


# ---------- 读取、校验、排序、输出 ----------

def load_sources(load, validate, schema: dict) -> tuple[dict[str, dict], list[str]]:
    files = sorted(SOURCES_DIR.glob("*.yaml")) + sorted(SOURCES_DIR.glob("*.yml"))
    if not files:
        raise SourceError(f"{SOURCES_DIR.relative_to(ROOT).as_posix()} 下没有 YAML 文件")
    sources: dict[str, dict] = {}
    errors: list[str] = []
    for path in files:
        where = path.relative_to(ROOT).as_posix()
        try:
            doc = load(path.read_text(encoding="utf-8"), where)
            errors += validate(doc, schema, where)
            feed_id = doc.get("feed_id")
            if feed_id != path.stem:
                errors.append(f"{where}: feed_id {feed_id!r} 与文件名 {path.stem!r} 不一致")
            if isinstance(feed_id, str):
                for col in COLUMNS:
                    if isinstance(doc.get(col), str) and re.search(r"[\t\r\n]", doc[col]):
                        errors.append(f"{where}: {col} 含制表符或换行，无法写入 TSV")
                if feed_id in sources:
                    errors.append(f"{where}: feed_id {feed_id!r} 重复")
                sources.setdefault(feed_id, doc)
        except (SourceError, OSError, UnicodeDecodeError) as exc:
            errors.append(str(exc))
    return sources, errors


def legacy_order() -> list[str]:
    """旧表登记顺序 = 现有 sources.tsv 的 feed_id 列（坏行也取得到首列，所以这里不解析整行）。"""
    if not TSV_PATH.exists():
        return []
    return [line.split("\t", 1)[0] for line in TSV_PATH.read_text(encoding="utf-8").splitlines()[1:] if line]


def ordered(sources: dict[str, dict], sort: bool) -> tuple[list[str], str]:
    if sort:
        return sorted(sources), "feed_id 排序（--sort）"
    legacy = legacy_order()
    order = [feed_id for feed_id in legacy if feed_id in sources]
    order += sorted(feed_id for feed_id in sources if feed_id not in legacy)
    return order, "旧表登记顺序（新 feed_id 追加；--sort 切 feed_id 排序）"


def render_tsv(sources: dict[str, dict], order: list[str]) -> bytes:
    lines = ["\t".join(COLUMNS)]
    for feed_id in order:
        doc = sources[feed_id]
        lines.append("\t".join(NULL if doc[col] is None else str(doc[col]) for col in COLUMNS))
    return ("\n".join(lines) + "\n").encode("utf-8")


def upstream_mismatches(sources: dict[str, dict]) -> list[str]:
    if not UPSTREAM_PATH.exists():
        return []
    found = []
    for line in UPSTREAM_PATH.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        cells = line.split("\t")
        feed_id = cells[0]
        doc = sources.get(feed_id)
        if doc is None:
            found.append(f"{feed_id}: upstream-feeds.tsv 有、rules/sources 无")
            continue
        for col, index in UPSTREAM_COLS:
            ours = NULL if doc[col] is None else str(doc[col])
            theirs = cells[index] if len(cells) > index else "<缺列>"
            if theirs != ours:
                found.append(f"{feed_id}.{col}: upstream-feeds.tsv={theirs!r} / YAML={ours!r}")
    return found


def normalize_eol(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def changed_lines(before: bytes | None, after: bytes) -> int | None:
    if before is None:
        return None
    return sum(1 for a, b in zip_longest(normalize_eol(before).split(b"\n"), after.split(b"\n")) if a != b)


def main() -> int:
    parser = argparse.ArgumentParser(description="校验 rules/sources/*.yaml 并反向生成 rules/sources.tsv")
    parser.add_argument("--check", action="store_true", help="只校验，并断言 sources.tsv 与 YAML 同步")
    parser.add_argument("--sort", action="store_true", help="行按 feed_id 排序（默认保持旧表登记顺序）")
    parser.add_argument("--force-stdlib", action="store_true", help="强制使用标准库回退实现")
    args = parser.parse_args()
    rel = lambda p: p.relative_to(ROOT).as_posix()  # noqa: E731

    try:
        if args.force_stdlib:
            name, load, validate = load_stdlib_stack()
        else:
            try:
                name, load, validate = load_full_stack()
            except ImportError:
                name, load, validate = load_stdlib_stack()
        schema = load_schema()
        sources, errors = load_sources(load, validate, schema)
        if errors:
            print(f"validation failed: {len(errors)} error(s)", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
            return EXIT_FAIL
        order, order_note = ordered(sources, args.sort)
        data = render_tsv(sources, order)
        print(f"schema: {rel(SCHEMA_PATH)} · validator: {name}")
        print(f"{len(sources)} validated")
        current = TSV_PATH.read_bytes() if TSV_PATH.exists() else None
        target = f"{rel(TSV_PATH)}: {len(order)} 行 × {len(COLUMNS)} 列，顺序：{order_note}"
        if current is not None and normalize_eol(current) == data:
            if current == data or args.check:
                print(f"{target} · 与现有文件" + ("一致" if current == data else "内容一致（仅行尾 CR 不同）"))
            else:
                TSV_PATH.write_bytes(data)
                print(f"{target} · 已写入（内容未变，仅行尾规范化为 LF）")
        elif args.check:
            print(f"{target} · 与现有文件不一致（去掉 --check 可重新生成）")
            print(f"check failed: {rel(TSV_PATH)} 未与 YAML 同步", file=sys.stderr)
            return EXIT_FAIL
        else:
            TSV_PATH.write_bytes(data)
            changed = changed_lines(current, data)
            print(f"{target} · 已写入" + ("" if changed is None else f"，较原文件变更 {changed} 行"))
        mismatches = upstream_mismatches(sources)
        if mismatches:
            print(f"warn: upstream-feeds.tsv 与 YAML 有 {len(mismatches)} 处不一致（仅提示，未改动）：")
            for item in mismatches:
                print(f"  - {item}")
    except (SourceError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAIL
    return 0


if __name__ == "__main__":
    sys.exit(main())
