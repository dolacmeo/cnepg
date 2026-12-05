# cnepg-server（路线一：Rust 可部署服务端）

> 规划：[docs/goals-plan.md](../docs/goals-plan.md) `3`；数据契约：[docs/data-contract.md](../docs/data-contract.md)（v1.1）。
> 服务端**只消费**路线二产出的归一化 bundle（`cnepg/programmes/v1`、`cnepg/channel/v1`、`cnepg/search/v1`、`cnepg/bundle/v1`），不抓源、不含规则。

本目录对应任务 T1-01～T1-05、T1-07（MCP）、T1-08（另含设计要求的缓存层）。MCP 接口文档见 [docs/mcp.md](../docs/mcp.md)。

## 1. 安装 Rust 工具链（Windows）

本次实际环境：本机已装有 rustup（`%USERPROFILE%\.cargo\bin\rustup.exe`，2026-10-22 安装），但 `%USERPROFILE%\.cargo\bin` **不在 PATH**，所以 `cargo` 在终端里找不到。按「不要手动改 PATH」的要求，本次没有改 PATH，也没有重复安装，而是用绝对路径调用：

```bash
"$USERPROFILE/.cargo/bin/cargo.exe" --version    # cargo 1.99.1
"$USERPROFILE/.cargo/bin/rustc.exe" --version    # rustc 1.99.1 (stable-x86_64-pc-windows-msvc)
"$USERPROFILE/.cargo/bin/rustup.exe" show        # 工具链列表
```

在一台**没有** Rust 的机器上，按下面步骤安装（无需手动改 PATH，rustup-init 会把 `.cargo\bin` 写进用户 PATH）：

```powershell
winget list --id Rustlang.Rustup          # 已装检查（本次：未登记）
winget search --id Rustlang.Rustup        # 可用版本（本次：1.29.3）
winget install --id Rustlang.Rustup -e --accept-source-agreements --accept-package-agreements
# 新开一个终端后：
rustup default stable                     # 安装 stable-x86_64-pc-windows-msvc
cargo --version
```

C 编译器与链接器（`rusqlite[bundled]` 需要）：先用 vswhere 检查 Visual Studio Build Tools：

```powershell
& "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
# 有输出 → 用默认 msvc 工具链；本次输出 C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools（VC 14.44 + Windows SDK 10.0.26100）
```

没有 Build Tools 时改用自带 MinGW 链接的 GNU 工具链：`rustup toolchain install stable-x86_64-pc-windows-gnu && rustup default stable-x86_64-pc-windows-gnu`。

验证（本次实际输出）：`cargo build --release` 一个 rusqlite bundled 的 hello world → `hello from Rust; sqlite 3.46.0`，45 s。

**卸载**：`rustup self uninstall`（删除 `~/.rustup`、`~/.cargo` 并还原 PATH）；winget 安装的再执行 `winget uninstall Rustlang.Rustup`。

## 2. 构建与运行

```bash
cd server
cargo build --release
cargo test                 # 单元 + 集成测试（tests/fixtures 下的最小 bundle）
cargo clippy --all-targets -- -D warnings

# 启动：启动时 ingest 一轮，然后每 CNEPG_REFRESH_SECS 重新扫描
CNEPG_BUNDLE_DIRS=../dist/bundle CNEPG_DATA_DIR=./data ./target/release/cnepg-server

# 只做一次 ingest（校验 checksums 并入库），不起 HTTP
CNEPG_BUNDLE_DIRS=../dist/bundle CNEPG_DATA_DIR=./data ./target/release/cnepg-server --ingest-only

# 清空入库数据后全量重做
./target/release/cnepg-server --reingest

# 导出 OpenAPI（openapi.json / openapi.yaml）
./target/release/cnepg-server --dump-openapi openapi
```

Windows 下 `CNEPG_BUNDLE_DIRS` 可用 `;` 分隔多个目录（冒号按约定也支持，盘符会被识别）。

