# cnepg 规划 v2：服务端 + 自动化采集存储

> 状态：**规划待确认**（2026-12-05 上午，用户改定方向）· 取代 v1（网页客户端为主线，见 git 历史 `5633df5`）
> 改向原因：19 个在用源里只有 5 个开放 CORS，纯网页客户端读不到覆盖最大的来源（电台之家、电视猫），前端客户端没有存在价值。

## 0 两条路线

| | 路线一：可部署服务端 | 路线二：自动化抓取与存储工具 |
|---|---|---|
| 形态 | Rust 实现，打包为 Docker 镜像 | 命令行工具 + GitHub Actions 工作流 |
| 职责 | 接口、缓存、长期备份；完整接口文档（OpenAPI）与 MCP | 按源 + 规则抓取、合并、质检、打包，存入免费存储 |
| 数据关系 | **只消费**路线二产出的归一化数据，不直接抓源 | 产出 `cnepg/programmes/v1` 分片与 bundle |
| 解耦 | 服务端内置「基础客户端」：读归一化数据 + 存储 + API + MCP；**源与规则不进服务端** | 源（`rules/sources/*.yaml`）与规则（`rules/rules/*.yaml`）是数据，升级或替换源只改 YAML |

共享契约：`docs/data-contract.md`（v1.1，`cnepg/programmes/v1` / `cnepg/channel/v1` / `cnepg/search/v1` / `cnepg/bundle/v1`）。两条路线只通过契约耦合。

## 1 仓库结构（目标）

```
cnepg/
  collector/            路线二：采集器（现阶段复用已验证的 Python 规则引擎，见 `4` 取舍）
    Dockerfile          python + chromium(playwright) + 入口 cnepg-collect
    cli.py              fetch → merge → quality → bundle → publish 一条命令
  server/               路线一：Rust 服务端（cargo workspace 成员）
    src/{api,mcp,store,ingest,cache}/
    openapi.yaml        由 utoipa 生成，随镜像发布到 /openapi.json
    Dockerfile          多阶段构建（chef + release），distroless/debian-slim
  rules/                ← 原 epg/sources、epg/rules、epg/schema、epg/upstream-*.tsv（纯数据，C-02 已迁入）
  scripts/              现有 Python 规则引擎与管线（collector 的实现，逐步迁入 collector/）
  .github/workflows/    collect.yml（定时采集 + 发布归档）、ci.yml
  docs/                 data-contract.md、goals-plan.md、ops/、接入报告
```

移除：`src/`、`web/`、`public/`、`astro.config.mjs`、`package.json`、`pnpm-lock.yaml`、`tsconfig.json`、`vitest.config.ts`（网页客户端全部内容）。

## 2 路线二：自动化抓取与存储

### 2.1 采集器

- 一条命令完成：抓取（缓存、限流、重试、熔断）→ 按档合并 → 硬断言质量门 → bundle（窗口 D-1+D）→ 校验和。现有实现：`scripts/run_pipeline.py` + `exec_rules.py` + `merge_sources.py` + `check_quality.py` + `build_bundle.py`（已验证：16 个源、1,368 频道、质量门 0 失败）。
- 打包为 Docker 镜像，可在本机、NAS、CI 上运行同一份代码。
- 规则即数据：新增或替换一个源 = 新增/修改 `rules/sources/<feed>.yaml` 与 `rules/rules/<feed>.yaml`，过 JSON Schema 校验，不改代码。

### 2.2 存储与归档（免费）

| 用途 | 存储 | 说明 |
|---|---|---|
| 归档主存储 | GitHub Release | 单文件 2 GB、流量不计费。标签体系（日期一律 yyyymmdd）：最新 `latest`（固定地址 `releases/latest/download/e.xml.gz`）、日版 `d<yyyymmdd>`（当日，保留 7 个，附可运行程序包）、周版 `w<周一>`（保留 4 个）、月版 `m<1 日>`（保留 12 个）、年版 `y<0101>`（长期）；**Actions 内置 `GITHUB_TOKEN` 即可发布，不需要用户另给 token** |
| 制品缓存 | GitHub Actions cache / artifact | 保留 14 天，供重跑与排查 |
| 分发（分支文件） | `a` 分支 + jsDelivr | 对外布局：`e.xml.gz` / `e.xml`（当天节目单）/ `e-1.xml.gz`（前一天）/ `p-<gb>.xml.gz`（按省）、`a.json`（频道清单）、`s.json`（搜索索引）、`c/<id>.json`（频道详情）、`d/<date>/<id>.json`（单日节目）、`coverage.json`、`manifest.json`、`corrections.json`、`checksums.json`（分支文件 sha256）；地址 `cdn.jsdelivr.net/gh/dolacmeo/cnepg@a/<路径>`，缓存约 12 小时、单文件 20 MB |
| 可选冷备 | Cloudflare R2（10 GB 免费）/ HuggingFace Dataset | 暂不启用（2026-12-05 用户决定：分发只用 Release + jsDelivr，不做 Pages、不做 R2） |

