#!/usr/bin/env python3
"""Nuxt 3 SSR 页面内嵌数据（<script type="application/json" id="__NUXT_DATA__">，devalue 扁平化数组）的解码器。

格式：根为一个 JSON 数组，arr[0] 为根节点；对象 / 数组里的每个值都是「索引」，指向 arr 中的另一项；
["ShallowReactive" | "Reactive" | "Ref" | "ShallowRef" | "EmptyRef", idx] 是包装器，取 idx 指向的节点；
负数索引是 devalue 的特殊值（undefined / hole / NaN / ±Infinity），这里一律返回 None。
依赖：仅标准库。
"""
from __future__ import annotations

import json
import re

TAGS = {"ShallowReactive", "Reactive", "Ref", "ShallowRef", "EmptyRef"}
SPECIALS = {-1: None, -2: None, -3: float("nan"), -4: float("inf"), -5: float("-inf"), -6: -0.0, -7: None}


def extract_array(html_text: str) -> list:
    """取页面里第一个 __NUXT_DATA__ 脚本的 JSON 数组。"""
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', html_text, re.S)
    if not m:
        raise ValueError("页面中没有 __NUXT_DATA__")
    arr = json.loads(m.group(1))
    if not isinstance(arr, list) or not arr:
        raise ValueError("__NUXT_DATA__ 不是非空数组")
    return arr


def decode(arr: list, root_index: int | None = None):
    """把扁平数组还原为嵌套结构；root_index 省略时取 arr[0]。"""
    memo: dict[int, object] = {}

    def walk(i):
        if not isinstance(i, int):
            return i
        if i < 0:
            return SPECIALS.get(i)
        if i in memo:
            return memo[i]
        v = arr[i] if 0 <= i < len(arr) else None
        if isinstance(v, list):
            if v and isinstance(v[0], str) and v[0] in TAGS:
                out = walk(v[1]) if len(v) > 1 else None
            else:
                memo[i] = placeholder = []
                placeholder.extend(walk(x) for x in v)
                out = placeholder
        elif isinstance(v, dict):
            memo[i] = placeholder = {}
            for k, x in v.items():
                placeholder[k] = walk(x)
            out = placeholder
        else:
            out = v
        memo[i] = out
        return out

    return walk(0 if root_index is None else root_index)


def parse(html_text: str):
    """一步到位：HTML → 根对象（通常是 {data: {...}, state: ...}）。"""
    return decode(extract_array(html_text))


def find_key(node, key: str, max_depth: int = 6) -> list:
    """在嵌套结构里找所有键名为 key 的值（广度优先，限制深度）；用于定位 payload 里的数据段。"""
    out, queue = [], [(node, 0)]
    seen = set()
    while queue:
        cur, depth = queue.pop(0)
        if depth > max_depth or id(cur) in seen:
            continue
        if isinstance(cur, dict):
            seen.add(id(cur))
            for k, v in cur.items():
                if k == key:
                    out.append(v)
                queue.append((v, depth + 1))
        elif isinstance(cur, list):
            seen.add(id(cur))
            queue.extend((x, depth + 1) for x in cur)
    return out
