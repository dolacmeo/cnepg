# doplayer 修正清单

> 状态：已实施（2026-12-07）——doplayer 侧核验与新增条目见 §6，逐项落地与验证见 §7；维护者可据此复核，未采纳/待决策部分在各节注明。
> 来源：doplayer（可本地部署的在线播放器）对其上游 cnepg 的依赖缺口。doplayer 项目暂缓启动，先在上游解决。
> 边界：本清单只提建议，不改变 cnepg 现有设计与规则；契约变更按 `docs/data-contract.md:181` 升版本，并保留上一版一个发布周期。是否采纳由维护者决定。
> 证据格式：`文件:行号` 相对仓库根目录。行号为提出时（2026-12-07 评审稿）的版本，文档增补后可能偏移，定位以内容为准。
> 优先级：P0 = 不解决则 doplayer 对应栏目无法按需求交付；P1 = 可绕过但会返工或有体验缺口；P2 = 文档与一致性。规模为粗估：小（半天到两天）、中（3–5 天）、大（1–2 周）。

## 0. doplayer 的依赖边界

- doplayer 嵌入本项目的产出物：`cnepg_server`（Rust 库，MIT）、内部布局 bundle（`server-data-<D>.tar.gz`）、`scripts/`。它链接 `cnepg_server`，直接构造 `Config`，调用 `build_context` 与 `ingest::ingest_all`；刮削以子进程运行 `scripts/scrape_music.py` 与 `scrape_video.py`；不启动 cnepg-server 进程，也不经 HTTP。
- 因为归档窗口只有 D-1 与 D（`epg/window.json:13-17`），doplayer 自建 `programmes` 表每日从 `cnepg_server::store` 同步并保留 30 天，时间轴以本地库为准。
- 它需要本项目提供：可作为库链接的稳定接口、内部布局 bundle、脚本的 CLI 契约、歌词与封面来源、许可层级下发。
- 它不需要本项目：作为独立服务运行；改变 EPG 线的采集、合并、质量门与归档锚定；把刮削并入日常管线。

## 1. 与本项目现有规则的关系

| 规则 | 本清单如何遵守 |
|---|---|
| 契约变更必须升版本（`docs/data-contract.md:181`） | 新增字段或文件一律升 `cnepg/…/v2`，v1 继续产出一个发布周期 |
| 幂等、原子性、不写空文件、校验和（`docs/data-contract.md:166-169`） | 新增文件纳入 `checksums.json`；同一输入两次生成除 `generatedAt` 外字节一致 |
| 归档与修正只锚定 D-1 与 D（`epg/window.json:13-17`） | 保持不变；doplayer 自行每日同步并留存 |
| 分发面按 `publishableTiers`（`epg/window.json:41-51`） | 默认不改发布内容；使用者本地源永不进公开 bundle |
| 刮削线与 EPG 线相互独立（`docs/scraping.md:12`、`:136-138`） | doplayer 以子进程调用现有脚本，不并入采集管线；产物仍只落本机 |

## 2. 条目

### E-1 未来日节目单（已移除）

维护者说明：上游 EPG 只有今日节目单，没有未来节目单，此项无法达成。归档窗口保持 D-1 与 D，doplayer 自行每日同步并留存。

### E-2 刮削脚本的 CLI 契约与依赖声明（P1 · 小）

**现象与证据**

- `docs/scraping.md:12`：「它目前是查询式工具，不在采集器的日常管线内」。
- `docs/scraping.md:110-126` 给出用法（`--kind`、`--q`、`--artist`、`--year`、`--batch`），但没有机器可消费的输出约定。
- `docs/scraping.md:137-138`：产物只落本机 `dist/scrape/`。
- 仓库内没有 `requirements.txt` 或 `pyproject.toml`（实测）。
- 现有能力（`docs/scraping.md:100-108`）：置信度打分、字段级互补、熔断、标题清洗、限速。

**影响**：doplayer 以子进程运行这些脚本，需要知道依赖、参数、退出码与输出位置。

**建议（兼容做法）**