保留策略：`latest` 每天覆盖同名资产并设为 make_latest；日 / 周 / 月版按类型分别保留最近 7 / 4 / 12 个 Release，在每次归档时滚动清理；年版长期保留；每份带 `checksums.json`。周 / 月 / 年版由 `scripts/build_period_release.py` 从周期内的日版合并（每个日期取覆盖它的最新日版，同频道同日以后发布的为准；合并结果过 XMLTV DTD 校验；缺日版时照常生成并在 manifest 标注 `missingDays`）：周 / 月版含 `e-<起>-<止>.xml.gz` + `s-<起>-<止>.tar.gz`，年版只含 `e-<起>-<止>.xml.gz` + `index.json`（12 个月版的标签、资产名与 sha256）。

可运行程序包（2026-12-05）：日版与 `latest` 附带 `cnepg-server-<os>-<arch>.zip`（`release-bin.yml` 三平台构建：linux-x86_64 musl 静态、windows-x86_64、macos-aarch64）、`rules.zip`（数据源登记、规则、schema、映射表）与 `server-data-<yyyymmdd>.tar.gz`（内部布局：site/index.json、site/ch、site/d、manifest.json、checksums.json），解压后用 `CNEPG_BUNDLE_DIRS` 指向解压目录即可运行，不依赖 Docker 与采集器。

### 2.3 GitHub Actions（2026-12-05 改定：本机抓取，Actions 只做归档）

- `collect.yml`：定时（UTC 19:30 = 北京 03:30，补全 D-1；UTC 03:30 = 北京 11:30）+ 手动触发；步骤：构建/拉取采集器镜像 → 运行 `cnepg-collect` → 质量门 → 发布 Release → 写入运行摘要（覆盖率、各源成败）。
- **连通性（已实测）**：海外 runner 连不上国内源（run 47474217566：`Network is unreachable`、电视猫无数据）。因此抓取在本机进行（计划任务 daily_run → `publish_bundle_branch.py` 推送 `a` 分支），`archive.yml` 在收到推送后用 Actions 自带 token 创建日版 Release、月封存并滚动清理；`collect.yml` 仅保留手动触发，供 runner 可达的环境使用。
- `archive.yml`（`a` 分支推送触发）：产出日版 `d<yyyymmdd>` 与 `latest`，附程序包（取最近一次 `release-bin.yml` 的 artifact，没有则在任务内构建 Linux 版）、`rules.zip`、`server-data-<yyyymmdd>.tar.gz`；旧标签 `bundle-<D>` / `archive-<YYYY-MM>` 自动改名为 `d<yyyymmdd>` / `m<yyyymm01>`；每次归档后滚动清理日 7 / 周 4 / 月 12（年与 latest 不删）。
- `release-weekly.yml`（北京时间周一 00:10，处理刚结束的一周）、`release-monthly.yml`（每月 1 日 00:20，处理上个月）、`release-yearly.yml`（每年 1 月 1 日 00:30，处理上一年）：运行 `scripts/build_period_release.py`，另支持 workflow_dispatch 手动指定 `--date`。`release-bin.yml`：main 上 `server/**`、`rules/**` 变化时构建三平台 `cnepg-server` 并保存 artifact 90 天。离线单测 `scripts/test_build_period_release.py`（周期日期、合并去重、缺日标注、清理规则、布局还原）随 `ci.yml` 运行。
- 验收：连续 3 天 Actions 自动产出 bundle 并发布 Release；任一日期可从归档还原并通过校验和。

## 3 路线一：Rust 服务端

### 3.1 基础客户端（内置，不含源与规则）

- **接入（ingest）**：启动时与定时从归档（Release / 本地挂载目录 / 可配 URL）拉取最新 bundle，校验 `checksums.json` 后入库。
- **存储（store）**：SQLite（经 rusqlite，单文件、零运维）存频道索引、节目单、来源与覆盖；原始 bundle 以文件形式保存在数据卷，作为长期备份；可选导出 Parquet。
- **缓存（cache）**：进程内 LRU（moka）+ HTTP `ETag`/`Cache-Control`；热键（now/next、首页索引）短 TTL。
- **配置**：环境变量 + 可选 TOML（监听地址、数据卷、归档来源、拉取周期、保留天数）。

### 3.2 接口（REST，OpenAPI 3.1）

| 方法与路径 | 作用 |
|---|---|
| `GET /v1/health` | 健康检查与数据版本 |
| `GET /v1/channels` | 频道列表；筛选 mediaType / level / province(gb) / hasProgrammes；分页 |
| `GET /v1/channels/{id}` | 频道详情（别名、频率、有数据的日期与来源） |
| `GET /v1/channels/{id}/programs?date=` | 单频道单日节目单 |
| `GET /v1/now-next` | 全库正在播出 / 下一档；支持按省、按媒体类型 |
| `GET /v1/search?q=` | 名称 / 别名 / 台号 / 拼音首字母检索 |
| `GET /v1/sources` | 源登记与各源覆盖、最近成败 |
| `GET /v1/coverage` | 覆盖率（全库 / 有节目 / 分来源） |
| `GET /v1/xmltv?date=&gb=` | XMLTV 导出（单日 / 按省），gzip |
| `GET /v1/bundles` | 已入库的 bundle 列表与校验和 |
| `GET /openapi.json` | 接口文档 |

