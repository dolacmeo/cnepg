# CNEPG · 中国广播电视 EPG：可部署服务端 + 自动化采集与归档

cnepg 以 [cnrtinfos](https://github.com/dolacmeo/cnrtinfos) 的频道名录为规范锚点，采集中国内地与港澳台的电视、广播节目单，整理为统一的数据契约，并对外提供可部署的查询服务。项目由两条路线组成，二者只通过数据契约（[docs/data-contract.md](docs/data-contract.md)）耦合：

- **路线一 · 可部署服务端（Rust）**：内置接入（ingest）、SQLite 存储与缓存，只消费归一化后的节目单数据，对外提供 REST `/v1`、OpenAPI 3.1 文档与 MCP；不含任何源与抓取规则。
- **路线二 · 自动化采集与归档**：采集器按 `rules/` 中的源登记与抓取规则取数，经按档合并、质量门打包为日版 bundle，归档到 GitHub Release，并通过 `a` 分支经 jsDelivr 分发。新增或替换一个源只改 YAML，不改代码。

整体设计见 [docs/architecture.md](docs/architecture.md)。

## 数据流

```
rules/（源登记 sources/*.yaml · 抓取规则 rules/*.yaml · JSON Schema · 映射表，纯数据）
        │
        ▼
collector/cli.py（采集器）fetch → merge → quality（A1–A9 硬断言）→ bundle → corrections → publish
        │   出片：site/（契约分片 d/ · ch/ · index.json · all.json 搜索索引）
        │   dist/bundle/<D>/  内部布局：manifest.json · coverage.json · checksums.json · corrections.json
        │                       guide-d0|d1.xml.gz · guide-<gb>.xml.gz · site/（窗口内分片）
        ▼
scripts/publish_bundle_branch.py   转成对外布局，推送到 a 分支 ──▶ jsDelivr  cdn.jsdelivr.net/gh/dolacmeo/cnepg@a/
        │  push
        ▼
.github/workflows/archive.yml      归档到 GitHub Release：latest（固定地址）· d<yyyymmdd> · w<周一> · m<1 日> · y<0101>
        │
        ▼
server/ ingest                      从本地目录 / 挂载卷 / 归档包 URL 拉取 bundle，核对 checksums.json 后入库
        │
        ▼
store（SQLite）+ cache（LRU、ETag）──▶ REST /v1（OpenAPI 3.1）· MCP /mcp（6 个工具）
```

服务端既可以起进程（镜像 / 程序包），也可以把 `cnepg_server` 当库嵌入：构造 `Config` → `build_context` → `ingest::ingest_all` → 读 `store` 或挂 `build_router`，MCP 是可选 feature（见 [server/README.md](server/README.md) §10）。

## 快速开始

### 服务端

用 docker compose 运行：数据卷 `cnepg-data` 挂到 `/data`，仓库的 `dist/bundle` 只读挂到 `/bundles`（需要本机已有采集器产出的 `dist/bundle/<D>/`）。

```bash
docker compose -f server/docker-compose.yml up -d --build
curl -s http://127.0.0.1:8080/v1/health        # 返回 200 即就绪；接口文档在 /openapi.json
```

本机没有 bundle 时，用 `CNEPG_BUNDLE_URLS` 指向任一日版 Release 里的归档包（内部布局），服务端启动时下载、校验并入库：

```bash
docker run -d --name cnepg-server -p 127.0.0.1:8080:8080 -v cnepg-data:/data \
  -e CNEPG_BUNDLE_URLS=https://github.com/dolacmeo/cnepg/releases/download/d<yyyymmdd>/server-data-<yyyymmdd>.tar.gz \
  ghcr.io/dolacmeo/cnepg-server:latest
curl -s http://127.0.0.1:8080/v1/health
```

不用 Docker 时可直接运行日版 Release 附带的程序包，见下文「独立运行程序包」。全部环境变量见 [server/README.md](server/README.md)；把服务端嵌进自己的进程时见该文档 §10。

### 采集器

采集器需要同时检出频道名录仓库 cnrtinfos，并只读挂载到 `/cnrtinfos`。

```bash
docker build -t cnepg-collector:local collector/          # python:3.12-slim + chromium（playwright）

# 离线试跑：只用已有产物出片
docker run --rm -v /path/to/cnepg:/work -v /path/to/cnrtinfos:/cnrtinfos:ro \
  -v cnepg-cache:/cache -v cnepg-out:/out cnepg-collector:local --skip-fetch --skip-publish

# 正式采集并归档到 GitHub Release
docker run --rm -v /path/to/cnepg:/work -v /path/to/cnrtinfos:/cnrtinfos:ro \
  -v cnepg-cache:/cache -v cnepg-out:/out -e GITHUB_TOKEN -e CNEPG_REPO=dolacmeo/cnepg cnepg-collector:local --prune
```

Linux / CI 上加 `--user "$(id -u):$(id -g)" -e HOME=/tmp`。全部参数、退出码与各阶段说明见 [collector/README.md](collector/README.md)。

日常运行由本机计划任务驱动：`scripts/daily_run.py` 每天两轮（03:30 补全前一天、11:30 刷新当天），产出 bundle 后推送 `a` 分支，GitHub Actions 收到推送后归档；采集器镜像也可在能连通各上游的网络环境里通过 `collect.yml` 手动触发。调度细节见 [docs/pipeline.md](docs/pipeline.md)。

## 获取数据

分发只用 **GitHub Release + jsDelivr**。所有 XMLTV 在发布前均经 [XMLTV 官方 DTD](https://github.com/XMLTV/xmltv/blob/master/xmltv.dtd) 校验；每个 Release 带 `checksums.json`（除它本身外每个资产的 sha256），`a` 分支上的文件与分支内的 `checksums.json` 核对。

### 标签体系

日期一律为 `yyyymmdd`（Asia/Shanghai）。

| 类型 | 标签 | 覆盖范围 | 保留期 | 资产 |
|---|---|---|---|---|
| 最新 | `latest`（名称「最新节目单」） | 当天（D） | 长期；每天覆盖同名资产，地址不变 | `e.xml.gz`、`e.xml`、`a.json`，以及当日的 `server-data-<yyyymmdd>.tar.gz` 与程序包 |
| 日 | `d<yyyymmdd>` | 当日（窗口 D-1 + D） | 最近 7 个 | `e.xml.gz`（当日）、`e.xml`、`e-1.xml.gz`（前一日）、`coverage.json`、`manifest.json`、`corrections.json`、`checksums.json`、`site-<yyyymmdd>.tar.gz`（对外布局：`c/`、`d/`、`a.json`、`s.json`）、`server-data-<yyyymmdd>.tar.gz`（内部布局）、`cnepg-server-<os>-<arch>.zip`、`rules.zip` |
| 周 | `w<yyyymmdd>`，日期为该周周一 | 周一至周日 | 最近 4 个 | `e-<起>-<止>.xml.gz`、`s-<起>-<止>.tar.gz`、`server-data-<起>-<止>.tar.gz`（内部布局，各日版原样并入）、`coverage.json`、`manifest.json`、`checksums.json` |
| 月 | `m<yyyymmdd>`，日期为当月 1 日 | 1 日至月末 | 最近 12 个 | 同周版 |
| 年 | `y<yyyymmdd>`，日期为当年 1 月 1 日 | 1 月 1 日至 12 月 31 日 | 长期 | `e-<起>-<止>.xml.gz`、`index.json`（该年 12 个月版 Release 的标签、资产名与 sha256）、`checksums.json`；不打包全年明细 |

下载地址：`https://github.com/dolacmeo/cnepg/releases/download/<标签>/<资产>`。

固定地址（始终指向 `latest`）：

- https://github.com/dolacmeo/cnepg/releases/latest/download/e.xml.gz
- https://cdn.jsdelivr.net/gh/dolacmeo/cnepg@a/e.xml.gz
- https://cdn.jsdelivr.net/gh/dolacmeo/cnepg@a/a.json

周 / 月 / 年版由 `scripts/build_period_release.py` 从周期内的日版合并而成：每个日期取覆盖它的最新日版（优先 `d<次日>`），同频道同日整日取自同一份日版，按「日期 → 频道 → 开始时间」排列，合并结果经 XMLTV DTD 校验；周期内缺少日版时照常生成，并在 `manifest.json` 的 `missingDays` 标注。日版过期后，节目单仍可从周 / 月 / 年版的 `e-*.xml.gz` 取得。

周 / 月版另附 `server-data-<起>-<止>.tar.gz`（内部布局）：把周期内各日版的 `server-data-<yyyymmdd>.tar.gz` 原样并入一个归档，顶层目录各为 `<D>/`。解压到同一父目录后 `CNEPG_BUNDLE_DIRS` 指向父目录，服务端即可逐日发现并入库，用于冷启动与迁移。

### `a` 分支与 jsDelivr

`a` 分支由采集器每次运行后以单提交强制推送，只存放对外布局的数据文件；经 jsDelivr 访问的地址为 `https://cdn.jsdelivr.net/gh/dolacmeo/cnepg@a/<路径>`。jsDelivr 缓存约 12 小时，单文件上限 20 MB。

| 路径 | 内容 |
|---|---|
| `e.xml.gz` · `e.xml` | 当天（D）完整节目单，XMLTV（gzip / 未压缩） |
| `e-1.xml.gz` | 前一天（D-1）节目单 |
| `p-<gb>.xml.gz` | 按省（市）子集，`<gb>` 为行政区划代码，如 `p-110000.xml.gz`（北京）；只在 `a` 分支，不进 Release |
| `a.json` | 频道清单：窗口、各频道可用日期与覆盖率 |
| `s.json` | 搜索索引：全部频道的名称、别名、拼音首字母 |
| `c/<id>.json` | 频道详情（名称、别名、层级、可用日期与每日档数），`<id>` 为频道 id，如 `ahjjgb.cn` |
| `d/<date>/<id>.json` | 单频道单日节目单，字段见 [docs/data-contract.md](docs/data-contract.md) |
| `coverage.json` · `manifest.json` · `corrections.json` · `checksums.json` | 覆盖率 · 元数据（D、窗口、来源）· 修正记录 · 分支文件校验和 |

内部布局（`dist/bundle/<D>/`：`guide-d0.xml.gz`、`site/ch`、`site/d` 等）是服务端读取的格式，随日版 Release 以 `server-data-<yyyymmdd>.tar.gz` 发布；`site/d` 除窗口 D-1 与 D 外还带 D+1 … D+6 的未来日分片（E-10，`manifest.futureDays` 列出日期，不进归档窗口与 coverage）。周 / 月版另以 `server-data-<起>-<止>.tar.gz` 提供多日的内部布局（各日版原样并入）。推送 `a` 分支时由 `scripts/publish_bundle_branch.py` 转换成上表的对外布局。

## 独立运行程序包

每个日版 Release（`d<yyyymmdd>`）与 `latest` 都附带可单独运行的程序包，不依赖 Docker，也不依赖采集器：

| 资产 | 内容 |
|---|---|
| `cnepg-server-<os>-<arch>.zip` | Rust 服务端二进制（`linux-x86_64` 静态链接 musl、`windows-x86_64`、`macos-aarch64`）+ `RUN.txt`。`release-bin.yml` 在 main 上 `server/**`、`rules/**` 变化时构建并保存 90 天；`archive.yml` 归档时取最近一次构建的产物，没有时在归档任务内构建 Linux 版 |
| `rules.zip` | 仓库 `rules/` 目录：源登记 `sources/*.yaml`、抓取规则 `rules/*.yaml`、JSON Schema、映射表 `*.tsv`。服务端不读取它，供采集器与人工核对使用 |
| `server-data-<yyyymmdd>.tar.gz` | 内部布局数据，顶层目录 `<D>/`（`site/index.json`、`site/ch`、`site/d`、`guide-*.xml.gz`、`manifest.json`、`checksums.json`），与 `dist/bundle/<D>/` 同构；服务端接入时按 `checksums.json` 校验 |

```bash
# 1. 从同一个 Release 下载三个资产并解压（Linux/macOS 示例；Windows 用 cnepg-server.exe）
unzip cnepg-server-linux-x86_64.zip && tar xzf server-data-<yyyymmdd>.tar.gz     # 得到 <D>/ 目录
# 2. CNEPG_BUNDLE_DIRS 指向解压出的内部布局目录（多个日版解压到同一父目录时，也可直接指向父目录）
CNEPG_BUNDLE_DIRS=./<D> CNEPG_DATA_DIR=./data ./cnepg-server        # Windows 下多个目录用 ; 分隔
# 3. 启动时接入一轮，之后每 CNEPG_REFRESH_SECS 重新扫描
curl -s http://127.0.0.1:8080/v1/health        # 200 即就绪；接口文档 /openapi.json，MCP 在 /mcp
```

没有程序包时可从源码构建（`cargo build --release`，见 [server/README.md](server/README.md)）。

周 / 月版 Release 另附 `server-data-<起>-<止>.tar.gz`（多日内部布局，顶层目录各为 `<D>/`）：把它解压到同一父目录，`CNEPG_BUNDLE_DIRS` 指向该父目录即可一次载入历史（服务端按目录逐日发现 bundle）。

## 接口与 MCP

REST 前缀 `/v1`，JSON 字段与数据契约一致，时间 ISO 8601 带 `+08:00`，错误为 RFC 9457 问题格式；全部 `/v1/*` 响应带 `ETag` / `Cache-Control`。

| 端点 | 作用 |
|---|---|
| `GET /v1/health` | 健康检查与数据版本 |
| `GET /v1/channels` · `GET /v1/channels/{id}` | 频道列表（按 mediaType / level / gb / hasProgrammes 筛选，cursor 分页）· 频道详情 |
| `GET /v1/channels/{id}/programs?date=` | 单频道单日节目单 |
| `GET /v1/now-next` · `GET /v1/search?q=` | 全库正在播出 / 下一档 · 名称 / 别名 / 台号 / 拼音首字母检索 |
| `GET /v1/sources` · `GET /v1/coverage` | 源登记与各源覆盖、最近成败（含 `tier` / `license`）· 覆盖率（含 `faces.sourceTier` / `sourceLicense`） |
| `GET /v1/xmltv?date=&gb=` · `GET /v1/bundles` | XMLTV 导出（可 gzip）· 已入库 bundle 与校验结果 |
| `GET /openapi.json` · `GET /openapi.yaml` · `POST /mcp` | OpenAPI 3.1 文档 · MCP（Streamable HTTP，无状态） |

MCP 工具与 REST 一一对应，共 6 个：`search_channels`、`get_channel`、`get_programmes`、`get_now_next`、`list_sources`、`get_coverage`。参数、返回结构、错误码与客户端配置见 [docs/mcp.md](docs/mcp.md)。

## 镜像

`ghcr.io/dolacmeo/cnepg-server` 与 `ghcr.io/dolacmeo/cnepg-collector` 由 `.github/workflows/images.yml` 在 main 变化时构建发布，平台 `linux/amd64` 与 `linux/arm64`；标签为 `latest`（main 最新）、`yyyymmdd`（构建日）与 7 位提交短哈希。配置仓库 Secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` 后同时推送到 Docker Hub。详见 [server/README.md](server/README.md) 与 [collector/README.md](collector/README.md)。

## 目录

| 路径 | 说明 |
|---|---|
| `collector/` | 采集器：`cli.py` 一条命令跑完 fetch → merge → quality → bundle → corrections → publish；`paths.py` 集中定义路径；`Dockerfile`；离线单测 |
| `server/` | Rust 服务端：`src/`（api、mcp、store、ingest、cache 等）、`openapi.yaml` / `openapi.json`、`Dockerfile`、`docker-compose.yml`、集成测试 `tests/`；同 crate 的 `cnepg_server` 库可进程内嵌入（见 [server/README.md](server/README.md) §10） |
| `rules/` | 源与规则（纯数据）：源登记 `sources/<feed>.yaml`、抓取规则 `rules/<feed>.yaml`、JSON Schema `schema/`、映射表 `upstream-*.tsv`、频道对齐表 `cnrtv-channel-map.tsv`；可用 `CNEPG_RULES_DIR` 改根目录 |
| `scripts/` | Python 规则引擎与管线（采集器的实现）：`run_pipeline.py`、`exec_rules.py`、`build_unified.py`、`check_quality.py`、`build_bundle.py`、`apply_corrections.py`、`publish_bundle_branch.py`、`archive_release.py`、`release_tags.py`、`build_period_release.py`、`daily_run.py`、`adapters/` |
| `epg/` | 运行配置：窗口契约 `window.json`（含分发面的 `publishableTiers`）、运行参数 `ops.json`；按省覆盖账目与未覆盖清单 |
| `docs/` | 架构、管线、数据契约、来源策略、MCP、采集设计、资源额度 |
| `data/` | 规则源原始抓取 `raw/<feed>/`、同档冲突台账 `conflicts/`、源间对拍 `crosscheck/`；源探测输出 `probe/` 只在本机保留，不入库 |
| `dist/` `site/` `tmp/` `logs/` | 生成物与缓存（不入库）：`dist/bundle/<D>/` 归档单元、运行摘要 `tmp/collector/`、运行日志 |
| `requirements.txt` | 可选 Python 依赖（pyyaml / jsonschema / lxml / pypinyin / boto3）；脚本只用标准库，缺失时自动降级 |

## 数据来源与许可

每个源在 `rules/sources/<feed>.yaml` 登记，`channel_tier` 分为官方 `official`、商业 `commercial`、社区 `community` 三层，`license` 记录许可或版权备注。收集面不设门槛；分发面按 `epg/window.json` 的 `publishableTiers` 决定，当前公开归档包含全部已收集的源。每源的 `license` 原文随 bundle 的 `coverage.json.faces.sourceLicense` 下发，经 `GET /v1/sources` 与 `GET /v1/coverage` 暴露，消费方按需过滤。

- 商业源与未声明许可的社区源，其节目单版权归原权利人，见 [DISCLAIMER.md](DISCLAIMER.md)。
- 红线：不含任何直播源、播放地址、m3u、鉴权参数，`scripts/scan_redline.py` 在 CI 中扫描；不插值、不补造节目，由次优先源补位的档逐档标 `padded`。
- 代码 MIT（[LICENSE](LICENSE)）；频道名录整理数据来自 cnrtinfos，CC BY 4.0；本仓库整理数据 CC BY 4.0；节目单正文与台标版权归原权利人，收到通知即删除（[DISCLAIMER.md](DISCLAIMER.md)）。

来源分级与采信规则见 [docs/sources.md](docs/sources.md)。

## 文档

| 主题 | 文档 |
|---|---|
| 架构与取舍 | [docs/architecture.md](docs/architecture.md) |
| 采集管线与调度 | [docs/pipeline.md](docs/pipeline.md) · [collector/README.md](collector/README.md) |
| 数据契约 | [docs/data-contract.md](docs/data-contract.md) |
| 来源策略与新增源 | [docs/sources.md](docs/sources.md) |
| 接口与部署 | [server/README.md](server/README.md) · [docs/mcp.md](docs/mcp.md) |
| 音乐与影视元数据采集 | [docs/scraping.md](docs/scraping.md) |
| 资源额度 | [docs/ops/resources.md](docs/ops/resources.md) |
| 待办 | [TODO.md](TODO.md) |

## 关联项目

- [cnrtinfos](https://github.com/dolacmeo/cnrtinfos) —— 频道 / ID / 台标 / 频率名录的数据锚点（`dist/cnrtinfos.json`，CC BY 4.0）。节目单的采集、归档与接口都在本仓库。
  自 20261206 起它把产物按日期标签发布到 jsDelivr（`https://cdn.jsdelivr.net/gh/dolacmeo/cnrtinfos@20261206/min/`），
  本仓库的锚点取用见 [collector/anchor.py](collector/anchor.py)：本地检出优先，缺失时按 `CNRTINFOS_REF` 从 CDN 回落；
  频道数据里的 `logoCdn` 就是该标签下 `images/channels/x256/<台号>.webp` 的绝对地址。
