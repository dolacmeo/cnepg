# TODO

未完成事项。已完成的各项工作不在此列出。

## 定时运行与发布

- 周 / 月 / 年版的首次定时运行验证：`release-weekly.yml`、`release-monthly.yml`、`release-yearly.yml` 尚未经历过一次完整的定时触发，需在首个周期结束后核对标签、资产与 `missingDays`。
- Docker Hub 发布：在仓库 Secrets 配置 `DOCKERHUB_USERNAME` 与 `DOCKERHUB_TOKEN`，并确定命名空间。
- 月版 Release 中改名前遗留文件的清理：旧标签 `archive-<YYYY-MM>` 改名为 `m<yyyymm01>` 后，Release 内改名前上传的资产需要确认已清除。
- 采集器镜像 arm64 版本在 Actions 上的构建确认：QEMU 模拟构建耗时长，需以实际运行结果为准。
- 按省份的节目单文件（`p-<gb>.xml.gz`）是否加入日版 Release：目前只在 `a` 分支。

## 音乐与影视元数据采集

- 音乐与影视元数据采集的后续工作，见 [docs/scraping.md](docs/scraping.md)。

## 可选的后续

- 采集器 Rust 化：统一为单一二进制，去掉对 Python 与 Chromium 的依赖。
- 节目简介等更丰富的信息依赖上游：有稳定来源后再扩展数据契约。（台标已由 cnrtinfos 覆盖：`logoCdn` 指向其公开产物，
  见 `collector/anchor.py`；站点侧取消了对本地 `/logos/` 目录的硬依赖。）
