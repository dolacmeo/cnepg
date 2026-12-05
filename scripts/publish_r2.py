#!/usr/bin/env python3
"""把发布物同步到 Cloudflare R2（S3 兼容接口）。

必需环境变量：R2_ACCOUNT_ID / R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY / R2_BUCKET
可选：R2_PREFIX（默认 cnepg/v1）、R2_DRY_RUN=1（只列出不传）

缺变量时自动进入 dry-run，不会发任何请求。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
DIST = ROOT / "dist"

CONTENT_TYPES = {".json": "application/json; charset=utf-8",
                 ".xml": "application/xml; charset=utf-8",
                 ".gz": "application/gzip",
                 ".json.gz": "application/gzip"}

CACHE = {
    "manifest.json": "public, max-age=60",
    "index.json": "public, max-age=300",
    "guide.xml.gz": "public, max-age=900",
    "checksums.json": "public, max-age=900",
}


def ctype(path: Path) -> str:
    if path.name.endswith(".json.gz"):
        return "application/gzip"
    return CONTENT_TYPES.get(path.suffix, "application/octet-stream")


def cache_header(name: str) -> str:
    return CACHE.get(name, "public, max-age=3600")


def collect():
    items = []
    for base in (SITE, DIST):
        for p in sorted(base.rglob("*")):
            if p.is_file():
                items.append(p)
    return items


def main() -> int:
    files = collect()
    total = sum(p.stat().st_size for p in files)
    print(f"待发布文件: {len(files)}  合计: {total / 1024 / 1024:.2f} MB")
    env = {k: os.environ.get(k) for k in
           ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET")}
    dry = os.environ.get("R2_DRY_RUN") == "1" or not all(env.values())
    prefix = os.environ.get("R2_PREFIX", "cnepg/v1").strip("/")
    if dry:
        print("干跑模式（缺凭据或 R2_DRY_RUN=1）：只列出对象键与 Content-Type")
        for p in files[:8]:
            rel = p.relative_to(ROOT).as_posix()
            print(f"  {prefix}/{rel:<48} {ctype(p):<34} {cache_header(p.name)}")
        if len(files) > 8:
            print(f"  … 其余 {len(files) - 8} 个")
        print("设置 R2_ACCOUNT_ID / R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY / R2_BUCKET 后重跑即可上传。")
        return 0
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        print("缺 boto3，请先 pip install boto3")
        return 2
    s3 = boto3.client(
        "s3",
        endpoint_url=f"https://{env['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
        aws_access_key_id=env["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=env["R2_SECRET_ACCESS_KEY"],
        config=Config(signature_version="s3v4", retries={"max_attempts": 3}),
    )
    for i, p in enumerate(files, 1):
        rel = p.relative_to(ROOT).as_posix()
        key = f"{prefix}/{rel}"
        s3.upload_file(str(p), env["R2_BUCKET"], key, ExtraArgs={
            "ContentType": ctype(p),
            "CacheControl": cache_header(p.name),
        })
        if i % 500 == 0:
            print(f"  已上传 {i}/{len(files)}")
    print(f"完成：{len(files)} 个对象 -> s3://{env['R2_BUCKET']}/{prefix}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())