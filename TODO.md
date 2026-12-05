# TODO（v2 · 两条路线）

> 2026-12-05 上午用户改定方向：路线一 可部署服务端（Rust + Docker + 接口文档 + MCP）；路线二 GitHub 自动化抓取与存储。网页客户端全部移除。
> 规划全文见 [docs/goals-plan.md](docs/goals-plan.md)。v1 清单（含已完成项）见 git 历史 `ed5cff6`。

## 0 收尾与清理

- [x] **C-01 移除网页客户端** —— 删除 src/、web/、public/、astro.config.mjs、package.json、pnpm-lock.yaml、tsconfig.json、vitest.config.ts；更新 README 与 CI（去掉 web job）；仓库 Settings → Pages 关闭站点。
- [x] **C-02 整理规则目录** —— epg/sources、epg/rules、epg/schema、epg/upstream-*.tsv 迁为 rules/，脚本路径同步，测试通过。
- [x] **C-03 保留并核对采集能力** —— 16 个源、质量门、bundle、修正链路保持可用（基线：1,368 频道 / 161,457 档，质量门 0 失败）。

## 1 路线二 · 自动化抓取与存储

- [x] **T2-01 采集器 CLI** —— `collector/cli.py`：fetch → merge → quality → bundle → publish 一条命令；退出码与日志规范。
- [x] **T2-02 Docker 镜像** —— Dockerfile（python + chromium），`docker run` 能完成一次完整采集（挂载缓存卷）。
- [x] **T2-03 归档发布** —— 用 GitHub Release 作存储：日版 `bundle-<D>`、月封存 `archive-<YYYY-MM>`、`checksums.json`、7 天滚动；Actions 内置 token 发布。→ 验收：从归档还原任一天并通过校验和。
- [x] **T2-04 GitHub Actions 工作流** —— `collect.yml` 每日两轨 + 手动；运行摘要写覆盖率与各源成败。→ 验收：连续 3 天自动产出并发布。【2026-12-05：海外 runner 连不上国内源，已改为本机抓取；首次自动归档成功 bundle-2026-12-05 / archive-2026-12】
- [x] **T2-05 连通性台账** —— 逐源记录 runner 可达性；不可达的源用上一版归档兜底并标注。→ 验收：摘要能看出每个源的状态。

## 2 路线一 · Rust 服务端

- [ ] **T1-01 工程骨架** —— cargo workspace（server/），axum + tokio + rusqlite；配置、日志、健康检查。
- [ ] **T1-02 ingest** —— 从归档/本地目录拉取 bundle，校验 checksums 后入库；增量与全量两种模式。
- [ ] **T1-03 store** —— SQLite 表结构（channels / programmes / sources / coverage / bundles）；迁移脚本；原始 bundle 落盘备份。
- [ ] **T1-04 REST API** —— goals-plan §3.2 全部端点；统一错误格式；cursor 分页。→ 验收：集成测试覆盖每个端点。
- [ ] **T1-05 OpenAPI 文档** —— utoipa 生成 `/openapi.json`，字段与 data-contract 一致。→ 验收：导入 Swagger UI 无错误。
- [ ] **T1-06 缓存** —— 进程内 LRU + ETag/Cache-Control。→ 验收：重复请求命中缓存，数据更新后失效。
- [ ] **T1-07 MCP** —— Streamable HTTP `/mcp`，工具 search_channels / get_channel / get_programmes / get_now_next / list_sources / get_coverage。→ 验收：MCP 客户端调用全部工具成功。
- [ ] **T1-08 Docker 与部署** —— 多阶段构建镜像、docker-compose、数据卷；README 部署章节。→ 验收：`docker run` 后 /v1/health 200。

## 3 可选后续

- [ ] 采集器 Rust 化（统一为单一二进制）
- [ ] Parquet 冷备、R2 / HuggingFace 冷备
- [ ] 刮削线（音乐 / 影视元数据，v1 冻结项）

## 4 待用户决定

- [ ] 分发口径（B-02）：公开归档是否纳入电台之家、电视猫等非官方源（现默认只含官方源）
- [ ] R2 凭据是否仍需要（GitHub Release 已可作主存储）