## 3. 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| CNEPG_LISTEN | 127.0.0.1:8080 | 监听地址 |
| CNEPG_DATA_DIR | ./data | SQLite（`cnepg.db`）与远端下载目录（`downloads/`） |
| CNEPG_BUNDLE_DIRS | （空） | 本地 bundle 目录，冒号分隔；每项可以是 bundle 目录本身（含 manifest.json）或其父目录 |
| CNEPG_BUNDLE_URLS | （空） | 远端 bundle 归档（`.tar.gz` / `.tgz` / `.tar`）URL，`;` 分隔；下载解压到 `<data>/downloads/` 后 ingest |
| CNEPG_REFRESH_SECS | 3600 | 周期性重新扫描/拉取的间隔；0 关闭 |
| CNEPG_CACHE_TTL_SECS | 300 | 列表类接口的服务端缓存 TTL 与 `max-age` |
| CNEPG_NOW_NEXT_TTL_SECS | 15 | `/v1/now-next` 的服务端缓存 TTL 与 `max-age` |
| CNEPG_PROGRAMMES_TTL_SECS | 3600 | 节目单 / XMLTV 的 `max-age`（另带 `stale-while-revalidate=86400`） |
| CNEPG_CACHE_CAPACITY | 1024 | LRU 条目上限 |
| CNEPG_BACKUP_BUNDLES | true | 校验通过的 bundle 完整复制到 `<data_dir>/bundles/<D>/`（长期备份，append-only） |
| CNEPG_BACKUP_KEEP_DAYS | 0 | 备份保留天数（按 D 距今天计，每轮 ingest 前清理）；0 = 永久保留 |
| CNEPG_MCP_ALLOWED_HOSTS | （默认 localhost / 127.0.0.1 / ::1） | MCP 端点 /mcp 允许的 Host（DNS 重绑定防护），host 或 host:port，分号或逗号分隔；留空保持默认 |
| CNEPG_SEARCH_INDEX | （空） | bundle 之外的全库搜索索引 `all.json` 路径。当前真实 bundle **不含** `site/all.json`，不加此项时搜索只能用 `ch/` 的别名、没有拼音首字母；指向仓库根的 `site/all.json` 后可搜到全部 2,124 个登记频道 |
| RUST_LOG | info | tracing 过滤，如 `info,cnepg_server::ingest=debug` |

## 4. 接口（前缀 /v1）

| 方法与路径 | 作用 |
|---|---|
| GET /v1/health | 健康检查与数据版本（latestD、generatedAt、频道/节目数、缓存条目数） |
| GET /v1/channels | 频道列表；筛选 mediaType / level / gb / hasProgrammes；`limit`（默认 100，上限 1000）+ `cursor` 分页 |
| GET /v1/channels/{id} | 频道详情（`cnepg/channel/v1`：别名、频率、有数据的日期与来源） |
| GET /v1/channels/{id}/programs?date= | 单频道单日节目单（`cnepg/programmes/v1`）；date 默认今天（Asia/Shanghai）；该日无分片 → 404 |
| GET /v1/now-next | 全库正在播出 / 下一档；按服务端当前 Asia/Shanghai 时间计算：now 满足 s <= t < e，next 为 s > t 的第一档；可按 gb / mediaType / level / hasProgrammes（默认 true）过滤 |
| GET /v1/search?q= | 名称 / 别名 / 台号 / id / 拼音首字母；items 与 all.json 的位置数组一致 |
| GET /v1/sources | 源登记与各源覆盖、最近成败 |
| GET /v1/coverage | 覆盖率（coverage.json 字段 + rates） |
| GET /v1/xmltv?date=&gb= | XMLTV（开始时间落在 date 的节目，可按 gb 取子集）；`Accept-Encoding: gzip` 或 `gzip=true` 返回 gzip |
| GET /v1/bundles | 已入库 bundle 列表与校验结果 |
| GET /openapi.json · /openapi.yaml | OpenAPI 3.1 文档 |
| POST /mcp | MCP Streamable HTTP（JSON-RPC 2.0，无状态）：initialize / tools/list / tools/call；详见 docs/mcp.md |

约定：JSON 字段名与 data-contract 一致；时间一律 ISO 8601 带 `+08:00`；错误用 RFC 9457 `application/problem+json`（`type`、`title`、`status`、`detail`、`instance`）；未知路由 404、方法不允许 405 也返回 problem+json。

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

- 镜像暴露 8080；数据卷 `/data`（SQLite + 远端下载）。运行用户 `cnepg`（uid 10001），用 bind mount 时需保证该 uid 可写。
- `HEALTHCHECK` 使用 `cnepg-server --healthcheck`（请求本机 `/v1/health`）。
- **本机构建（BuildKit 解析不到 Docker Hub 元数据时）**：本机引擎能 `docker pull`，但 BuildKit 在 "load metadata" 阶段对 `docker.io` 报 not found。可行做法（与 collector/README.md 一致）：建一个**临时** builder，用 BuildKit 配置把 `docker.io` 指到镜像站 `docker.m.daocloud.io`，RUN 步骤走本机代理；构建后删除临时 builder 与配置，不改 PATH。GitHub 托管 runner 无此限制，直接 `docker build` 即可。

