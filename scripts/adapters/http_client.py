#!/usr/bin/env python3
"""刮削用的最小 HTTP 客户端：JSON GET、资源探测（HEAD），按主机限速。

只用标准库；限速状态按 host 记在进程内，同一进程内的所有适配器共享（串行调用时等价于全局速率）。
任何网络 / 解析错误都不抛出（单源失败只影响它自己），调用方据此记录 errors 并触发熔断。
"""
from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_UA = "cnepg-scraper/1.0 (+https://github.com/dolacmeo/cnepg)"
MAX_BODY = 2_000_000  # 2 MB；元数据接口远小于此，超过即截断（避免异常响应把内存打满）

# 与 music_sources / video_sources 保持一致：不校验证书（部分源证书链不完整），只读元数据
_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE
_LAST: dict[str, float] = {}


def _wait(host: str, min_gap: float) -> None:
    if min_gap <= 0:
        return
    gap = time.time() - _LAST.get(host, 0.0)
    if gap < min_gap:
        time.sleep(min_gap - gap)


def get_text(url: str, *, ua: str = DEFAULT_UA, accept: str = "*/*", min_gap: float = 0.0, timeout: float = 20) -> str:
    """GET 并解码为文本；HTTP / 网络错误照常抛出（调用方决定是否吞掉）。"""
    host = urllib.parse.urlsplit(url).netloc
    _wait(host, min_gap)
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as r:
            return r.read(MAX_BODY).decode("utf-8", "replace")
    finally:
        _LAST[host] = time.time()


def get_json(url: str, *, ua: str = DEFAULT_UA, min_gap: float = 0.0, timeout: float = 20):
    """GET JSON；任何异常都返回 None。"""
    try:
        return json.loads(get_text(url, ua=ua, accept="application/json", min_gap=min_gap, timeout=timeout))
    except Exception:
        return None


def url_ok(url: str, *, ua: str = DEFAULT_UA, min_gap: float = 0.0, timeout: float = 10) -> bool:
    """HEAD 探测资源是否存在。405（不支持 HEAD）视为存在；4xx/5xx 与网络错误视为不存在。"""
    host = urllib.parse.urlsplit(url).netloc
    _wait(host, min_gap)
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": ua})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as r:
            return 200 <= r.status < 400
    except urllib.error.HTTPError as exc:
        return exc.code == 405
    except Exception:
        return False
    finally:
        _LAST[host] = time.time()
