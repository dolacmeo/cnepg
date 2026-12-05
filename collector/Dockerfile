# cnepg 采集器镜像（路线二 T2-02）：python 3.12 + chromium(playwright) ，入口 collector/cli.py
#
# 构建：docker build -t cnepg-collector:local collector/
# 运行（仓库挂到 /work，锚点仓库 cnrtinfos 只读挂到 /cnrtinfos，缓存与产物各用一个卷）：
#   docker run --rm -v D:/Project/cnepg:/work -v D:/Project/cnrtinfos:/cnrtinfos:ro \
#     -v cnepg-cache:/cache -v cnepg-out:/out cnepg-collector:local --date 2026-12-05
# 卸载：docker image rm cnepg-collector:local；docker volume rm cnepg-cache cnepg-out
FROM python:3.12-slim

# 可选：PyPI 镜像源与 Playwright 浏览器下载镜像，只在网络到 pypi.org / playwright CDN 很慢时用，例如
#   --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple --build-arg PLAYWRIGHT_DOWNLOAD_HOST=https://npmmirror.com/mirrors/playwright
# 留默认（GitHub Actions）即官方源。这些变量对多架构同样生效（arm64 容器里下载 arm64 版 chromium）。
# DEBIAN_MIRROR 非空时把 apt 源里的 deb.debian.org 换成该主机（`playwright install --with-deps` 要装约 20 个系统包）。
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PLAYWRIGHT_DOWNLOAD_HOST=
ARG DEBIAN_MIRROR=

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai \
    CNRTINFOS_PATH=/cnrtinfos \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# playwright==1.63.0 对应 chromium-1243（与本机已验证的渲染型源版本一致，见 docs/source-inventory.md §29.5）。
# chromium 的系统依赖（libnss3 / libatk / 字体等）由 `playwright install --with-deps` 用 apt 一次装齐。
# 浏览器装到 /ms-playwright（而非 /root/.cache），非 root 用户（docker run --user）也能找到。
RUN if [ -n "${DEBIAN_MIRROR}" ]; then \
      sed -i "s|deb.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    fi \
 && pip install --no-cache-dir playwright==1.63.0 pyyaml jsonschema pypinyin pillow lxml \
 && playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/* /root/.cache

# /work = 仓库根（scripts/、rules/（源与规则）、epg/（运行配置）、site/、dist/ 都在这里）；/cache = tmp 缓存卷；/out = 产物卷。
# 挂载点放开权限，--user 非 root 运行时也能写卷。
RUN mkdir -p /work /cache /out && chmod 777 /cache /out
WORKDIR /work

ENTRYPOINT ["python", "collector/cli.py"]