```bash
printf '[registry."docker.io"]\n  mirrors = ["docker.m.daocloud.io"]\n' > /tmp/cnepg-buildkitd-server.toml
docker buildx create --name cnepg-build-server --driver docker-container --driver-opt network=host --config /tmp/cnepg-buildkitd-server.toml
docker buildx build --builder cnepg-build-server --load \
  --build-arg HTTPS_PROXY=http://192.168.65.254:7897 --build-arg HTTP_PROXY=http://192.168.65.254:7897 \
  -t cnepg-server:local .
docker buildx rm cnepg-build-server && rm /tmp/cnepg-buildkitd-server.toml   # 清理临时 builder 与配置
```

- **本次验证记录（2026-12-05）**：上述 builder 下 `server/Dockerfile` 多阶段构建成功（cargo-chef 依赖层 2 min 57 s，应用层 1 min 00 s），镜像 `cnepg-server:local` **36.9 MB**（规划目标 < 50 MB），运行用户 `cnepg`，EXPOSE 8080，HEALTHCHECK `cnepg-server --healthcheck`；镜像站的 `debian:bookworm-slim` digest 与官方一致（sha256:e67eeead…）。只读挂载 `../dist/bundle` 启动：ingest 437/437，`--healthcheck` → healthy，`/v1/health` 与 `/openapi.json` 均 200，容器内写 `/bundles` 得到 Read-only file system。验证后已删除容器、临时 builder、配置文件与镜像（`docker image rm cnepg-server:local`）。
- **多架构构建验证（2026-12-05，镜像发布前，§7）**：同一临时 builder 下 `--platform linux/amd64` 构建成功 **5 min 44 s**，镜像 **37.0 MB**；`--platform linux/arm64` 走 QEMU（BuildKit 内置模拟器；builder 的 Platforms 列表不显示 arm64，但能构建）构建成功 **44 min 49 s**（cargo-chef 依赖层 13 min 19 s，其余为 cargo-chef 安装、应用层 LTO 编译与运行时层），镜像 **36.5 MB**。amd64 镜像启动后 `/v1/health` 200、`--healthcheck` 退出 0，运行用户 uid 10001。本次本机代理 7897 不可用（502 / TLS 握手失败），直连 crates.io 下载停滞，因此加了 `--build-arg CARGO_MIRROR=sparse+https://rsproxy.cn/index/`（Dockerfile 新增的可选参数；GitHub Actions 不传，仍直连 crates.io）。验证后已删除 `cnepg-server:verify-*` 镜像、临时 builder 与 `tmp/images-verify/`。
- 运行时基础镜像可用 `--build-arg RUST_IMAGE=rust:1-slim-bookworm` 替换；想换成 distroless 时把 runtime 阶段改为 `gcr.io/distroless/cc-debian12:nonroot` 并去掉 apt/useradd 两行（二进制依赖 glibc，必须用 cc 变体）。

## 7. 镜像（GHCR / Docker Hub）

正式镜像由 [`.github/workflows/images.yml`](../.github/workflows/images.yml) 在 GitHub Actions 上构建发布：`main` 上 `server/**`、`collector/**` 或该工作流有改动即自动运行，也可手动触发并附加一个自定义标签。两个镜像都构建 `linux/amd64` 与 `linux/arm64`（arm64 在 runner 上用 QEMU 模拟构建，首次较慢，依赖层走 GHA 缓存）。

| 仓库 | 镜像地址 | 说明 |
|---|---|---|
| GHCR | `ghcr.io/dolacmeo/cnepg-server:<tag>` | 用仓库自带的 `GITHUB_TOKEN` 推送，无需额外配置。首次发布后到仓库 Packages 把该包设为 public，否则拉取要先 `docker login ghcr.io` |
| Docker Hub | `docker.io/<DOCKERHUB_USERNAME>/cnepg-server:<tag>` | `<DOCKERHUB_USERNAME>` 是仓库 secrets `DOCKERHUB_USERNAME` 的占位（配合 `DOCKERHUB_TOKEN`），需在仓库 Settings → Secrets 配置；未配置时工作流跳过 Docker Hub 推送并在 job summary 注明 |