约定：JSON 字段与 `data-contract.md` 一致；时间 ISO 8601 带 `+08:00`；错误用统一问题格式（RFC 9457）；分页用 cursor。

### 3.3 MCP

- 同一进程内启动 MCP 服务（Streamable HTTP，`/mcp`），工具与 REST 一一对应：`search_channels`、`get_channel`、`get_programmes`、`get_now_next`、`list_sources`、`get_coverage`。
- 面向 AI 助手的场景：问「湖南卫视今晚播什么」「哪些频道没有节目单」时直接给出结构化结果。
- 验收：用 MCP Inspector 或任一支持 MCP 的客户端连上并调用全部工具成功。

### 3.4 部署

- Docker 镜像（多阶段构建，镜像 < 50 MB），`docker compose up` 即用；数据卷挂载 `/data`（SQLite + bundle 备份）。
- 验收：一条 `docker run` 后 `/v1/health` 返回 200，`/openapi.json` 可导入 Swagger UI，全部单测与集成测试通过。

## 4 取舍与风险

| 项 | 决定 | 理由 |
|---|---|---|
| 采集器语言 | 先复用已验证的 Python 规则引擎，封装为 CLI 与镜像 | 16 个源的解析器已对拍通过；Rust 重写是可选的后续工作，不阻塞两条路线 |
| 渲染型源（河北） | 镜像内带 Chromium | 仅 1 个源需要；后续替换掉渲染依赖可再瘦身 |
| Actions 海外连通性 | 逐源记录成败 + 本机并行采集 | 不假设 runner 能连所有源 |
| 归档位置 | GitHub Release 为主 | 免费、无需额外凭据；R2/HF 留作可选冷备 |
| 分发口径（B-02） | **已定（2026-12-05 用户决定）：公开归档包含全部已收集的源**（官方、商业、社区未授权均在公开面；`epg/window.json` faces.publishableTiers 已含四类）；R2 暂不需要，归档只走 GitHub Release | 公开面 1,362 频道 / 22 MB |

## 5 执行顺序

1. **收尾与清理**：移除网页客户端全部内容；把 `epg/` 下的源与规则整理为 `rules/`；本机计划任务继续运行。
2. **路线二（先交付，复用现有代码）**：采集器 CLI + Dockerfile → `collect.yml` 定时发布 Release → 连续 3 天验证。
3. **路线一**：Rust 工程骨架 → ingest + store → REST + OpenAPI → 缓存 → MCP → Docker 镜像与 compose → 文档。
4. **可选**：采集器 Rust 化、Parquet 冷备、R2/HF 冷备。

## 6 镜像发布（2026-12-05）

- 工作流 [`.github/workflows/images.yml`](../.github/workflows/images.yml)：push 到 `main` 且 `server/**`、`collector/**` 或该工作流有变化时运行，另有 `workflow_dispatch`（可附加一个自定义标签）。三个 job：`server`、`collector`（buildx 多架构 `linux/amd64` + `linux/arm64`，`docker/metadata-action` 打标签，`cache-from/to type=gha`）、`summary`（把镜像清单写进 `GITHUB_STEP_SUMMARY`）。
- 镜像：`ghcr.io/dolacmeo/cnepg-server`、`ghcr.io/dolacmeo/cnepg-collector`（`GITHUB_TOKEN`，`packages: write`）；配置仓库 secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` 时同时推 `docker.io/<用户名>/{cnepg-server,cnepg-collector}`，未配置则跳过并在摘要注明。
- 标签：`latest`（main 最新）、`yyyymmdd`（构建日）、7 位 git 短哈希。用法见 [server/README.md `7`](../server/README.md) 与 [collector/README.md `7`](../collector/README.md)。
- 本机验证（只构建不推送，临时 builder + daocloud 镜像源，做法见 server/README.md `6`）：- 本机验证（只构建不推送，临时 builder + daocloud 镜像源，做法见 server/README.md ${B}6${B}）：cnepg-server amd64 5 min 44 s / 37.0 MB，arm64（QEMU）44 min 49 s / 36.5 MB，amd64 容器 ${B}/v1/health${B} 200；cnepg-collector amd64 1 min 39 s / 541 MB，chromium 153 可启动。collector arm64 的 pip 与 apt 阶段已通过，chromium 的 linux-arm64 包本机无法下载（见 collector/README.md ${B}7${B}），未能本地跑完。本机代理不可用，构建改走国内镜像（Dockerfile 新增的可选 ${B}--build-arg${B}，CI 不传）。验证产物与临时 builder 已清理。
- 未验证：实际推送到 GHCR / Docker Hub 需在 GitHub Actions 上运行（arm64 为 QEMU 模拟构建，首次耗时以首个 run 为准）；Docker Hub 命名空间以 secrets 为准。