1. 补依赖清单（`requirements.txt` 或 `pyproject.toml`），并写明 Python 版本。
2. 为每个入口写清：参数、退出码、输出路径、工作目录约定、是否幂等。
3. 提供结构化输出：`--json` 写到 stdout，或写到固定路径并打印路径。
4. `--batch` 的并发、限速与熔断状态可读（`docs/scraping.md:100-108`）。
5. 是否再提供 HTTP 封装由维护者决定；doplayer 不需要。

**验收**：doplayer 能以子进程完成批量刮削并解析结果；EPG 线的产物与时序不变。

### E-3 契约缺歌词与封面来源（P1 · 小）

**现象与证据**：`docs/scraping.md:55-75` 的音乐契约没有歌词；封面只有 URL，没有来源与许可；`:50-51` TMDB 与 OMDb 需要 key。

**建议（兼容做法）**：新增 `cnepg/music/v2`，在 v1 基础上增 `lyrics {format, synced, lines, source, license}`、`cover {url, source, license}`、`sources[].license`；v1 继续产出。先接开放源（LRCLIB、MusicBrainz、Cover Art Archive），TMDB 与 OMDb 维持 blocked。

**验收**：v1 消费方不受影响；v2 的每个外部字段带来源与许可。

### E-4 周期版缺内部布局包（P2 · 小）

**现象与证据**：日版 Release 有 `server-data-<yyyymmdd>.tar.gz`（内部布局，`README.md:85,125`），周期版只有对外布局（`scripts/build_period_release.py:10,145`）。服务端与 doplayer 的入库都读内部布局（`server/src/ingest.rs:556-597`）。

**影响**：doplayer 只能用日版（滚动 7 天）做冷启动。

**建议（兼容做法）**：周期版追加内部布局包，不改现有资产。

**验收**：用周期版 Release 冷启动后，能载入历史 bundle。

### E-5 许可层级下发（P2 · 小 · 需决策）

**现象与证据**：`epg/window.json:43` 的 `publishableTiers` 含 `commercial` 与 `community-unlicensed`；`docs/data-contract.md:43` 的 `merge.ruleSources[feed]` 已有 `publishable` 字段；入库时每个源的 `tier` 与 `publishable` 已写入 `sources` 表（`server/src/ingest.rs:816`），接口是否下发待确认。

**建议（默认不改发布内容）**：`/v1/sources` 与 `/v1/coverage` 下发 `tier` 与 `license`（只增字段），由消费方按需过滤。是否把 `commercial` 与 `community-unlicensed` 移出 `publishableTiers` 属于发布策略变化，由维护者决定。

**验收**：消费方能判断每个源的分级与许可。

### E-6 `site/` 与契约不符（P2 · 小）

**现象与证据**：本机 `site/index.json` 的频道条目只有 `id / number / name / mediaType / level / province / days`（实测 1,270 条：电视 648 + 广播 622），缺契约要求的 `now`/`next`、`gb`、`logo`、`logoCdn`、`window`、`coverage`（`docs/data-contract.md:53-91`）；`site/ch/*.json` 缺 `status`、`logo`、`frequencies` 与 `days[].source`（`docs/data-contract.md:116-140`）。

**对 doplayer 的影响**：它使用内部布局 bundle（`server-data`），根目录 `site/` 是对外布局的产物，无直接影响。

**建议**：先确认根目录 `site/` 由哪个脚本生成、是否与 `a` 分支产物一致。若是生成端遗漏则补齐（只增字段）；若是有意的精简版，在 `docs/data-contract.md` 写明差异。

**验收**：契约与产物一致，或差异被明确记录。

### E-7 节目单可选字段与搜索索引（P2 · 小）

`desc` / `category` / `rating` 已是可选字段（`docs/data-contract.md:113`），缺的只是采集；搜索需要配置 `CNEPG_SEARCH_INDEX`（`server/README.md:55`）；广播节目单覆盖 622/1,010（`epg/coverage-by-province.tsv:37`）。建议：上游有稳定来源时补简介与分类；搜索索引随发布产物提供。

### E-8 本地 XMLTV 源（已移除）

