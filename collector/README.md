# collector/ — 路线二「自动化抓取与存储」采集器（T2-01～T2-04）

一条命令完成 **fetch → merge → quality → bundle → corrections → publish**：按顺序调用仓库里已有的脚本
（`scripts/run_pipeline.py` 的步骤表、`check_quality.py`、`build_bundle.py`、`apply_corrections.py`、`archive_release.py`），
用 subprocess 在仓库根目录运行，**不修改 `scripts/` 与 `epg/` 下的任何文件**（`rules/` 里只有 `align` 步骤重写 `cnrtv-channel-map.tsv`）。规划见 `docs/goals-plan.md` `2`。

| 文件 | 作用 |
|---|---|
| `collector/cli.py` | 采集器入口：编排六个阶段、统一日志、退出码、代理注入、不可达源保留旧产物、运行摘要 |
| `collector/paths.py` | 全部路径集中于此（仓库根、规则根、锚点仓库、缓存卷、产物卷）；规则根 `rules/`（`CNEPG_RULES_DIR`）只在这里定义一次，`scripts/` 经 `resolve_rules_root()` 共用 |
| `collector/Dockerfile` | `python:3.12-slim` + playwright 1.63.0（chromium）+ pyyaml/jsonschema/pypinyin/pillow；入口 `python collector/cli.py` |
| `collector/test_cli.py` | 离线单元测试（unittest，不联网） |
| `.github/workflows/collect.yml` | 定时（UTC 19:30 / 03:30）+ 手动：构建镜像 → 运行采集器 → 质量门 → 发布 Release → 写 job summary |

## 1. 本机直接运行（Python ≥ 3.10，仅标准库）

```bash
python collector/cli.py                                  # D = 今天（Asia/Shanghai），全流程；没有 GITHUB_TOKEN 时发布步只打印计划
python collector/cli.py --date 2026-12-05 --skip-fetch --skip-publish   # 只用已有 tmp/ 产物出片
python collector/cli.py --proxy http://127.0.0.1:7897 --prune            # 代理端口可达才注入 HTTPS_PROXY/HTTP_PROXY
python -m unittest discover -s collector -p "test_*.py"                   # 离线测试（29 项）
```

| 参数 | 说明 |
|---|---|
| `--date D` | D（YYYY-MM-DD），默认今天；作用于 bundle / corrections / publish 与运行摘要（抓取步总是取上游当前可得的数据） |
| `--skip-fetch` | 跳过所有联网抓取步（cnrtv 枚举/解析、cntv、cnr、csztv、tvmao、exec_rules），只用已有 `tmp/` 与 `data/raw/` 出片；离线步 align 仍执行 |
| `--skip-publish` | 不发布 Release |
| `--prune` | 发布后把日版 release 滚动到只保留最近 7 天（`archive_release.py --prune`；月封存 `archive-<YYYY-MM>` 不删） |
| `--skip-monthly` | 不往月封存追加 |
| `--proxy URL` | 代理；默认取 `epg/ops.json` 的 `proxy`，传空串关闭。只有端口可达（TCP 2 秒内建连）才注入，否则记录后直连 |
| `--rules-dir DIR` | 源与规则根目录（含 `rules/`、`sources/`、`schema/` 与 `upstream-*.tsv` 等映射表），默认 `rules/`。经 `CNEPG_RULES_DIR` 传给子进程，`scripts/` 下的脚本用 `collector/paths.py` 的 `resolve_rules_root()` 读同一变量 |
| `--strict-fetch` | 任一抓取步失败即退出（默认：保留旧产物、记录后继续） |
| `--export-xmltv` | 合并后再跑 `scripts/export_xmltv.py` 导出 `dist/guide.xml`（默认不跑：它不进归档） |
| `--no-cache` / `--no-out` | 不与 `/cache` 同步、不复制到 `/out` |

退出码（与 `scripts/daily_run.py` 一致）：**0** 成功；**2** 参数/预检失败；**3** 抓取或合并失败；**4** 质量门失败；**5** bundle 失败；**6** 发布失败；**7** 修正链路失败。

环境变量：`GITHUB_TOKEN`（发布 Release 用）、`CNEPG_REPO`（默认 `dolacmeo/cnepg`）、`CNRTINFOS_PATH`（频道名录锚点仓库，默认 `../cnrtinfos`）、
`CNEPG_ROOT` / `CNEPG_RULES_DIR` / `CNEPG_CACHE_DIR` / `CNEPG_OUT_DIR`（见 `paths.py` 文件头）。

