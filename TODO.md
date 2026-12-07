# TODO

未完成事项。已完成的各项工作不在此列出。

## 定时运行与发布

- 周 / 月 / 年版的首次定时运行验证：`release-weekly.yml`、`release-monthly.yml`、`release-yearly.yml` 尚未经历过一次完整的定时触发，需在首个周期结束后核对标签、资产与 `missingDays`。
- 周 / 月版首次附带 `server-data-<起>-<止>.tar.gz` 的验证：核对体积、`manifest.serverData` 字段，以及「解压到同一父目录 → `CNEPG_BUNDLE_DIRS` 指向父目录」能否让服务端逐日发现并入库。
- Docker Hub 发布：在仓库 Secrets 配置 `DOCKERHUB_USERNAME` 与 `DOCKERHUB_TOKEN`，并确定命名空间。
- 月版 Release 中改名前遗留文件的清理：旧标签 `archive-<YYYY-MM>` 改名为 `m<yyyymm01>` 后，Release 内改名前上传的资产需要确认已清除。
- 采集器镜像 arm64 版本在 Actions 上的构建确认：QEMU 模拟构建耗时长，需以实际运行结果为准。
- 按省份的节目单文件（`p-<gb>.xml.gz`）是否加入日版 Release：目前只在 `a` 分支。

## 音乐与影视元数据采集

- 音乐 `cnepg/music/v2` 已接歌词（LRCLIB）与封面来源 / 许可（Cover Art Archive）；`--contract v1` 保留一个发布周期，到期后删除 v1 产出分支。
- 影视仍是 `cnepg/video/v1`：若需要封面来源与许可，按音乐 v2 的方式升 `cnepg/video/v2`。
- 歌词只有 LRCLIB 一个开放源，冷门曲目常无结果；接入更多源之前先评估其许可（见 [docs/scraping.md](docs/scraping.md) §3.1 的取值表）。
- 需要 API Key 的源（TMDB、OMDb）与有反爬的源（咪咕）仍未接入。

## 契约与发布决策（待维护者）

- `epg/window.json` 的 `faces.publishableTiers` 目前包含 `commercial` 与 `community-unlicensed`：是否移出属于发布策略变化，索引与接口（`/v1/sources`、`/v1/coverage`）已下发 `tier` / `license` 供消费方自行过滤。
- 数据契约文档 v1.2 只新增可选字段（`faces.sourceLicense`），schema 标识仍为 `cnepg/…/v1`；若后续需要破坏性改动，按 `docs/data-contract.md` §9 末的规则升 `v2`。

## 测试与仓库卫生

- `.gitignore` 的 `site/` 规则把 `server/tests/fixtures/*/site/` 一并忽略：fixture 的 `checksums.json` 引用的文件从未入库，干净检出上 `cargo test` 的集成测试（`tests/api.rs`、`tests/mcp.rs`、`tests/backup.rs`）会失败。需要加 `.gitignore` 例外后重新提交，或改为测试时生成 fixture。
- `collector/test_cli.py` 的 `test_full_run_without_publish_token` 与 `test_unreachable_source_keeps_old_artifact_and_continues` 在本仓库 HEAD 上即失败（`feed-a` 记 `stale`、`consecutiveFailures` 为 2），尚未修复。

## 可选的后续

- 采集器 Rust 化：统一为单一二进制，去掉对 Python 与 Chromium 的依赖。
- 节目简介 / 分类：契约的可选字段（`desc` / `category` / `rating`）与合并透传已经就位（上游给了就不丢），缺的是稳定上游；有来源时只改适配器与规则，不必改契约。
- 音乐与影视的跨源 ID 映射（MusicBrainz / 豆瓣 / Bangumi 之间）目前只保留各源 id，不做统一实体。