维护者决定：IPTV 机顶盒相关内容不在本项目调整，EPG 会在 IPTV 侧对齐。

### E-9 `cnepg_server` 作为库的嵌入约定（P1 · 小）

**现象与证据**

- 库与二进制：`server/Cargo.toml:11-17`（`[lib] name = "cnepg_server"`、`publish = false`）。
- 进程内入口：`server/src/lib.rs:53-74`（`build_context`、`build_router`、`openapi_doc`）；`server/src/ingest.rs:118,196`（`ingest_all`、`ingest_bundle`）。
- `Config` 字段公开且有 `from_env()`：`server/src/config.rs:24-46`。
- `rmcp` 3.12 是必选依赖（`server/Cargo.toml:28`）；rustc 1.99.1 增量编译 ICE 的规避写在 `server/Cargo.toml:44-46`。
- axum 0.8、rusqlite 0.32（`server/Cargo.toml:21,29`）。

**建议（兼容做法）**

1. 在 `server/README.md` 或新文档里写明进程内用法：构造 `Config` → `build_context` → `ingest_all` → 读 `store` 或挂 `build_router`。
2. 把 `mcp` 做成可选 feature，嵌入方可不编译 `rmcp`。
3. 写明 `build_router` 返回的 axum 0.8 `Router` 可被外部应用挂载。
4. crate 版本号随公开接口变更递增（当前 `0.1.0`，`publish = false`）。

**验收**：doplayer 能在进程内完成入库与查询，不启动 cnepg-server。

## 3. 明确不改的部分

- 归档与修正仍只锚定 D-1 与 D（上游只有今日节目单）。`epg/window.json:18-23` 的 `fetchDays` 写 3–7 天，与实际不符，建议核对后更正。
- 不新增本地 XMLTV 源；IPTV 机顶盒信息在 IPTV 侧对齐。
- 质量门、合并规则与 `checksums.json` 的算法不变。
- 刮削不并入采集管线。
- 公开 bundle 的发布内容默认不变（E-5 由维护者决定）。
- 不作为独立服务运行；内部布局与 `checksums.json` 算法不变。

## 4. 建议顺序

| 顺序 | 条目 | 解锁 | 规模 |
|---|---|---|---|
| 1 | E-9 `cnepg_server` 嵌入约定 | doplayer 的 EPG 入库与查询 | 小 |
| 2 | E-2 脚本 CLI 契约与依赖声明 | 自动刮削 | 小 |
| 3 | E-3 契约 v2（歌词与封面来源） | 在线音乐的歌词与封面 | 小 |
| 4 | E-5 许可层级下发 | 来源标注 | 小（需决策） |
| 5 | E-4 周期版内部布局包 | 冷启动与迁移 | 小 |
| 6 | E-6 `site/` 对账、E-7 可选字段与搜索索引 | 契约可信度与体验 | 小 |

E-1 与 E-8 已移除（见该节）。

## 5. 采纳后的自检

- [x] 契约变更已升版本，并保留上一版一个发布周期（音乐 v1 → v2，v1 仍可产出）
- [x] 同一输入两次生成，除 `generatedAt` 外字节一致（`build_bundle.py --check` → `idempotent: true`；刮削脚本单测断言字节长度与去 `generatedAt` 后对象一致）
- [x] 不写空文件、先写临时目录再整体替换、`checksums.json` 覆盖新增文件（周期版 `server-data-*.tar.gz` 已进 `checksums.json`，见 `InternalPackageTests`）
- [x] `archiveWindow` 语义未变（`epg/window.json` 只改了 `fetchDays` 文案与上下限）
- [x] 公开 bundle 与 `a` 分支不含使用者本地源（发布面逻辑未改）
- [x] crate 版本号与公开接口变更同步递增（`0.1.0 → 0.2.0 → 0.2.1`：Config 增 `Default`）

## 6. doplayer 侧核验（2026-12-07）