## 2. 阶段与脚本的对应

| 阶段 | 调用的脚本（cwd = 仓库根） | 失败时 |
|---|---|---|
| fetch | `run_pipeline.py` 步骤表中 `crosscheck` 之前的步骤：`cnrtv_media_all.py`、`cnrtv_enumerate_regions.py`、`adapters/cnrtv_batch.py`、`align_channels.py`、`adapters/cntv_tv.py`、`adapters/cnr.py`、`adapters/csztv.py`、`adapters/tvmao_tv.py`、`exec_rules.py --feed … --force-fetch` | 记录后继续（见 `4`） |
| merge | `crosscheck_kuke31.py` → `build_unified.py`（合并出片 `site/`，含 `manifest.merge.ruleSources`） | 退出 3 |
| quality | `check_quality.py`（A1–A9 硬断言） | 退出 4，不打包、不发布 |
| bundle | `build_bundle.py --date D` → `dist/bundle/<D>/`（窗口 D-1 + D；`checksums.json`、`coverage.json`、`guide-d*.xml.gz`、按省子集、`release.json`） | 退出 5 |
| corrections | `apply_corrections.py --date D`（昨日回扑，append-only） | 退出 7 |
| publish | `archive_release.py --date D [--prune] [--skip-monthly]`（最新 `latest`、日版 `bundle-<D>`、月封存 `archive-<YYYY-MM>`；内部布局会先转成对外布局） | 退出 6 |

步骤表直接从 `scripts/run_pipeline.py` 读取（`STEPS`），新增源只改那边；读取失败时退回 `cli.py` 内的副本并在摘要里注明。

## 3. 日志、摘要与产物

- 统一日志：`logs/collector-<D>.log`（采集器自己的行带 +08:00 时间戳；每个脚本的 stdout/stderr 原样追加）。
- 运行摘要：`tmp/collector/summary-<D>.md`（给人看，GitHub Actions 直接追加进 job summary）与 `tmp/collector/run-<D>.json`（给程序读：
  每步状态/退出码/秒数、逐源成败、`coverage.json`、发布结果）。放在 `tmp/` 是因为它已 gitignore，不污染仓库。
- 源成败状态：`tmp/collector/source-state.json` 记每个源的连续失败次数，≥2 次在摘要里标 🔴。缓存卷会带上它，跨次运行仍然有效。
- 产物卷：启用了 `/out` 时，bundle 结束后把 `dist/bundle/<D>/`、`run-<D>.json`、`summary-<D>.md` 复制到 `/out`。

## 4. 不可达的源：保留旧产物，不中断

- 抓取步运行前先备份其产物（`tmp/cnrtv-*.json`、`tmp/cntv-tv.json` … 、`rules/cnrtv-channel-map.tsv`）到 `tmp/collector/backup/`；
  步骤失败、或返回 0 却写出空产物（如 cnrtv 全部请求失败时的 `{}`）时，用备份回滚并把该步记为 `stale`；没有备份就丢弃空产物、记为 `failed`。
  下游合并对缺失的源按「无数据」处理，质量门照常把关。
- 规则源（`exec_rules.py`）本身就不覆盖旧产物；成败来自 `data/raw/<feed>/<D>.meta.json`（requests / hit / stale / error / offline / skipped-breaker）：
  `ok` → `degraded`（部分请求失败）→ `stale`（当日文件缺失或 meta 早于本次运行开始，用的是旧产物）→ `failed` / `missing`。
  入片档数取自 `site/manifest.json` 的 `merge.ruleSources[feed].inOutput`。
- 适配器源（cntv-zh / cnr-cn / csztv-cn / tvmao-zh / cnrtv-cn）看联网抓取步的状态与产物检查；它们的 `data/raw/` 不参与合并，也不列进规则源表。
- 抓取步产物若与抓取前只差换行符（容器写 LF、Windows 写 CRLF；如入库文件 `rules/cnrtv-channel-map.tsv`），采集器把原文件字节放回去，`git status` 不会因此显示改动。
- `--skip-fetch` 时规则源与适配器源一律记 `skipped`：不计成败，也不动连续失败计数。
- 跨次运行的「旧产物」来自缓存：Docker 用 `/cache` 卷（抓取前只补缺失文件，结束后回写）；GitHub Actions 用 `actions/cache`（`tmp/` + `data/raw/`，14 天滚动）。

## 5. Docker

