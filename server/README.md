# cnepg-server：可部署的 EPG 服务端（Rust）

服务端**只消费**采集器产出的归一化 bundle（`cnepg/programmes/v1`、`cnepg/channel/v1`、`cnepg/search/v1`、`cnepg/bundle/v1`，见 [docs/data-contract.md](../docs/data-contract.md)），不抓源、不含规则。数据契约、整体架构与分发见 [docs/architecture.md](../docs/architecture.md)；MCP 接口说明见 [docs/mcp.md](../docs/mcp.md)。

## 1. 构建

需要 Rust stable 工具链；`rusqlite[bundled]` 需要系统的 C 编译器与链接器（Windows 用 MSVC Build Tools，或改用 `stable-x86_64-pc-windows-gnu` 工具链）。

```bash
cd server
cargo build --release
cargo test                 # 单元 + 集成测试（tests/fixtures 下的最小 bundle）
cargo test --no-default-features   # 不带 MCP（嵌入场景的最小依赖面）
cargo clippy --all-targets -- -D warnings
```

feature：`mcp`（默认开启）把 `POST /mcp` 与 rmcp 3.12 一并编译；嵌入方用 `default-features = false` 即可完全不编译 rmcp，其余模块（config / ingest / store / api）不依赖它。

集成测试（`tests/api.rs`、`tests/mcp.rs`、`tests/backup.rs`）用 `tests/fixtures/` 下的最小 bundle。注意：这些 fixture 的 `site/` 子目录目前被仓库 `.gitignore` 的 `site/` 规则覆盖，历史提交里只有 `checksums.json` 等清单文件；干净检出上需要先补出 fixture 的 `site/` 文件（见 [TODO.md](../TODO.md)），否则集成测试会因 checksum 缺文件而失败。单元测试（`cargo test --lib`）不受影响。

不构建时可直接使用日版 Release 附带的程序包（`cnepg-server-<os>-<arch>.zip`）或镜像（见 §6、§7）。

## 2. 运行

```bash
# 启动：启动时接入一轮，然后每 CNEPG_REFRESH_SECS 重新扫描
CNEPG_BUNDLE_DIRS=../dist/bundle CNEPG_DATA_DIR=./data ./target/release/cnepg-server

# 只做一次接入（校验 checksums 并入库），不起 HTTP
CNEPG_BUNDLE_DIRS=../dist/bundle CNEPG_DATA_DIR=./data ./target/release/cnepg-server --ingest-only

# 清空入库数据后全量重做
./target/release/cnepg-server --reingest

# 导出 OpenAPI（openapi.json / openapi.yaml）
./target/release/cnepg-server --dump-openapi openapi

# 健康检查（请求本机 /v1/health，供容器 HEALTHCHECK 使用）
./target/release/cnepg-server --healthcheck
```

监听 `127.0.0.1:8080`，`/v1/health` 返回 200 即就绪。Windows 下 `CNEPG_BUNDLE_DIRS` 可用 `;` 分隔多个目录（冒号也支持，盘符会被识别）。