上游已按本清单升级，`v0.2.0` 已发布（提交 0d0bda8，另有 CI 与兼容性修复 982c6d8 / dddd045 / db56537）；本轮按 §6 新增条目继续改到 crate `0.2.1`。doplayer 侧只读核验：`test_scrape_contract` 15 项、`test_merge_sources` 16 项、`test_site_contract` 1 项、`test_build_period_release` 16 项、`test_build_bundle` 2 项通过。

| 条目 | 结论 | 依据 |
|---|---|---|
| E-1 | 不适用 | 归档窗口仍为 D-1 与 D；维持移除（可选恢复见 E-10） |
| E-2 | 已满足 | `requirements.txt`；两个刮削脚本有 `--json`、`--out`、`--quiet` 与固定退出码；`docs/scraping.md §5` 写了 CLI 契约 |
| E-3 | 已满足 | `cnepg/music/v2` 的 `cover`、`lyrics`、`sources[].license`；歌词源只有 LRCLIB；v1 仍可产出 |
| E-4 | 已满足 | 周 / 月版追加 `server-data-<起>-<止>.tar.gz`；尚无已发布的周 / 月版带该资产 |
| E-5 | 已满足 | `/v1/sources` 与 `/v1/coverage` 下发 `tier`、`license`、`publishable`；`publishableTiers` 未改（仍是待决策） |
| E-6 | 已满足 | 生成端已补齐，bundle 符合契约；根 `site/` 已随 12-07 重建，`index.json` 含 window/coverage/gb/logoCdn/now/next，`ch/` 含 status/frequencies/days[].source |
| E-7 | 部分满足 | 搜索索引已随 bundle 分发；12-07 的 bundle 里 `desc` 命中 32 个分片 / 519 档（tvb-hk、mytvsuper-hk 等），`category`、`rating` 仍 0 命中，属上游未提供 |
| E-8 | 不适用 | 无本地 XMLTV 源 |
| E-9 | 已满足 | `cnepg_server` 0.2.0；`mcp` 为可选 feature；`server/README.md §10` 写了进程内用法。维护者记录 `cargo check --no-default-features` 与 `cargo test --lib` 均通过 |

### 新增条目

- **E-10 未来日分片（可选 · P2 · 小）· 已采纳**：对有未来节目单的源，把 D+1 至 D+6 放进 bundle 的 `site/d/` 与 `ch/<id>.json` 的 `days`，不进归档与修正，`index.json` 的 `window` 不变。依据：根 `site/index.json` 的 `days` 覆盖 11 天（含 12-08 至 12-10）；`rules/sources.tsv` 记 rthk-hk T+6、kuke31 7 天。doplayer 侧已支持（时间轴按频道 `days` 显示未来日，D-11）。验收：bundle 里能看到未来日分片，且 `archiveWindow` 语义不变。
- **E-11 批量刮削的健壮性（P2 · 小）· 已采纳**：`read_batch` 用 `parts[1]`，TSV 行缺 TAB 会抛未捕获的 IndexError（退出码 1 而非契约的 2）；`kind` 未校验就拼进输出路径，含 `../` 可写到目录外。验收：畸形输入返回退出码 2；`kind` 做白名单校验。
- **E-12 `Config` 的演进安全（P2 · 小）· 已采纳**：`Config` 只有 `Debug` 与 `Clone`，没有 `Default` 或 `#[non_exhaustive]`，而 `server/README.md §10` 用全字段字面量构造；0.x 期间加字段会编译期破坏嵌入方。验收：加 `#[non_exhaustive]` 或 `Default`。
- **E-13 测试夹具被 gitignore（P1 · 小）· 已采纳**：`server/tests/fixtures/*/site/` 被 `.gitignore` 的 `site/` 规则忽略，干净检出上集成测试会因 checksum 缺文件而失败。验收：给 fixture 加例外并重新提交，或改为测试时生成。
- **E-14 文档两处小错（P2 · 小）· 已采纳**：`docs/scraping.md:17` 仍写 `--year`（两个脚本都没有）；§5.2 称 `--json` 时摘要改走 stderr，实际不打印。

### 顺带