```bash
# 构建（上下文只需 collector/）
docker build -t cnepg-collector:local collector/

# 运行：仓库 → /work，锚点仓库 cnrtinfos → /cnrtinfos（只读），tmp 缓存卷 → /cache，产物卷 → /out
docker run --rm \
  -v D:/Project/cnepg:/work -v D:/Project/cnrtinfos:/cnrtinfos:ro \
  -v cnepg-cache:/cache -v cnepg-out:/out \
  -e GITHUB_TOKEN -e CNEPG_REPO=dolacmeo/cnepg \
  cnepg-collector:local --date 2026-12-05 --prune
```

- Linux / CI 上建议加 `--user "$(id -u):$(id -g)" -e HOME=/tmp`：镜像里浏览器装在 `/ms-playwright`（`PLAYWRIGHT_BROWSERS_PATH`），非 root 也能用；
  以 root 跑时 chromium 无 `--no-sandbox` 会拒绝启动，渲染型源（河北）会记为失败，其余源不受影响。
- `/cache`：挂了卷才启用；把卷直接挂到 `/work/tmp` 也行（此时不再同步）。`/out` 同理。
- 锚点仓库：脚本通过 `CNRTINFOS_PATH`（镜像内默认 `/cnrtinfos`）读频道名录 `dist/cnrtinfos.json`，不挂会在预检时报错（退出 2）。
- 卸载：`docker image rm cnepg-collector:local`；`docker volume rm cnepg-cache cnepg-out`。

### 本机构建记录（2026-12-05，先查后装）

本机的 Docker 引擎（Kiri，WSL2）能 `docker pull`，但 BuildKit 解析 `docker.io` 时对 `auth.docker.io` 的直连会被重置。
处理：建一个**临时** builder，用 BuildKit 配置把 `docker.io` 解析指到镜像站 `docker.m.daocloud.io`，RUN 步骤走本机代理；构建后核对基础镜像 digest 与官方一致
（`python:3.12-slim@sha256:5b5fe805…`），然后删除临时 builder：

```bash
printf '[registry."docker.io"]\n  mirrors = ["docker.m.daocloud.io"]\n' > /tmp/cnepg-buildkitd.toml
docker buildx create --name cnepg-build --driver docker-container --driver-opt network=host --config /tmp/cnepg-buildkitd.toml
docker buildx build --builder cnepg-build --load \
  --build-arg HTTPS_PROXY=http://192.168.65.254:7897 --build-arg HTTP_PROXY=http://192.168.65.254:7897 \
  -t cnepg-collector:local collector/
docker buildx rm cnepg-build          # 卸载临时 builder
```

（`192.168.65.254` 是本机 Docker 的 `host.docker.internal`，7897 是 `epg/ops.json` 里的代理端口。）
GitHub 托管 runner 没有这个限制，工作流直接 `docker/build-push-action` 并用 GHA 缓存。

本机验证（2026-12-05）：`docker run --rm -v D:/Project/cnepg:/work -v D:/Project/cnrtinfos:/cnrtinfos:ro -v /cache -v /out cnepg-collector:local --date 2026-12-05 --skip-fetch --skip-publish`
→ rc=0：align / crosscheck / build / quality / bundle / corrections 全部 ok，约 4 分钟（Windows 绑定挂载较慢）；`/cache`、`/out` 用匿名卷，随 `--rm` 一起删除。

## 6. GitHub Actions（`.github/workflows/collect.yml`）

- 触发：`cron` UTC 19:30（北京 03:30，补全 D-1）与 UTC 03:30（北京 11:30）；`workflow_dispatch` 可指定日期、是否滚动、是否只出片。
- 步骤：检出 cnepg 与 cnrtinfos（锚点）→ 恢复缓存 → 构建/缓存镜像 → `docker run` 运行采集器（`GITHUB_TOKEN` 来自 `${{ secrets.GITHUB_TOKEN }}`，`permissions: contents: write`）→
  把 `tmp/collector/summary-<D>.md` 写进 `$GITHUB_STEP_SUMMARY`（覆盖率 + 各源成败）→ 上传日志与 bundle artifact（14 天）→ 保存缓存。
- 任一非零退出码都会让 job 失败（质量门失败 = 退出 4）；不可达的源只在摘要里标红，不中断。
- 日常链路不走这里：本机 `scripts/daily_run.py` → `scripts/publish_bundle_branch.py` 推送 `a` 分支（对外布局：`e.xml.gz`、`e.xml`、`e-1.xml.gz`、`p-<gb>.xml.gz`、`a.json`、`s.json`、`c/`、`d/`，分支里保留 `archive.yml`）→ `archive.yml` 被 push 触发，用 `archive_release.py --bundle-dir bundle` 归档；`collect.yml` 仅手动触发。
- YAML 里 `${{ }}` 只出现在块式标量/块式映射的值里，不放进 `{}` 流式映射（此前 `pages.yml` 因此解析失败）。

