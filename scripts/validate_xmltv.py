#!/usr/bin/env python3
"""G2-12：XMLTV 校验（结构校验 0 错误才通过；--dtd 时再加官方 DTD 校验）。

结构检查：根元素 <tv>；<channel id> 唯一且至少一个 <display-name>；<programme> 的 start/stop 符合
YYYYMMDDHHMMSS +HHMM、start < stop、channel 引用已声明、<title> 非空；programme 按频道内时间升序。
DTD 检查（--dtd）：用 XMLTV 官方仓库的 xmltv.dtd（https://raw.githubusercontent.com/XMLTV/xmltv/master/xmltv.dtd），
  经 lxml 的 etree.DTD 校验。DTD 缓存在 tmp/dtd/xmltv.dtd：已有缓存则离线可用；没有缓存时才联网下载
  （需要代理时通过 HTTPS_PROXY 环境变量，脚本不写死代理）。网络不可用且无缓存 → 打印警告并跳过 DTD 校验（退出码仍为 0）。
用法：python scripts/validate_xmltv.py <file.xml|.xml.gz> [...] [--dtd]     （.gz 自动解压）
退出码：0 通过（或 DTD 因离线被跳过）；1 结构校验失败或 DTD 校验失败。
"""
from __future__ import annotations

import argparse
import gzip
import io
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DTD_URL = "https://raw.githubusercontent.com/XMLTV/xmltv/master/xmltv.dtd"
DTD_CACHE = ROOT / "tmp" / "dtd" / "xmltv.dtd"
TIME = re.compile(r"^\d{14} [+-]\d{4}$")


def validate(path: Path) -> list[str]:
    errs: list[str] = []
    raw = read_xml(path)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        return [f"XML 解析失败: {exc}"]
    if root.tag != "tv":
        errs.append(f"根元素应为 <tv>，实际 <{root.tag}>")
    ids = {}
    for ch in root.findall("channel"):
        cid = ch.get("id")
        if not cid:
            errs.append("channel 缺 id")
            continue
        if cid in ids:
            errs.append(f"channel 重复: {cid}")
        ids[cid] = ch
        if not any((d.text or "").strip() for d in ch.findall("display-name")):
            errs.append(f"channel 无 display-name: {cid}")
    last_stop: dict[str, datetime] = {}
    n = 0
    for p in root.findall("programme"):
        n += 1
        s, e, cid = p.get("start"), p.get("stop"), p.get("channel")
        if not (s and TIME.match(s)) or not (e and TIME.match(e)):
            errs.append(f"programme 时间格式错误: {cid} {s} {e}")
            continue
        ds, de = datetime.strptime(s, "%Y%m%d%H%M%S %z"), datetime.strptime(e, "%Y%m%d%H%M%S %z")
        if de <= ds:
            errs.append(f"programme stop <= start: {cid} {s}")
        if cid not in ids:
            errs.append(f"programme 引用未声明频道: {cid}")
        if not any((t.text or "").strip() for t in p.findall("title")):
            errs.append(f"programme 无 title: {cid} {s}")
        if cid in last_stop and ds < last_stop[cid]:
            errs.append(f"programme 非单调/重叠: {cid} {s}")
        last_stop[cid] = de
    return errs or [f"OK: channels={len(ids)} programmes={n}"]


def read_xml(path: Path) -> bytes:
    return gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()


def load_dtd():
    """返回 (etree.DTD | None, 警告 | None)。有缓存用缓存；无缓存才下载；下载失败返回 None + 警告（离线跳过）。"""
    try:
        from lxml import etree
    except ImportError:
        return None, "未安装 lxml（pip install lxml），无法做 DTD 校验"
    if not DTD_CACHE.exists():
        DTD_CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = DTD_CACHE.with_suffix(".part")
        try:
            req = urllib.request.Request(DTD_URL, headers={"User-Agent": "cnepg-validate-xmltv"})
            with urllib.request.urlopen(req, timeout=60) as r:   # 代理只认 HTTPS_PROXY 环境变量
                data = r.read()
            if b"<!ELEMENT tv" not in data:
                raise ValueError("下载内容不是 XMLTV DTD")
            tmp.write_bytes(data)
            tmp.replace(DTD_CACHE)
        except Exception as exc:   # URLError / timeout / 内容不对
            tmp.unlink(missing_ok=True)
            return None, f"DTD 下载失败且无缓存（{exc.__class__.__name__}: {exc}），跳过 DTD 校验"
    return etree.DTD(str(DTD_CACHE)), None


def dtd_errors(raw: bytes, dtd) -> list[str]:
    from lxml import etree
    doc = etree.parse(io.BytesIO(raw))
    if dtd.validate(doc):
        return []
    return [f"DTD: line {e.line}: {e.message}" for e in dtd.error_log]


def main() -> int:
    ap = argparse.ArgumentParser(description="XMLTV 结构校验；--dtd 再加官方 DTD 校验")
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--dtd", action="store_true", help="再用 XMLTV 官方 DTD 校验（缓存 tmp/dtd/xmltv.dtd；离线且无缓存时跳过）")
    args = ap.parse_args()
    bad = 0
    dtd, warn = load_dtd() if args.dtd else (None, None)
    if warn:
        print(f"warn: {warn}")
    for p in args.files:
        if not p.exists():
            print(f"{p.name}: 文件不存在")
            bad += 1
            continue
        try:
            msgs = validate(p)
        except (OSError, ValueError) as exc:
            msgs = [f"读取失败: {exc}"]
        for m in (msgs if msgs[0].startswith("OK") else msgs[:30]):
            print(f"{p.name}: {m}")
        if not msgs[0].startswith("OK"):
            bad += len(msgs)
        elif dtd is not None:
            errs = dtd_errors(read_xml(p), dtd)
            for m in errs[:30]:
                print(f"{p.name}: {m}")
            if errs:
                bad += len(errs)
                print(f"{p.name}: DTD 校验失败 {len(errs)} 处")
            else:
                print(f"{p.name}: DTD OK ({DTD_CACHE.name})")
        elif args.dtd and dtd is None:
            print(f"{p.name}: DTD 校验已跳过（{warn}）")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