## 3. 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| CNEPG_LISTEN | 127.0.0.1:8080 | 监听地址 |
| CNEPG_DATA_DIR | ./data | SQLite（`cnepg.db`）与远端下载目录（`downloads/`） |
| CNEPG_BUNDLE_DIRS | （空） | 本地 bundle 目录，冒号分隔；每项可以是 bundle 目录本身（含 manifest.json）或其父目录 |
| CNEPG_BUNDLE_URLS | （空） | 远端 bundle 归档（`.tar.gz` / `.tgz` / `.tar`）URL，`;` 分隔；下载解压到 `<data>/downloads/` 后接入。公开 Release 已下线，需自行托管或指向本机手工产出的 `server-data-<yyyymmdd>.tar.gz` |
| CNEPG_REFRESH_SECS | 3600 | 周期性重新扫描 / 拉取的间隔；0 关闭 |
| CNEPG_CACHE_TTL_SECS | 300 | 列表类接口的服务端缓存 TTL 与 `max-age` |
| CNEPG_NOW_NEXT_TTL_SECS | 15 | `/v1/now-next` 的服务端缓存 TTL 与 `max-age` |
| CNEPG_PROGRAMMES_TTL_SECS | 3600 | 节目单 / XMLTV 的 `max-age`（另带 `stale-while-revalidate=86400`） |
| CNEPG_CACHE_CAPACITY | 1024 | LRU 条目上限 |
| CNEPG_BACKUP_BUNDLES | true | 校验通过的 bundle 完整复制到 `<data_dir>/bundles/<D>/`（长期备份，append-only） |
| CNEPG_BACKUP_KEEP_DAYS | 0 | 备份保留天数（按 D 距今天计，每轮接入前清理）；0 = 永久保留 |
| CNEPG_MCP_ALLOWED_HOSTS | （默认 localhost / 127.0.0.1 / ::1） | MCP 端点 /mcp 允许的 Host（DNS 重绑定防护），host 或 host:port，分号或逗号分隔；留空保持默认 |
| CNEPG_SEARCH_INDEX | （空） | bundle 之外的补充搜索索引 `all.json` 路径。管线已产出 `site/all.json` 并打进 bundle（`build_unified` → `build_search_index` → `build_bundle`），只有接入**不含** `all.json` 的旧 bundle 或想再叠加全库名录时才需要它 |
| RUST_LOG | info | tracing 过滤，如 `info,cnepg_server::ingest=debug` |

## 4. 接口（前缀 /v1）

| 方法与路径 | 作用 |
|---|---|
| GET /v1/health | 健康检查与数据版本（latestD、generatedAt、频道 / 节目数、缓存条目数） |
| GET /v1/channels | 频道列表；筛选 mediaType / level / gb / hasProgrammes；`limit`（默认 100，上限 1000）+ `cursor` 分页 |
| GET /v1/channels/{id} | 频道详情（`cnepg/channel/v1`：别名、频率、有数据的日期与来源） |
| GET /v1/channels/{id}/programs?date= | 单频道单日节目单（`cnepg/programmes/v1`）；date 默认今天（Asia/Shanghai）；该日无分片 → 404 |
| GET /v1/now-next | 全库正在播出 / 下一档；按服务端当前 Asia/Shanghai 时间计算：now 满足 s <= t < e，next 为 s > t 的第一档；可按 gb / mediaType / level / hasProgrammes（默认 true）过滤 |
| GET /v1/search?q= | 名称 / 别名 / 台号 / id / 拼音首字母；items 与 `all.json` 的位置数组一致 |
| GET /v1/sources | 源登记与各源覆盖、最近成败；每项含 `tier`、`license`（源侧许可原文，未登记为 `null`）与 `publishable` |
| GET /v1/coverage | 覆盖率（coverage.json 字段 + rates）；`faces` 下发 `publishableTiers` / `sourceTier` / `sourceLicense` |
| GET /v1/xmltv?date=&gb= | XMLTV（开始时间落在 date 的节目，可按 gb 取子集）；`Accept-Encoding: gzip` 或 `gzip=true` 返回 gzip |
| GET /v1/bundles | 已入库 bundle 列表与校验结果 |
| GET /openapi.json · /openapi.yaml | OpenAPI 3.1 文档 |
| POST /mcp | MCP Streamable HTTP（JSON-RPC 2.0，无状态）：initialize / tools/list / tools/call；详见 [docs/mcp.md](../docs/mcp.md) |

约定：JSON 字段名与数据契约一致；时间一律 ISO 8601 带 `+08:00`；错误用 RFC 9457 `application/problem+json`（`type`、`title`、`status`、`detail`、`instance`）；未知路由 404、方法不允许 405 也返回 problem+json。

### 缓存