- `epg/window.json` 的 `fetchDays` 已改为 `min: 1`，与「上游只给 1 天就只采 1 天」一致。
- E-1 此前按「上游只有今日节目单」移除；实测部分源有 3–7 天，故以 E-10 的可选形式恢复。

### 6.3 第二轮核验（2026-12-07 晚）

已提交 db8c7c1（crate 0.2.1），工作区干净。

| 条目 | 结论 | 缺口 |
|---|---|---|
| E-10 未来日分片 | 已满足 | 本地 bundle `2026-12-07` 含 12-08 至 12-13 的未来日分片；契约升 v1.3。**已补**：`a` 分支重推（10,706 个校验项）、日版 `server-data-20261207.tar.gz` 重发（4,057,303 B / 10,702 文件，解压入库 10,701/10,701 校验通过、cctv1 的 days 到 12-13）；v0.2.1 已打标签并发 Release |
| E-11 批量刮削健壮性 | 已满足 | 缺列、未知 `kind` 返回退出码 2；`kind` 过白名单。docstring 已改为「多余列忽略」，与实现及 `docs/scraping.md §5.2` 一致 |
| E-12 Config 演进安全 | 已满足 | 已加 `impl Default for Config`，README 示例改用 `..Config::default()` |
| E-13 测试夹具 | 已满足 | `server/tests/fixtures/*/site/` 已入库，`.gitignore` 加了例外 |
| E-14 文档勘误 | 已满足 | `--year` 已删；`--json` 摘要说明已与代码一致 |
| E-6 根 site/ | 已满足 | 已按新生成端重跑（15:54）；仍被 gitignore |
| E-7 可选字段 | 部分满足 | `desc` 已有 519 条（tvb-hk、mytvsuper-hk）；`category` 与 `rating` 仍为 0 |

未来日覆盖远超预期（此前以为只有少数频道），主要来自 cnrtv-cn 与 tvmao-zh 两个源。`epg/window.json` 的 `archiveWindow` / `fetchDays` / `bundle.site` 文案已同步（提交 `923a623`，即 v0.2.1 标签所指提交）。

## 7. 实施记录（2026-12-07）

