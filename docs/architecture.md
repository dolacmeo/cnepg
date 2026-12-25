# 架构

本文描述 cnepg 的现行设计：两条路线及其边界、数据流、源与规则的组织方式、服务端的组成，以及明确不做的事。操作层面的细节见 [pipeline.md](pipeline.md)、[collector/README.md](../collector/README.md) 与 [server/README.md](../server/README.md)。

> **2026-12-25 起定时采集与公开分发已停用**：每日计划任务、`a` 分支、GitHub Release 归档与周月年打包均已移除；
> 第 2、5 节里带「发布 / 分发 / Release」的说明仅作历史存档。采集器与服务端代码保留，可本地手工运行。

## 1. 两条路线与职责边界

| | 路线一：可部署服务端 | 路线二：采集与归档（公开分发已停用） |
|---|---|---|
| 形态 | Rust crate：二进制打包为 Docker 镜像与三平台可运行程序包；库 `cnepg_server` 也可进程内嵌入（MCP 为可选 feature） | 命令行采集器 + Docker 镜像 |
| 职责 | 接入、存储、缓存、长期备份；REST 接口、OpenAPI 文档与 MCP | 按源与规则抓取、合并、质检、打包为本地 bundle（不再公开分发） |
| 数据关系 | **只消费**归一化后的节目单数据（bundle），不直接抓源 | 产出 `cnepg/programmes/v1` 等契约分片与 bundle |
| 源与规则 | 不含。源与规则是数据，不进服务端 | 源登记 `rules/sources/<feed>.yaml` 与抓取规则 `rules/rules/<feed>.yaml`；新增或替换一个源只改 YAML |

两条路线只通过数据契约（[data-contract.md](data-contract.md)）耦合：采集器产出 bundle，服务端读取 bundle。服务端因此可以在没有采集器的机器上独立运行（从 Release 下载归档包即可）。

仓库布局：

```
cnepg/
  collector/            采集器：cli.py（fetch → merge → quality → bundle → corrections → publish）、paths.py、Dockerfile
  server/               服务端（cargo workspace 成员）：src/{api,mcp,store,ingest,cache}（`mcp` 为可选 feature）、openapi.yaml、Dockerfile、docker-compose.yml、tests/
  rules/                源与规则（纯数据）：sources/、rules/、schema/、upstream-*.tsv、cnrtv-channel-map.tsv
  scripts/              Python 规则引擎与管线（采集器的实现）、探测与对拍脚本
  epg/                  运行配置：window.json（窗口与分发面）、ops.json（缓存、代理等运行参数）
  .github/workflows/    images.yml、ci.yml（EPG 归档 / 周期发布 / collect 已移除）
  docs/                 本文档及其余说明
```

## 2. 数据流

```
rules/（源登记 · 抓取规则 · Schema · 映射表）
        │
        ▼
采集器  fetch ──▶ merge ──▶ quality ──▶ bundle ──▶ corrections ──▶ publish
         规则源 data/raw/<feed>/<D>.json      dist/bundle/<D>/（内部布局）      推送 a 分支（对外布局）
         适配器源 tmp/*.json                   质量门 A1–A9                       │
                                                                               ▼
（已移除）本机计划任务 daily_run.py ──▶ publish_bundle_branch.py ──▶ a 分支 ──▶ jsDelivr
                                                                               │ push
                                                                               ▼
                                                               （已移除）archive.yml ──▶ GitHub Release（latest · d · w · m · y）
                                                                               │
服务端  ingest ◀── 本地目录 / 挂载卷 / 归档包 URL ─────────────────────────────┘
        │ 核对 checksums.json 后入库
        ▼
store（SQLite）+ cache（LRU、ETag）──▶ REST /v1 · OpenAPI · MCP /mcp
```

抓取与出片原在本机进行（部分上游只有国内网络可达），GitHub Actions 只负责归档；这条自动链路已于 2026-12-25 停用，现在只保留手工运行。

数据流图中的 `publish`、`a` 分支、`archive.yml` 与 Release 环节均已移除；`fetch → merge → quality → bundle → corrections` 仍可手工执行。

与本图相关的三处补充：① `build_unified.py` 出片后会跑 `build_search_index.py` 生成 `site/all.json`，搜索索引随 bundle 与 `a` 分支的 `s.json` 分发；② 根 `site/` 与 bundle 内的 `site/` 用 `scripts/site_common.py` 拼装同一套契约字段（见 [data-contract.md](data-contract.md) §2）；③ 服务端既可以起进程，也可以把 `cnepg_server` 当库嵌入（`build_context` → `ingest::ingest_all` → `store` / `build_router`，见 [server/README.md](../server/README.md) §10）。

## 3. 源与规则解耦

`rules/` 是纯数据目录，采集器按它取数，服务端不读取它：