- 所有 `/v1/*` GET 成功响应带 `ETag`（正文 sha256）与 `Cache-Control`；`If-None-Match` 命中返回 304。
- 服务端 moka LRU：`/v1/now-next` 走热通道（TTL = CNEPG_NOW_NEXT_TTL_SECS），其余走冷通道；任何 bundle 成功入库后整体失效（缓存键含数据代次）。

## 5. 导入 Swagger UI

服务启动后 `http://127.0.0.1:8080/openapi.json` 即是 OpenAPI 3.1 文档。

1. 打开 <https://editor.swagger.io/> 或本地 Swagger UI，选择 **File → Import file / URL**，填 `http://127.0.0.1:8080/openapi.json`（或导入 `--dump-openapi` 导出的 `openapi.json`）。
2. 用容器跑一份 Swagger UI 指向本服务：

```bash
docker run --rm -p 8081:8080 -e SWAGGER_JSON_URL=http://host.docker.internal:8080/openapi.json swaggerapi/swagger-ui
# 浏览器打开 http://127.0.0.1:8081
```

3. 用 `openapi.yaml` 可直接导入 Postman / Insomnia / Apifox。

## 6. Docker

```bash
cd server
docker build -t cnepg-server:local .          # 多阶段：cargo-chef → builder → debian-slim
docker compose up -d --build                 # 数据卷 cnepg-data → /data，只读挂载 ../dist/bundle → /bundles
curl -s http://127.0.0.1:8080/v1/health
```

- 镜像暴露 8080；数据卷 `/data`（SQLite + 远端下载 + 长期备份）。运行用户 `cnepg`（uid 10001），用 bind mount 时需保证该 uid 可写。
- `HEALTHCHECK` 使用 `cnepg-server --healthcheck`。
- 本机没有 bundle 时，把 compose 的 `CNEPG_BUNDLE_URLS` 指向 Release 归档包，或去掉 `../dist/bundle` 的挂载后用 `docker run -e CNEPG_BUNDLE_URLS=…` 启动。
- 构建参数：`RUST_IMAGE` 可替换构建用 Rust 镜像；`CARGO_MIRROR` 非空时作为 crates.io 索引镜像。想换成 distroless 时把 runtime 阶段改为 `gcr.io/distroless/cc-debian12:nonroot` 并去掉 apt/useradd 两行（二进制依赖 glibc，必须用 cc 变体）。

## 7. 镜像（GHCR / Docker Hub）

正式镜像由 [images.yml](../.github/workflows/images.yml) 在 GitHub Actions 上构建发布：`main` 上 `server/**`、`collector/**` 或该工作流有改动即自动运行，也可手动触发并附加一个自定义标签。镜像构建 `linux/amd64` 与 `linux/arm64`（arm64 在 runner 上用 QEMU 模拟构建，第一次构建较慢，依赖层走 GHA 缓存）。

| 仓库 | 镜像地址 | 说明 |
|---|---|---|
| GHCR | `ghcr.io/dolacmeo/cnepg-server:<tag>` | 用仓库自带的 `GITHUB_TOKEN` 推送，无需额外配置。发布后到仓库 Packages 把该包设为 public，否则拉取要先 `docker login ghcr.io` |
| Docker Hub | `docker.io/<DOCKERHUB_USERNAME>/cnepg-server:<tag>` | 需要仓库 Secrets `DOCKERHUB_USERNAME` 与 `DOCKERHUB_TOKEN`；未配置时工作流跳过 Docker Hub 推送并在 job summary 注明 |

可用标签（每次构建同时打三个；手动触发填了附加标签时再多一个）：

| 标签 | 含义 |
|---|---|
| `latest` | `main` 最新一次构建 |
| `yyyymmdd` | 构建日期（Asia/Shanghai） |
| `<短哈希>` | 对应提交的 7 位 git 短哈希 |
| 自定义标签 | 仅 `workflow_dispatch` 填了 `tag` 输入时出现 |

拉取与运行（端口与数据卷与 §6 的 compose 一致：`127.0.0.1:8080`、数据卷 `/data`、bundle 只读挂到 `/bundles`）：

