# TODO

未完成事项。已完成的各项工作不在此列出。

## 定时运行与发布

- ~~周 / 月 / 年版定时运行验证~~：定时发布已下线（2026-12-25），相关 workflow 与脚本已移除。
- Docker Hub 发布：在仓库 Secrets 配置 `DOCKERHUB_USERNAME` 与 `DOCKERHUB_TOKEN`，并确定命名空间（镜像发布仍保留）。
- 采集器镜像 arm64 版本在 Actions 上的构建确认：QEMU 模拟构建耗时长，需以实际运行结果为准。

## 音乐与影视元数据采集

- 音乐 `cnepg/music/v2` 已接歌词（LRCLIB）与封面来源 / 许可（Cover Art Archive）；`--contract v1` 保留一个发布周期，到期后删除 v1 产出分支。
- 影视仍是 `cnepg/video/v1`：若需要封面来源与许可，按音乐 v2 的方式升 `cnepg/video/v2`。
- 歌词只有 LRCLIB 一个开放源，冷门曲目常无结果；接入更多源之前先评估其许可（见 [docs/scraping.md](docs/scraping.md) §3.1 的取值表）。
- 需要 API Key 的源（TMDB、OMDb）与有反爬的源（咪咕）仍未接入。

## 契约与发布决策（待维护者）

- ~~`v0.2.1` 打 tag / 发 Release~~：公开分发已停用，`release-bin` 与 EPG Release 链路已移除；如需发布软件本身，另行走独立的 GitHub Release 流程。

- `epg/window.json` 的 `faces.publishableTiers` 目前包含 `commercial` 与 `community-unlicensed`：是否移出属于发布策略变化，索引与接口（`/v1/sources`、`/v1/coverage`）已下发 `tier` / `license` 供消费方自行过滤。
- 数据契约文档 v1.2 只新增可选字段（`faces.sourceLicense`），schema 标识仍为 `cnepg/…/v1`；若后续需要破坏性改动，按 `docs/data-contract.md` §9 末的规则升 `v2`。


## 可选的后续

- 采集器 Rust 化：统一为单一二进制，去掉对 Python 与 Chromium 的依赖。
- 节目简介 / 分类：契约的可选字段（`desc` / `category` / `rating`）与合并透传已经就位（上游给了就不丢），缺的是稳定上游；有来源时只改适配器与规则，不必改契约。
- 音乐与影视的跨源 ID 映射（MusicBrainz / 豆瓣 / Bangumi 之间）目前只保留各源 id，不做统一实体。