| 路径 | 内容 |
|---|---|
| `sources/<feed>.yaml` | 源登记：`feed_id`、`name`、`channel_tier`（official / commercial / community）、`origin`、`adapter`、`url`、`days`、`coverage`、`priority`、`status`、`license`、`probe`、`note`、`runtime`（`cors`、`render`、`throttleMs` 等）。契约见 `schema/source.schema.json` |
| `sources.tsv` | 由全部源登记 YAML 反向生成的平面表（`scripts/gen_sources_tsv.py`），勿手改 |
| `rules/<feed>.yaml` | 抓取规则：`mapping`（频道映射）、`requests`（请求计划）、`parse`（json-path / xmltv / html-regex 三类取数）、`time`（时间解析与归一）、`fields`（字段映射）、`merge`（优先级、是否可分发、是否只补位）、`runtime`（缓存、限流、重试、熔断）。契约见 `schema/rule.schema.json` |
| `upstream-<feed>-channels.tsv` | 上游频道键 → 规范频道 id 的映射表 |
| `cnrtv-channel-map.tsv` | 电台之家频道对齐表，由 `scripts/align_channels.py` 按 cnrtinfos 规范生成 |
| `diff-whitelist.yaml` | 规则路径与适配器路径对拍时可解释差异的白名单 |

### 频道名录锚点（cnrtinfos）