```bash
docker pull ghcr.io/dolacmeo/cnepg-server:latest            # amd64 / arm64 主机自动选对应架构
docker run -d --name cnepg-server \
  -p 127.0.0.1:8080:8080 \
  -v cnepg-data:/data -v "$(pwd)/../dist/bundle:/bundles:ro" \
  -e CNEPG_BUNDLE_DIRS=/bundles \
  ghcr.io/dolacmeo/cnepg-server:latest
curl -s http://127.0.0.1:8080/v1/health
```

compose 改用发布镜像：把 [docker-compose.yml](docker-compose.yml) 里的 `build: .` 与 `image: cnepg-server:local` 换成 `image: ghcr.io/dolacmeo/cnepg-server:latest`，其余（端口、环境变量、卷）不变。

## 8. 数据与校验

- 接入只处理 `checksums.json` 列出的文件：核对字节数与 sha256（`site/index.json` 按 `normalized: true` 对归一化内容计算，与 `scripts/build_bundle.py` 的 `norm_index` 一致），全部通过才入库；任一失败则只在 `bundles` 表记录 `checksum-mismatch` 与失败明细，不入库数据。
- 增量：同一路径、同一 D、同一 `generatedAt` 且上次为 ok → 跳过；`--reingest` 清空后全量。
- **长期备份**（`CNEPG_BACKUP_BUNDLES`，默认开）：校验通过的 bundle 完整复制到 `<data_dir>/bundles/<D>/`，复制后逐文件复核 sha256；目标已存在且 `checksums.json` 一致 → 跳过（并复核既有副本）；不一致或既有副本复核失败 → **拒绝并不覆盖**（append-only），只记录到 `bundles` 表。没有 DELETE 接口，备份不可变；可选 `CNEPG_BACKUP_KEEP_DAYS` 按天数清理旧备份。`GET /v1/bundles` 返回 `backupStatus`（disabled / copied / exists / conflict / failed）、`backedUp`、`backupPath`、`backupVerifiedAt`、`backupDetail`。挂载目录移走后仍可从备份目录重新接入（`CNEPG_BUNDLE_DIRS=<data_dir>/bundles`）。
- 表：`bundles`、`channels`、`channel_days`、`programmes`、`sources`（`tier` / `license` / `publishable` / 覆盖数）、`coverage`、`meta`；迁移用 `PRAGMA user_version` + `schema_migrations`（只加列 / 加表，不改语义）。
- 源许可：`coverage.json.faces.sourceLicense` 入库时写入 `sources.license`（迁移 4），`GET /v1/sources` 与 `GET /v1/coverage` 原样下发；老 bundle 没有该字段时该列为 `NULL`。
- 未来日分片：bundle 可在 `site/d/` 带 D+1 … D+6（E-10，`manifest.futureDays`）。入库按 `d/<date>` 照常写入，查询按日期透明；`coverage` 与 `corrections` 不含这些日期。

## 9. MCP

- 端点 `POST /mcp`，传输 **Streamable HTTP**（JSON-RPC 2.0，官方 Rust SDK rmcp），**无状态**（不分配 `Mcp-Session-Id`），响应 `application/json`；客户端需带 `Accept: application/json, text/event-stream`。该功能由 `mcp` feature 提供（默认开启）；`--no-default-features` 构建下不编译 rmcp，`/mcp` 返回 404。
- 工具与 REST 一一对应：`search_channels(q, mediaType?, limit?)`、`get_channel(id)`、`get_programmes(id, date?)`、`get_now_next(gb?, mediaType?)`、`list_sources()`、`get_coverage()`；结果同时含 `content[0].text` 与 `structuredContent`；资源不存在 → -32002，参数错误 → -32602，内部错误 → -32603。
- 完整说明（参数、返回结构、错误模型、curl 与客户端配置示例）：[docs/mcp.md](../docs/mcp.md)。

```bash
curl -s -X POST http://127.0.0.1:8080/mcp -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
```

## 10. 作为库嵌入（进程内用法）