| 条目 | 结论 | 落地改动 | 验证 |
|---|---|---|---|
| E-1 | 维持移除 | — | — |
| E-2 | 采纳 | 新增 `requirements.txt`（Python >= 3.10，CI 与镜像用 3.12；列出 pyyaml / jsonschema / lxml / pypinyin / boto3 等可选依赖，脚本只用标准库）；`scrape_music.py` / `scrape_video.py` 增 `--json`、`--out`、`--quiet`，音乐另有 `--contract` / `--enrich-top` / `--no-enrich`；退出码固定 0 / 1 / 2；原子写（临时文件 + `os.replace`）+ 键排序，同一输入两次运行除 `generatedAt` 外字节一致；`docs/scraping.md §5` 给出参数、产物路径、工作目录、退出码与 `--json` 报告形状 | `scripts/test_scrape_contract.py`（15 项，离线，源全部打桩；含 E-11 的批量用例） |
| E-3 | 采纳 | 新增 `cnepg/music/v2`：`cover` 变为 `{url, source, license}`、新增 `lyrics {format, synced, lines, source, license}`、`sources[]` 每项带 `license`；新增 LRCLIB 歌词源（`scripts/adapters/lyrics_sources.py`）与 Cover Art Archive 专辑封面；v1 仍可产出（`--contract v1`）；license 取值表见 `docs/scraping.md §3.1`（`cc0-1.0` / `source-terms` / `owner-copyright` / `none-declared`，不臆测许可） | 同上；`test_scrape_contract` 覆盖 v1/v2 形状与幂等 |
| E-4 | 采纳 | 周 / 月版追加 `server-data-<起>-<止>.tar.gz`：把周期内各日版的 `server-data-<yyyymmdd>.tar.gz` 原样并入一个归档（顶层目录各为 `<D>/`，同一路径以后发布的日版为准，同名只出现一次），`manifest.json` 增 `serverData`（`asset` / `bundles` / `daysUsed` / `files` / `bytes` / `skipped`）；现有资产不变 | `scripts/test_build_period_release.py` 新增 `InternalPackageTests`（合并去重 + 离线 `--releases-dir` 全流程）；另用真实日版打成 `server-data` 再合并、解压到父目录，服务端 `CNEPG_BUNDLE_DIRS` 指向父目录即发现并入库（`status: ok`，2,576 文件校验通过，25,923 档） |
| E-5 | 采纳（发布内容不变） | `coverage.json` 的 `faces` 增 `sourceLicense`（`rules/sources.tsv` 的 `license` 列原文，只增可选字段）；服务端 migration 4 给 `sources` 加 `license`；`GET /v1/sources` 每项带 `tier` / `license` / `publishable`，`GET /v1/coverage` 的 `faces` 带 `publishableTiers` / `sourceTier` / `sourceLicense`。**未改** `publishableTiers`（是否移出 `commercial` / `community-unlicensed` 仍是发布策略决策） | 用真实 bundle 起动服务端：`/v1/sources` 返回各源许可原文，`/v1/coverage.faces.sourceLicense` 含 16 个源 |
| E-6 | 采纳（生成端补齐） | 抽出 `scripts/site_common.py`（台标、`now/next`、频道公共字段），`build_unified.py`（根 `site/`）与 `build_bundle.py`（bundle 内 `site/`）共用：根 `site/index.json` 补 `window`、`coverage`、频道 `gb` / `logo` / `logoCdn` / `now` / `next`（频道级 `days` 移到 `ch/`，避免重复）；`site/ch/<id>.json` 补 `status` / `logo` / `logoCdn` / `frequencies` / `days[].source` | `scripts/test_site_contract.py`（离线，名录与源全部打桩）；bundle 侧 `build_bundle.py --check` 幂等为 `true` |
| E-7 | 部分采纳 | 管线新增 `search` 步（`build_search_index.py`），`site/all.json` 随 bundle 与 `a` 分支的 `s.json` 分发，接入方不再需要配 `CNEPG_SEARCH_INDEX`；`merge_sources.merge_channel` 保留源记录里的 `desc` / `category` / `rating`（上游给了就不丢，空值不落盘）。**未做**：简介 / 分类的“采集”本身——取决于上游是否提供稳定字段，不造数据；广播覆盖 622/1,010 属源覆盖问题 | `test_merge_sources` 新增可选字段用例；`test_site_contract` 校验分片 schema；真实 bundle 内 `site/all.json` 存在且 `/v1/search` 命中拼音 |
| E-8 | 维持移除 | — | — |
| E-9 | 采纳 | `mcp` 改为 Cargo feature（默认开启，`mcp = ["dep:rmcp"]`）：关掉后不编译 rmcp，`/mcp` 路由与 `cnepg_server::mcp` 一并消失；`JsonSchema` 直接依赖 `schemars`（不再经 rmcp）；crate 版本 `0.1.0 → 0.2.0`；`server/README.md §10` 写明进程内用法（构造 `Config` → `build_context` → `ingest::ingest_all` → 读 `store` 或挂 `build_router`）、`build_router` 返回 axum 0.8 `Router` 可直接 `merge` / `nest`、公开入口清单与版本策略 | `cargo check --all-targets` 与 `--no-default-features` 均通过；`cargo test --lib` 16 项两种配置全过；真实 bundle 端到端：ingest 2124 频道 / 25,923 档，`/v1/*` 与 MCP `tools/call list_sources` 正常；`--no-default-features` 构建下 `/v1/health` 200、`/mcp` 404 |
| §3（fetchDays） | 采纳 | `epg/window.json` 的 `fetchDays` 改为 `min: 1, max: 7`，规则文案与实际一致（上游只给 1 天就采 1 天；归档仍只锚定 D-1 与 D） | 配置自检 |
| E-10 | 采纳（可选） | `build_bundle.py` 增加未来日分片：D+1 … D+6 中根 `site/` 有分片的日期写进 bundle 的 `site/d/`（只限公开面、且窗口里已有数据的频道），`manifest.json` 增 `futureDays`，`ch/<id>.json` 的 `days` 条目带 `future: true`；不进 `coverage` / `corrections`，`index.json` 的 `window` 与 `days` 不变 | 新增 `scripts/test_build_bundle.py`（2 项：窗口/未来日/越界/非公开面/coverage 不变、未来日进 checksums）；真实 12-07 bundle 带 12-08 … 12-13，`build_bundle --check` 仍 `idempotent: true` |
| E-11 | 采纳 | `scrape_music.py` / `scrape_video.py` 的 `read_batch` 校验列数与 `kind` 白名单（music: track / album / artist，video: movie / tv / anime），畸形行、未知 kind、空列抛 `ValueError`，`main` 统一返回退出码 2；kind 不再可能拼出 `../` 路径 | `test_scrape_contract.py` 扩到 15 项：缺 TAB / 未知 kind / 路径穿越 / 合法批量各有用例 |
| E-12 | 采纳 | `Config` 实现 `Default`（默认值即文档表格里的取值），`from_env()` 以它作为未设置项的默认；`server/README.md §10` 改为 `Config { 要改的字段…, ..Config::default() }`；crate `0.2.0 → 0.2.1` | `config::tests` 新增 `defaults_match_documented_values` 与 `sparse_literal_keeps_new_fields_compatible`；`cargo test --all-targets` 全过 |
| E-13 | 采纳 | 按各集成测试的断言重建 `server/tests/fixtures/bundle-2026-12-05` 与 `bundle-bad` 的 `site/` 与 `checksums.json`（11 个载荷文件，bad 版把 `site/d/2026-12-04/cctv1.cn.json` 的 sha 改错）；`.gitignore` 给两个 fixture 的 `site/` 加例外 | 干净检出上 `cargo test --all-targets` 全绿：18 单元 + 15 api + 6 backup + 8 mcp |
| E-14 | 采纳 | `docs/scraping.md` 的数据流去掉不存在的 `--year`；`--json` 参数说明改为「逐条摘要不打印（错误仍写 stderr）」 | 文档自查 |