频道 / ID / 台标 / 频率名录来自 [cnrtinfos](https://github.com/dolacmeo/cnrtinfos)（CC BY 4.0），取用集中在
[collector/anchor.py](../collector/anchor.py)：

| 来源 | 条件 | 说明 |
|---|---|---|
| 本地检出 | `CNRTINFOS_PATH` 指向的目录存在 `dist/cnrtinfos.json` | 默认 `../cnrtinfos`；离线、可审计，采集与构建的首选 |
| jsDelivr 产物 | 本地缺失且 `CNRTINFOS_CDN` 非空 | `<cdn>@<CNRTINFOS_REF>/min/`，缓存到 `tmp/cnrtinfos/<ref>/`（带 TTL 与 `meta.json`） |

地址一律用**不可变标签**拼（默认 `CNRTINFOS_REF=20261225`，2026-12-25 版），不读产物里的 `version.json.base`——那份文件在标签上
仍写着 `@latest`，照它拼会随发布漂移。频道数据因此同时带 `logo`（站点内相对路径，本地已镜像时才有）与
`logoCdn`（该标签下 `images/channels/x256/<台号>.webp` 的绝对地址），消费方优先用后者。

规则由 `scripts/exec_rules.py` 执行：负责缓存、限流、重试、熔断、UA、渲染（`runtime.render: true` 时用 Playwright）与落盘，取数与解析按规则文件进行；规则无法表达的源（Nuxt payload、XHR、签名等）在 `adapter` 字段填 Python handler 模块名，由 `scripts/adapters/<name>.py` 处理。规则根目录可用 `CNEPG_RULES_DIR` 改，`collector/paths.py` 是唯一的定义处。

### 新增或替换一个源

1. 新建 `rules/sources/<feed>.yaml`（按 `source.schema.json`），`status` 先填 `candidate`；运行 `python scripts/gen_sources_tsv.py` 校验并重新生成 `rules/sources.tsv`。
2. 新建 `rules/rules/<feed>.yaml`（按 `rule.schema.json`）：写频道 `mapping`（通常是 `manual` + 新建的 `rules/upstream-<feed>-channels.tsv`）、`requests`、`parse`、`time`、`fields`、`merge`（`priority`、`publishable`）与 `runtime`。需要时在 `rules/upstream-<feed>-channels.tsv` 登记上游键到规范频道 id 的映射。
3. 运行 `python scripts/exec_rules.py --check` 校验规则，`--feed <feed> --dry-run` 查看请求计划，再 `--feed <feed>` 取数到 `data/raw/<feed>/<D>.json`。
4. 规则无法表达时，写 `scripts/adapters/<adapter>.py`（暴露 `run(ctx)`），规则里 `adapter` 填该模块名。
5. 把 `--feed <feed>` 加进 `scripts/run_pipeline.py` 的 `rules` 步骤；采集器的 fetch 阶段直接读取这份步骤表。
6. 验证：`python scripts/run_pipeline.py --only rules`，然后 `--only build` 与 `scripts/check_quality.py`；有同源适配器时用 `scripts/diff_rules_vs_adapters.py` 对拍。
7. 把 `status` 改为 `pilot`，源开始参与合并；分发面由 `merge.publishable` 与 `epg/window.json` 的 `faces.sourceTier` / `publishableTiers` 共同决定。

替换一个源同理：改源登记与规则的 `url` / `parse` 等字段，或换一个 `feed_id` 并调整 `merge.priority`。

## 4. 采集管线概览

采集器一条命令跑完六个阶段：**fetch**（规则源经 `exec_rules.py`，适配器源经各自脚本）→ **merge**（按档合并，主源优先、次优先源补位并标 `padded`，冲突记台账；`desc` / `category` / `rating` 等可选字段有则带上）→ **build**（出片 `site/`，随后 `build_search_index.py` 生成 `site/all.json`）→ **quality**（A1–A9 硬断言，任一失败即停止）→ **bundle**（`dist/bundle/<D>/`，窗口 D-1 + D，幂等）→ **corrections**（与前一日归档比对，追加修正版本，append-only）→ **publish**（归档与分发）。

合并的原则：不插值、不补造节目；同一起点多源标题不同时记入 `data/conflicts/<D>.tsv`，不静默择一。步骤表、产物布局、质量门断言与调度见 [pipeline.md](pipeline.md)。

## 5. 标签体系与保留策略（已停用，存档）

> 2026-12-25 起不再发布 Release；历史 Release 已删除。本节仅记录曾经的标签布局。

Release 标签由 `scripts/release_tags.py` 定义（脚本已移除），日期一律 `yyyymmdd`（Asia/Shanghai）：

| 类型 | 标签 | 标签日期 | 覆盖范围 | 保留 |
|---|---|---|---|---|
| 最新 | `latest` | — | 当天节目单 `e.xml.gz` / `e.xml` / `a.json` | 长期，每天覆盖同名资产 |
| 日 | `d<yyyymmdd>` | 当日 | 当日（窗口 D-1 + D） | 最近 7 个 |
| 周 | `w<yyyymmdd>` | 该周周一 | 周一至周日 | 最近 4 个 |
| 月 | `m<yyyymmdd>` | 当月 1 日 | 1 日至月末 | 最近 12 个 |
| 年 | `y<yyyymmdd>` | 当年 1 月 1 日 | 全年 | 长期 |

日版由 `scripts/archive_release.py` 在每次归档时生成；周 / 月 / 年版由 `scripts/build_period_release.py` 从周期内的日版合并。每次归档后按类型滚动清理（`--prune`），`latest` 与年版不删。改名前的旧标签 `bundle-<D>`、`archive-<YYYY-MM>` 在归档时自动改名为 `d<yyyymmdd>`、`m<yyyymm01>`。

日 / 周 / 月版都附带内部布局数据：日版是 `server-data-<yyyymmdd>.tar.gz`（顶层目录 `<D>/`），周 / 月版是 `server-data-<起>-<止>.tar.gz`（把周期内各日版的内部布局包原样并入，顶层目录各为 `<D>/`）。服务端把它解压到同一父目录后按目录逐日发现并入库，用于冷启动与迁移。

本地保留：`dist/bundle` 保留 30 天、`site/` 保留 7 天、`dist/collection` 保留 7 天（`epg/ops.json`）。

## 6. 分发方式

分发只用 **GitHub Release + jsDelivr**：

- **GitHub Release**：每个 Release 带 `checksums.json`（除它本身外每个资产的 sha256）。单文件上限 2 GB，流量不计费；发布用 Actions 自带的 `GITHUB_TOKEN`，不需要额外凭据。资产上传必须经 `uploads.github.com`，`api.github.com` 对资产上传返回 404。日版与 `latest` 附带内部布局包 `server-data-<yyyymmdd>.tar.gz` 与程序包；周 / 月版附带 `server-data-<起>-<止>.tar.gz`（多日内部布局）。
- **`a` 分支 + jsDelivr**：采集器把内部布局转换成对外布局（`e.xml.gz`、`e-1.xml.gz`、`p-<gb>.xml.gz`、`a.json`、`s.json`、`c/`、`d/`）后以单提交强制推送到 `a` 分支；访问地址 `https://cdn.jsdelivr.net/gh/dolacmeo/cnepg@a/<路径>`。jsDelivr 缓存约 12 小时，单文件上限 20 MB，因此分支上只放单日、按省与按频道的文件，完整多日节目单走 Release。
- **固定地址**：`releases/latest/download/e.xml.gz`、`releases/latest/download/e.xml`、`releases/latest/download/a.json` 与对应的 jsDelivr 地址始终指向最新一天。

路径与文件的含义见 [README.md](../README.md#获取数据)。

## 7. 服务端

服务端是一个 Rust crate（axum + tokio + rusqlite）：同 crate 提供库 `cnepg_server` 与二进制 `cnepg-server`，随镜像、程序包发布，接口文档由 utoipa 生成到 `/openapi.json`。

MCP 是可选 feature（默认开启）：`default-features = false` 时完全不编译 rmcp，`/mcp` 路由与 `cnepg_server::mcp` 一并消失，嵌入场景的依赖面随之变小（其余模块照旧）。进程内用法见 [server/README.md](../server/README.md) §10。

| 组件 | 职责 |
|---|---|
| 接入（ingest） | 启动时与定时（`CNEPG_REFRESH_SECS`）从本地目录（`CNEPG_BUNDLE_DIRS`）或远端归档包（`CNEPG_BUNDLE_URLS`）拉取 bundle，按 `checksums.json` 逐文件核对字节数与 sha256，全部通过才入库；同一 bundle 已入库则跳过，`--reingest` 清空后全量重做 |
| 存储（store） | SQLite 单文件 `cnepg.db`：`bundles`、`channels`、`channel_days`、`programmes`、`sources`（含 `tier` / `license` / `publishable`）、`coverage`、`meta` 表；迁移用 `PRAGMA user_version` + `schema_migrations`（只加列 / 加表） |
| 缓存（cache） | 进程内 LRU（moka），`/v1/now-next` 走短 TTL 的热通道，其余走冷通道；所有 `/v1/*` 响应带 `ETag` / `Cache-Control`，任何 bundle 入库后整体失效 |
| 长期备份 | 校验通过的 bundle 完整复制到 `<data_dir>/bundles/<D>/`（默认开启），append-only：目标已存在且校验和一致则跳过，不一致则拒绝覆盖；可按 `CNEPG_BACKUP_KEEP_DAYS` 清理 |
| REST | `/v1` 前缀的频道、节目单、now/next、搜索、来源、覆盖、XMLTV、bundle 接口；cursor 分页；错误为 RFC 9457 问题格式 |
| MCP | 同一进程内的 Streamable HTTP 端点 `/mcp`（`mcp` feature，默认开启），无状态；工具与 REST 一一对应 |

端点、环境变量与 Docker 用法见 [server/README.md](../server/README.md)，MCP 的参数、返回与错误模型见 [mcp.md](mcp.md)。

## 8. 设计取舍

| 项 | 决定 | 理由 |
|---|---|---|
| 采集器实现 | 复用 Python 规则引擎，封装为 CLI 与镜像 | 解析器与对拍工具完备；改为 Rust 实现是可选的后续工作 |
| 渲染型源 | 镜像内带 Chromium | 只有少数源需要浏览器渲染才能取得数据 |
| 抓取位置 | 本机抓取，Actions 只做归档 | 多数上游只有国内网络可达 |
| 归档位置 | GitHub Release | 免费、无需额外凭据；单文件 2 GB 足够 |
| 对外分发 | Release + `a` 分支经 jsDelivr | 固定地址可用，无需自建 CDN |
| 存储 | SQLite | 单文件、零运维，数据规模远在它的舒适区内 |
| 源与规则 | YAML 数据 + JSON Schema，不写进代码 | 新增或替换源不需要改程序 |
| 采集天数 | 随上游可得（1–7 天），不强求 | 不插值、不补造；归档仍只锚定 D-1 与 D |
| 服务端形态 | 库 + 二进制，MCP 为可选 feature | 嵌入方（如只做入库与查询的应用）不必拉起进程，也不必编译 rmcp |
| 音乐 / 影视元数据 | 独立于 EPG 线，查询式工具，产物只落本机 | 无权威名录可对齐，按标题聚类打分；不并入采集管线、不进 Release |
| 音乐契约 v2 | 在 v1 上增歌词与封面来源 / 许可，v1 保留一个发布周期 | 消费方可按 `license` 判断可用性；不臆测许可，未声明即 `none-declared` |
| 许可下发 | `coverage.json` 的 `faces.sourceLicense` 透传源侧原文，经 `/v1/sources`、`/v1/coverage` 暴露 | 只增字段，发布内容不变；是否收窄 `publishableTiers` 由维护者决定 |

## 9. 明确不做的事

- 不提供任何播放地址、直播源或鉴权参数；渲染型源在取数时拦截全部媒体请求。
- 不自建后端中转或 CDN：分发只经 GitHub Release 与 jsDelivr。
- 不造数据：不插值、不补造节目，补不上的缺口保留为缺口。
- 不绕过登录、验证码、签名或 robots；需要这些的源登记为不可用。
- 服务端不抓源、不含规则，只消费归一化数据。
- 不提供未来节目单：上游只有今日节目单，归档窗口固定 D-1 与 D，需要更长保留的消费方自行每日同步并留存。
- 不新增本地 XMLTV 源：IPTV 机顶盒相关内容在 IPTV 侧对齐，不进入本项目的采集与分发。
- 刮削不并入采集管线，也不额外提供 HTTP 封装；需要调用时以子进程运行 `scripts/scrape_music.py` / `scrape_video.py`（CLI 契约见 [scraping.md](scraping.md) §5）。