同一个 crate 同时提供库 `cnepg_server`（`[lib] name = "cnepg_server"`）与二进制 `cnepg-server`；`publish = false`，版本号随公开接口变化递增（当前 `0.2.0`，语义化）。嵌入方不启动服务进程、不经 HTTP 也能完成「校验 → 入库 → 查询」：

```toml
# 嵌入方的 Cargo.toml：只要入库与查询时关掉默认 feature，连 rmcp 都不编译
cnepg-server = { path = "../cnepg/server", default-features = false }
axum = "0.8"                                     # 只有挂载 build_router 时才需要
tokio = { version = "1", features = ["rt-multi-thread", "macros"] }
```

```rust
use cnepg_server::{build_context, build_router, config::Config, ingest, store::ChannelFilter, Clock};

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    // 1) 构造 Config：只写要改的字段，其余取 Config::default()（或 Config::from_env() 读环境变量）
    let cfg = Config {
        bundle_dirs: vec!["./data/2026-12-07".into()],   // 内部布局目录（含 manifest.json）或其父目录
        refresh_secs: 0,                                 // 0 = 不后台刷新，由嵌入方决定何时再 ingest
        ..Config::default()                              // 新增字段不会破坏嵌入方（E-12）
    };
    // 2) 打开 SQLite（自动迁移）与 LRU 缓存；不触发 ingest
    let ctx = build_context(cfg, Clock::default()).await?;
    // 3) 入库：核对 checksums.json 后逐文件写入；false = 增量（同一路径 + 同一 D + 同一 generatedAt 且上次 ok 则跳过）
    let report = ingest::ingest_all(&ctx, false).await;
    // report.lines 逐 bundle 给出 Ingested / Skipped / Failed 与失败明细；report.summary() 是日志行
    // 4a) 进程内查询（store 的查询都是 async）
    let page = ctx.store.list_channels(ChannelFilter::default(), None, 50).await?;
    // 4b) 或把 axum 0.8 的 Router 挂到自己的应用（state 已应用，可直接 merge / nest）
    let app: axum::Router = build_router(ctx.clone());
    // axum::serve(listener, app).await?;
    let _ = (page, app);
    Ok(())
}
```

要点：

- `build_router` 返回的 `axum::Router` 已 `with_state`，可直接 `merge` / `nest` 进宿主应用；宿主必须与 `cnepg-server` 使用同一个 axum **0.8** 版本，否则 `Router` 类型不兼容。
- `ingest_all` 只读 bundle 目录；`CNEPG_BACKUP_BUNDLES`（默认开）会把校验通过的 bundle 复制到 `<data_dir>/bundles/<D>/`。`ingest::ingest_bundle(&ctx, &dir, force)` 可只入库单个目录，`ingest::discover_bundle_dirs(&root)` 可自己发现 `<root>/<D>/`（把多日 `server-data` 归档解压到同一父目录就是这种结构）。
- 升级库版本后 `store::Store::open` 会按 `PRAGMA user_version` + `schema_migrations` 自动迁移（只加列 / 加表，不改语义）。
- `Config` 实现了 `Default`（默认值即 §3 表格里的取值）；嵌入方请用 `Config { 要改的字段…, ..Config::default() }` 构造，crate 新增字段不会在编译期破坏调用方（`from_env()` 的未设置项同样取 `Default`）。
- 公开入口：`Config`、`Clock`、`AppCtx`（`cfg` / `store` / `cache` / `clock`）、`build_context`、`build_router`、`openapi_doc`、`ingest::{ingest_all, ingest_bundle, discover_bundle_dirs, IngestReport, BundleLine, Outcome}`、`store::{Store, ChannelFilter}`。`api` / `model` / `search` 等模块也 `pub`，但只承诺上述入口的稳定性；crate 版本号随这些入口的变更递增。
- `mcp` feature 打开时才有 `cnepg_server::mcp` 与 `POST /mcp`；关掉后 crate 不再依赖 rmcp，编译体积与依赖面都更小。