### 7.1 顺带发现（未在本清单范围内改动）

- `.gitignore` 的 `site/` 规则把 `server/tests/fixtures/*/site/` 一起忽略了：fixture 的 `checksums.json` 引用了这些文件，但它们从未入库，干净检出上 `cargo test` 的集成测试（`tests/api.rs`、`tests/mcp.rs`、`tests/backup.rs`）会因 checksum 缺文件而全部失败。本次验证改用真实 bundle 起服务端跑端到端；建议后续给 fixture 加 `.gitignore` 例外并重新提交（或把 fixture 改为测试时生成）。
- `collector/test_cli.py` 的 `test_full_run_without_publish_token` 与 `test_unreachable_source_keeps_old_artifact_and_continues` 在本仓库 HEAD 上即失败（`feed-a` 记 `stale` / `consecutiveFailures` 2），与本次改动无关；已在本轮后续提交修复（`rule_source_rows` 把 `since` 截断到秒再与 `meta.generatedAt` 比较，用例两轮之间隔开一秒）。

### 7.2 同步更新的文档

`docs/architecture.md`（形态 / 数据流 / 管线 / 标签与资产 / 服务端 / 取舍与不做的事）、`docs/pipeline.md`（搜索索引步、可选字段透传、内部布局包、幂等复核、未来日分片）、`docs/data-contract.md`（v1.3、§2 两处 `site/` 同构、§5 未来日分片与 `futureDays`、§10 `coverage.json`）、`docs/scraping.md`（契约 v2、license 取值、CLI 契约）、`docs/sources.md`（`license` 的下发路径）、`docs/mcp.md`（`list_sources` / `get_coverage` 新增字段）、`docs/ops/resources.md`（周期内部包的体积与 Actions 时长）、`README.md`（数据流、资产表、接口、目录、许可）、`TODO.md`（剩余事项与决策项）、`collector/README.md`（merge 含搜索索引、可选依赖）、`server/README.md`（feature、`/v1/sources` 许可、§8 迁移、§10 嵌入）。