## 7. 镜像（GHCR / Docker Hub）

采集器镜像由 [`.github/workflows/images.yml`](../.github/workflows/images.yml) 与服务端一起发布（触发与标签规则见 [server/README.md `7`](../server/README.md)）：`main` 上 `collector/**`、`server/**` 或该工作流有改动即自动运行，也可手动触发并附加一个自定义标签。平台 `linux/amd64` 与 `linux/arm64`：Playwright 官方系统要求写明 Debian 12/13、Ubuntu 22.04/24.04 支持 x86-64 **与 arm64**（<https://playwright.dev/docs/intro>），`playwright install` 在 arm64 容器里会下载 arm64 版 chromium，因此 `collector/Dockerfile` 不需要按架构分支。

| 仓库 | 镜像地址 | 说明 |
|---|---|---|
| GHCR | `ghcr.io/dolacmeo/cnepg-collector:<tag>` | 用仓库自带的 `GITHUB_TOKEN` 推送；首次发布后到仓库 Packages 把该包设为 public，否则拉取要先 `docker login ghcr.io` |
| Docker Hub | `docker.io/<DOCKERHUB_USERNAME>/cnepg-collector:<tag>` | `<DOCKERHUB_USERNAME>` 是仓库 secrets `DOCKERHUB_USERNAME` 的占位（配合 `DOCKERHUB_TOKEN`），需在仓库 Settings → Secrets 配置；未配置时跳过 Docker Hub 推送 |

可用标签：`latest`（`main` 最新）、`yyyymmdd`（构建日，Asia/Shanghai）、7 位 git 短哈希；手动触发可再附加一个自定义标签（如 `v1.0.0`）。

拉取与运行（挂载与 `5` 一致：仓库 → `/work`，锚点仓库 cnrtinfos 只读 → `/cnrtinfos`，缓存卷 → `/cache`，产物卷 → `/out`）：

```bash
docker pull ghcr.io/dolacmeo/cnepg-collector:latest
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v D:/Project/cnepg:/work -v D:/Project/cnrtinfos:/cnrtinfos:ro \
  -v cnepg-cache:/cache -v cnepg-out:/out \
  -e GITHUB_TOKEN -e CNEPG_REPO=dolacmeo/cnepg \
  ghcr.io/dolacmeo/cnepg-collector:latest --date 2026-12-05 --prune
```


本机验证（2026-12-05）：amd64 构建成功 1 min 39 s，镜像 541 MB，容器内 chromium 153.0.8010.12 可启动并渲染页面，${B}python collector/cli.py --help${B} 正常；构建时用了 Dockerfile 新增的可选镜像参数 ${B}PIP_INDEX_URL${B}（阿里云 PyPI）与 ${B}DEBIAN_MIRROR${B}（阿里云 apt），GitHub Actions 不传、仍用官方源。arm64 在本机用 QEMU 验证到 pip（aarch64 wheel 全部可装）与 apt（arm64 系统包）两步通过，但 chromium 的 linux-arm64 包只有官方 CDN（${B}cdn.playwright.dev${B}）提供，本机 DNS 解析不到、npmmirror 也没有该文件，所以本地没有跑完 arm64 构建；镜像仍按 amd64 + arm64 发布，以 GitHub Actions 首次运行为准（runner 可达官方 CDN）。

`collect.yml`（手动触发的 runner 采集）仍用本地 `build` 出的 `cnepg-collector:local`，不依赖发布镜像。

## 8. 规则根目录 `rules/`（C-02 已迁移）

`epg/sources`、`epg/rules`、`epg/schema`、`epg/upstream-*.tsv`、`epg/cnrtv-channel-map.tsv`、`epg/sources.tsv` 已迁到 `rules/`：
`paths.py` 的 `rules_root` 默认即 `<仓库根>/rules`（可用 `CNEPG_RULES_DIR` / `--rules-dir` 改），`scripts/` 下的脚本经 `collector/paths.py` 的
`resolve_rules_root()` 读取同一环境变量（采集器把它传给每个子进程）。`epg/` 只留运行配置（`ops.json`、`window.json`）与历史账目。