可用标签（每次构建同时打三个；手动触发填了「附加标签」时再多一个）：

| 标签 | 含义 |
|---|---|
| `latest` | `main` 最新一次构建 |
| `yyyymmdd` | 构建日期（Asia/Shanghai），如 `20261205` |
| `<短哈希>` | 对应提交的 7 位 git 短哈希，如 `46f8242` |
| 自定义标签 | 仅 `workflow_dispatch` 填了 `tag` 输入时出现，如 `v1.0.0` |

拉取与运行（端口与数据卷沿用 `6` 的 compose：`127.0.0.1:8080`、数据卷 `/data`、bundle 只读挂到 `/bundles`）：

```bash
docker pull ghcr.io/dolacmeo/cnepg-server:latest            # amd64 / arm64 主机自动选对应架构
docker run -d --name cnepg-server \
  -p 127.0.0.1:8080:8080 \
  -v cnepg-data:/data -v "$(pwd)/../dist/bundle:/bundles:ro" \
  -e CNEPG_BUNDLE_DIRS=/bundles \
  ghcr.io/dolacmeo/cnepg-server:latest
curl -s http://127.0.0.1:8080/v1/health
```

compose 改用发布镜像：把 [docker-compose.yml](docker-compose.yml) 里的 `build: .` 与 `image: cnepg-server:local` 换成 `image: ghcr.io/dolacmeo/cnepg-server:latest`，其余（端口、环境变量、卷）不变；NAS（arm64）上同样 `docker compose up -d`。

本机多架构构建验证记录见 [docs/goals-plan.md](../docs/goals-plan.md) `6`；实际推送要在 GitHub Actions 上运行本工作流（本地只做构建验证，不推送）。

## 8. 数据与校验

- ingest 只处理 `checksums.json` 列出的文件：核对字节数与 sha256（`site/index.json` 按 `normalized: true` 对归一化内容计算，与 `scripts/build_bundle.py` 的 `norm_index` 一致），全部通过才入库；任一失败则只在 `bundles` 表记录 `checksum-mismatch` 与失败明细，不入库数据。
- 增量：同一路径、同一 D、同一 `generatedAt` 且上次为 ok → 跳过；`--reingest` 清空后全量。
- **长期备份**（`CNEPG_BACKUP_BUNDLES`，默认开）：校验通过的 bundle 完整复制到 `<data_dir>/bundles/<D>/`，复制后逐文件复核 sha256；目标已存在且 `checksums.json` 一致 → 跳过（并复核既有副本）；不一致或既有副本复核失败 → **拒绝并不覆盖**（append-only），只记录到 `bundles` 表。没有 DELETE 接口，备份不可变；可选 `CNEPG_BACKUP_KEEP_DAYS` 按天数清理旧备份。`GET /v1/bundles` 返回 `backupStatus`（disabled / copied / exists / conflict / failed）、`backedUp`、`backupPath`、`backupVerifiedAt`、`backupDetail`。原始 bundle 在挂载目录之外因此有了一份独立副本（挂载移走后仍可从备份目录重新 ingest：`CNEPG_BUNDLE_DIRS=<data_dir>/bundles`）。
- 表：`bundles`、`channels`、`channel_days`、`programmes`、`sources`、`coverage`、`meta`；迁移用 `PRAGMA user_version` + `schema_migrations`。

## 9. MCP（T1-07）

- 端点 `POST /mcp`，传输 **Streamable HTTP**（JSON-RPC 2.0，官方 Rust SDK rmcp 3.12），**无状态**（不分配 `Mcp-Session-Id`），响应 `application/json`；客户端需带 `Accept: application/json, text/event-stream`。
- 工具与 REST 一一对应：`search_channels(q, mediaType?, limit?)`、`get_channel(id)`、`get_programmes(id, date?)`、`get_now_next(gb?, mediaType?)`、`list_sources()`、`get_coverage()`；结果同时含 `content[0].text` 与 `structuredContent`；资源不存在 → -32002，参数错误 → -32602，内部错误 → -32603。
- 完整说明（参数、返回结构、错误模型、curl 与客户端配置示例）：[docs/mcp.md](../docs/mcp.md)。

```bash
curl -s -X POST http://127.0.0.1:8080/mcp -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
```
