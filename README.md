# CNEPG · 中国广播电视 EPG：可部署服务端 + 自动化采集

**状态：v2 执行中（2026-12-05）** —— 规划见 [docs/goals-plan.md](docs/goals-plan.md)（v2），清单见 [TODO.md](TODO.md)；采集基线（2026-12-05，TODO.md C-03）：16 个源、1,368 频道 / 161,457 档，质量门 0 失败。

## 是什么

cnepg 以 [cnrtinfos](https://github.com/dolacmeo/cnrtinfos) 的频道名录为规范锚点，按 v2 规划分两条路线，二者只通过数据契约（[docs/data-contract.md](docs/data-contract.md)，v1.1）耦合。
**路线一 · 可部署服务端**：Rust 实现并打包为 Docker 镜像，内置 ingest、SQLite 存储与缓存，只消费路线二产出的归一化数据，对外提供 REST `/v1`、OpenAPI 3.1 文档与 MCP，不含源与规则。
**路线二 · 自动化采集与存储**：采集器按 `rules/` 中的源与规则抓取节目单，经合并、质量门打包为日版 bundle（窗口 D-1 + D），由 GitHub Actions 定时运行并归档到 GitHub Release。新增或替换一个源只改 YAML，不改代码。

## 架构

```
collector/cli.py（采集器）──读取──▶ rules/（源与规则即数据：sources/*.yaml · rules/*.yaml · schema）
        │
        ▼  fetch → merge → quality（A1–A9 硬断言）→ bundle → corrections → publish
dist/bundle/<D>/    manifest.json · coverage.json · checksums.json · guide-d*.xml.gz · site/（契约分片）
        │          .github/workflows/collect.yml 每日两轨 + 手动触发，用 Actions 内置 GITHUB_TOKEN 发布
        ▼
GitHub Release      最新 latest（固定地址）· 日版 d<yyyymmdd>（保留 7 个，附可运行程序包）· 周 w<周一> / 月 m<1 日> / 年 y<0101>· a 分支 → jsDelivr
        │
        ▼
server/ ingest      从本地目录 / 挂载卷 / 归档 URL 拉取 bundle，核对 checksums.json 后入库
        │
        ▼
store（SQLite）+ cache（LRU、ETag）──▶ REST /v1（OpenAPI 3.1）· MCP /mcp（6 个工具）
```

## 快速开始

**服务端（路线一，Docker）** —— compose 把 `../dist/bundle` 只读挂载为 `/bundles`，需先有采集器产出的 `dist/bundle/<D>/`，或改用 `CNEPG_BUNDLE_URLS` 指向归档包。

```bash
docker build -t cnepg-server:local server/                   # 多阶段构建；本机实测镜像 36.9 MB（2026-12-05，server/README.md §6）
docker compose -f server/docker-compose.yml up -d --build   # 数据卷 cnepg-data → /data；监听 127.0.0.1:8080
curl -s http://127.0.0.1:8080/v1/health                      # 返回 200 即就绪；接口文档在 /openapi.json
```

**采集器（路线二，Docker）** —— 锚点仓库 cnrtinfos 需一并检出，只读挂载到 `/cnrtinfos`。

```bash
docker build -t cnepg-collector:local collector/             # python:3.12-slim + chromium（playwright）
docker run --rm -v /path/to/cnepg:/work -v /path/to/cnrtinfos:/cnrtinfos:ro -v cnepg-cache:/cache -v cnepg-out:/out cnepg-collector:local --skip-fetch --skip-publish   # 离线试跑：只用已有产物出片
docker run --rm -v /path/to/cnepg:/work -v /path/to/cnrtinfos:/cnrtinfos:ro -v cnepg-cache:/cache -v cnepg-out:/out -e GITHUB_TOKEN -e CNEPG_REPO=dolacmeo/cnepg cnepg-collector:local --prune   # 正式采集并发布 Release
```

Linux / CI 上建议加 `--user "$(id -u):$(id -g)" -e HOME=/tmp`；全部参数、退出码（0 成功，2–7 为各类失败）与本机构建记录见 [collector/README.md](collector/README.md)。
GitHub Actions 的 `collect.yml` 定时 UTC 19:30 / 03:30（北京 03:30 / 11:30），发布用内置 `GITHUB_TOKEN`，不需要另配凭据。

## 目录

| 路径 | 说明 |
|---|---|
| `collector/` | 路线二采集器：`cli.py` 一条命令跑完 fetch → merge → quality → bundle → corrections → publish；`paths.py` 集中定义路径；`Dockerfile`；离线单测 |
| `server/` | 路线一 Rust 服务端：`src/`（api、mcp、store、ingest、cache 等）、`openapi.yaml` / `openapi.json`、`Dockerfile`、`docker-compose.yml`、集成测试 `tests/` |
| `rules/` | 源与规则（纯数据）：源登记 `sources/<feed>.yaml`、规则 `rules/<feed>.yaml`、JSON Schema `schema/`、上游映射表 `upstream-*.tsv`、频道对齐表 `cnrtv-channel-map.tsv`；根目录可用 `CNEPG_RULES_DIR` 改 |
| `scripts/` | Python 规则引擎与管线（采集器的实现）：`run_pipeline.py`、`exec_rules.py`、`build_unified.py`、`check_quality.py`、`build_bundle.py`、`apply_corrections.py`、`archive_release.py`（日版 / latest）、`release_tags.py` + `build_period_release.py`（周 / 月 / 年版）、`daily_run.py`、`adapters/` |
| `epg/` | 运行配置：窗口契约 `window.json`（含分发面的 `publishableTiers`）、运行参数 `ops.json`；另存 2026-12-04 的历史覆盖账目 |
| `docs/` | 规划、契约、接口与管线文档，接入报告，免费资源台账（见下文文档索引） |
| `data/` | 探测证据 `probe/<日期>/`、规则源原始抓取 `raw/<feed>/`、同档冲突台账 `conflicts/`、源间对拍 `crosscheck/` |
| `dist/` `site/` `tmp/` `logs/` | 生成物与缓存（不入库）：`dist/bundle/<D>/` 归档单元、`dist/collection/<D>/` 仅收集面分片、运行摘要 `tmp/collector/`、运行日志 |

## 接口与 MCP

REST 前缀 `/v1`，JSON 字段与数据契约一致，时间 ISO 8601 带 `+08:00`，错误为 RFC 9457 问题格式；全部 `/v1/*` 响应带 `ETag` / `Cache-Control`。

| 端点 | 作用 |
|---|---|
| `GET /v1/health` | 健康检查与数据版本 |
| `GET /v1/channels` · `GET /v1/channels/{id}` | 频道列表（按 mediaType / level / gb / hasProgrammes 筛选，cursor 分页）· 频道详情 |
| `GET /v1/channels/{id}/programs?date=` | 单频道单日节目单 |
| `GET /v1/now-next` · `GET /v1/search?q=` | 全库正在播出 / 下一档 · 名称 / 别名 / 台号 / 拼音首字母检索 |
| `GET /v1/sources` · `GET /v1/coverage` | 源登记与各源覆盖、最近成败 · 覆盖率 |
| `GET /v1/xmltv?date=&gb=` · `GET /v1/bundles` | XMLTV 导出（可 gzip）· 已入库 bundle 与校验结果 |
| `GET /openapi.json` · `GET /openapi.yaml` · `POST /mcp` | OpenAPI 3.1 文档 · MCP（Streamable HTTP，无状态） |

MCP 工具与 REST 一一对应，共 6 个：`search_channels`、`get_channel`、`get_programmes`、`get_now_next`、`list_sources`、`get_coverage`。
参数、返回结构、错误码与客户端配置见 [docs/mcp.md](docs/mcp.md)；环境变量、Swagger UI 导入与缓存约定见 [server/README.md](server/README.md)。

## 获取数据

路线二的产物每日由本机抓取后推送到 `a` 分支（对外布局），再由 `.github/workflows/archive.yml` 归档到 GitHub Release（日版与最新）；周 / 月 / 年版由 `release-weekly.yml`、`release-monthly.yml`、`release-yearly.yml` 定时从日版合并生成。分发只用 **GitHub Release + jsDelivr**（不做 Pages、不做 R2）。XMLTV 均经 [XMLTV 官方 DTD](https://github.com/XMLTV/xmltv/blob/master/xmltv.dtd) 校验后才发布；每个 Release 都带 `checksums.json`（除它本身外每个资产的 sha256），分支文件则与分支上的 `checksums.json` 核对。

| 类型 | 标签（日期 yyyymmdd） | 覆盖范围 | 保留期 | 资产 |
|---|---|---|---|---|
| 最新 | `latest`（名称「最新节目单」） | 当天（D） | 长期，每天覆盖同名资产、地址不变 | `e.xml.gz`（gzip，约 0.4 MB）、`e.xml`（约 4 MB）、`a.json` + 当日的 `server-data-<yyyymmdd>.tar.gz` 与程序包 |
| 日 | `d<yyyymmdd>` | 当日（窗口 D-1 + D） | 最近 7 个 | `e.xml.gz`（当日）、`e.xml`、`e-1.xml.gz`（前一日）、`coverage.json`、`manifest.json`、`checksums.json`、`corrections.json`、`site-<yyyymmdd>.tar.gz`（对外布局：`c/`、`d/`、`a.json`、`s.json`）、`server-data-<yyyymmdd>.tar.gz`（内部布局）、`cnepg-server-<os>-<arch>.zip`、`rules.zip` |
| 周 | `w<yyyymmdd>`，日期 = 该周周一 | 周一至周日 | 最近 4 个 | `e-<起>-<止>.xml.gz`、`s-<起>-<止>.tar.gz`、`coverage.json`、`manifest.json`、`checksums.json` |
| 月 | `m<yyyymmdd>`，日期 = 当月 1 日 | 1 日至月末 | 最近 12 个 | 同周版 |
| 年 | `y<yyyymmdd>`，日期 = 当年 1 月 1 日 | 1 月 1 日至 12 月 31 日 | 长期 | `e-<起>-<止>.xml.gz`、`index.json`（该年 12 个月版 Release 的标签、资产名与 sha256）、`checksums.json`；不打包全年明细 |

下载地址 `https://github.com/dolacmeo/cnepg/releases/download/<标签>/<资产>`；固定地址 `releases/latest/download/e.xml.gz`、`…/e.xml`、`…/a.json`。周 / 月 / 年版由 `scripts/build_period_release.py` 合并：每个日期取覆盖它的最新日版（优先 `d<次日>`），同频道同日整日取自同一份日版（以后发布的为准），按「日期 → 频道 → 开始时间」排列，合并结果经 XMLTV DTD 校验；`s-*.tar.gz` 的 `c/`、`a.json`、`s.json` 取最新日，`d/<date>/` 按日期去重。周期内缺日版时照常生成，并在 `manifest.json` 的 `missingDays` 标注。日版过期后，节目单仍可从周 / 月 / 年版的 `e-*.xml.gz` 取得，单日节目从 `s-*.tar.gz` 的 `d/<date>/` 取得。按省文件 `p-<gb>.xml.gz` 只在 `a` 分支上，不进 Release。改名前的旧标签 `bundle-<D>`、`archive-<YYYY-MM>` 在下一次归档时自动改名为 `d<yyyymmdd>`、`m<yyyymm01>`。
| jsDelivr（`a` 分支文件） | `https://cdn.jsdelivr.net/gh/dolacmeo/cnepg@a/<路径>`，如 `e.xml.gz`、`a.json`、`c/ahjjgb.cn.json` | 缓存延迟约 12 小时；单文件上限 20 MB（`e.xml` 约 4 MB、`a.json` 约 0.45 MB，均在限内） |

`a` 分支为单提交强制推送，路径规则：

| 路径 | 内容 |
|---|---|
| `e.xml.gz` · `e.xml` | 当天（D）完整节目单，XMLTV（gzip / 未压缩） |
| `e-1.xml.gz` | 前一天（D-1）节目单，XMLTV |
| `p-<gb>.xml.gz` | 按省（市）子集，`<gb>` 为行政区划代码，如 `p-110000.xml.gz`（北京）、`p-130100.xml.gz`（石家庄） |
| `a.json` | 频道清单：窗口、各频道可用日期与覆盖率（原内部 `site/index.json`） |
| `s.json` | 搜索索引：全部频道档期汇总（原内部 `site/all.json`） |
| `c/<id>.json` | 频道详情（名称、别名、层级、可用日期与每日档数），`<id>` 为频道 id，如 `ahjjgb.cn` |
| `d/<date>/<id>.json` | 单频道单日节目单，字段见 [docs/data-contract.md](docs/data-contract.md) |
| `coverage.json` · `manifest.json` · `corrections.json` · `checksums.json` | 覆盖率 · 元数据（D、窗口、来源）· 修正记录 · 分支文件校验和 |

内部布局（`dist/bundle/<D>/`：`guide-d0.xml.gz`、`site/ch`、`site/d/` 等）是服务端读取的格式，随日版 Release 以 `server-data-<yyyymmdd>.tar.gz` 发布（见下节）；`scripts/publish_bundle_branch.py` 推送 `a` 分支时才转换成上表的对外布局。

## 独立运行程序包

每个日版 Release（`d<yyyymmdd>`）与 `latest` 都附带可单独运行的程序包，不依赖 Docker，也不依赖本仓库的采集器：

| 资产 | 内容 |
|---|---|
| `cnepg-server-<os>-<arch>.zip` | Rust 服务端二进制（`linux-x86_64` 静态链接 musl、`windows-x86_64`、`macos-aarch64`）+ `RUN.txt`。`.github/workflows/release-bin.yml` 在 main 上 `server/**`、`rules/**` 变化时构建并保存 90 天；`archive.yml` 归档时取最近一次成功构建的产物，没有时在归档任务内构建 Linux 版 |
| `rules.zip` | 仓库 `rules/` 目录：数据源登记 `sources/*.yaml`、抓取规则 `rules/*.yaml`、JSON Schema、上游映射表 `*.tsv`（服务端不读取它；供采集器与人工核对） |
| `server-data-<yyyymmdd>.tar.gz` | 内部布局数据，顶层目录 `<D>/`（`site/index.json`、`site/ch`、`site/d`、`guide-*.xml.gz`、`manifest.json`、`checksums.json`），与 `dist/bundle/<D>/` 同构；服务端 ingest 时按 `checksums.json` 校验 |

```bash
# 1. 从同一个 Release 下载三个资产并解压（Linux/macOS 示例；Windows 用 cnepg-server.exe）
unzip cnepg-server-linux-x86_64.zip && tar xzf server-data-20261205.tar.gz     # 得到 2026-12-05/ 目录
# 2. CNEPG_BUNDLE_DIRS 指向解压出的内部布局目录（多个日版解压到同一父目录时，也可直接指向父目录）
CNEPG_BUNDLE_DIRS=./2026-12-05 CNEPG_DATA_DIR=./data ./cnepg-server            # Windows 下多个目录用 ; 分隔
# 3. 启动时 ingest 一轮，之后每 CNEPG_REFRESH_SECS 重新扫描
curl -s http://127.0.0.1:8080/v1/health        # 200 即就绪；接口文档 /openapi.json，MCP 在 /mcp
```

`release-bin` 首次成功运行之前，日版 Release 只有数据资产与 `rules.zip`，此时可从源码 `cargo build --release`（[server/README.md](server/README.md) §2）。监听地址、远端 bundle URL、缓存 TTL、备份等全部环境变量见 [server/README.md](server/README.md)。

## 数据来源与许可

每个源在 `rules/sources/<feed>.yaml` 登记，`channel_tier` 分三层。收集面不设门槛，分发面按层级决定（D-02；`epg/window.json` 的 `publishableTiers` = `official` + `community-authorized`）。

| 层级 | 代表源 | 分发面 |
|---|---|---|
| 官方 `official` | 央视网 `cntv-zh`、央广网 `cnr-cn`、苏州广电 `csztv-cn`；广东 `gdtv-cn`、河北 `hebtv-cn`（渲染型）、山西 `sxrtv-cn`；港澳台 `rthk-hk` / `tvb-hk` / `mytvsuper-hk` / `pts-tw` / `cts-tw` | 进公开归档 |
| 商业 `commercial` | 电视猫 `tvmao-zh`、喜马拉雅 `ximalaya-radio`、搜视 `tvsou-zh` | 只进收集面 |
| 社区 `community` | 电台之家 `cnrtv-cn`、`kuke31-xmltv`、`ccsh-iptv-xmltv`、`laozhang-xmltv` 等 | 只进收集面（获授权的社区源可进公开面，目前没有） |

- **现状**：公开归档包含全部已收集的源（2026-12-05 用户决定），公开面 1,362 个频道；商业源与未声明许可的社区源（电视猫、电台之家、喜马拉雅、kuke31）节目单版权归原权利人，见 DISCLAIMER。
- **红线**：不含任何直播源、播放地址、m3u、鉴权参数，`scripts/scan_redline.py` 在 CI 中扫描；不插值、不补造节目，由次优先源补位的档逐档标 `padded`。
- **许可**：代码 MIT（[LICENSE](LICENSE)）；频道名录整理数据来自 cnrtinfos，CC BY 4.0；本仓库整理数据 CC BY 4.0；节目单正文与台标版权归原权利人，收到通知即删除（[DISCLAIMER.md](DISCLAIMER.md)）。

## 文档索引

| 主题 | 文档 |
|---|---|
| 规划与清单 | [docs/goals-plan.md](docs/goals-plan.md)（v2：两条路线、取舍、执行顺序）· [TODO.md](TODO.md) |
| 数据契约 | [docs/data-contract.md](docs/data-contract.md)（v1.1：`cnepg/programmes/v1` / `channel/v1` / `search/v1` / `bundle/v1`） |
| 接口与部署 | [server/README.md](server/README.md)（REST、OpenAPI、环境变量、Docker）· [docs/mcp.md](docs/mcp.md) |
| 采集与管线 | [collector/README.md](collector/README.md)（采集器、镜像、Actions）· [docs/pipeline.md](docs/pipeline.md)（11 步管线、质量基线） |
| 来源 | [docs/sources.md](docs/sources.md)（源策略）· [docs/source-inventory.md](docs/source-inventory.md)（源实测清单）· [COV-01/04 接入报告](docs/20261205-COV-01-04-接入报告.md) · [COV-06 县级台接入报告](docs/20261205-COV-06-县级台-接入报告.md) |
| 运维与声明 | [docs/ops/free-tier.md](docs/ops/free-tier.md)（免费资源台账）· [DISCLAIMER.md](DISCLAIMER.md) |
| v1 时期存档 | `docs/plan.md`、`execution-plan.md`、`epg-sources-plan.md`、`architecture.md`、`roadmap.md`、`scrape-plan.md` 等——已被 v2 取代，仅作历史参考 |

## 关联项目

- [cnrtinfos](https://github.com/dolacmeo/cnrtinfos) —— 频道 / ID / 台标 / 频率名录的数据锚点（`dist/cnrtinfos.json`，2,124 个登记频道，2026-12-05 实测见 server/README.md §3；CC BY 4.0）。锚点仓库已移除 EPG 域，节目单的采集、归档与接口都在本仓库。
