# 资源额度与注意事项

分发、归档、构建与镜像发布全部使用免费额度。额度以各服务官方定价页为准，放量前请复核。

## GitHub Release（归档与分发）

- 单文件上限 2 GB，流量不计费，公开仓库免费。
- 发布用 Actions 自带的 `GITHUB_TOKEN`（`permissions: contents: write`），不需要额外凭据。
- 资产必须经 `uploads.github.com` 上传；`api.github.com` 对资产上传返回 404。
- 每个 Release 附带 `checksums.json`；日 / 周 / 月版分别保留最近 7 / 4 / 12 个，年版与 `latest` 长期保留（`scripts/release_tags.py`）。
- 周 / 月版附带 `server-data-<起>-<止>.tar.gz`（内部布局，把各日版的那份包并集去重）：月版体积约等于一个月的分片总量，仍远低于 2 GB 单文件上限，但会明显增加周期发布的资产体积与上传时间。
- 日版 bundle 自 v0.2.1 起带 D+1 … D+6 的未来日分片（E-10），`server-data-<yyyymmdd>.tar.gz` 约为原来的 2–3 倍（2026-12-07 实测 1.69 MB → 4.18 MB，文件数 3,175 → 10,703）；周期版会按日版并集同步增大，仍在单文件上限内。
- 避免把 Release 当作 CDN 使用：面向公众的访问经 jsDelivr 或由服务端接入，Release 只作归档源。

## jsDelivr（`a` 分支加速）

- 地址 `https://cdn.jsdelivr.net/gh/dolacmeo/cnepg@a/<路径>`，免费。
- 缓存约 12 小时；单文件上限 20 MB，因此分支上只放单日、按省与按频道的文件。
- 仓库或分支被删除、超过大小限制时文件不可用；它只是加速层，不是存储。

## GitHub Actions

- 公开仓库的托管 runner 免费；arm64 镜像在 runner 上由 QEMU 模拟构建，耗时明显长于 amd64，依赖层走 GHA 缓存（`type=gha`）。
- `release-bin.yml` 的程序包 artifact 保留 90 天，归档时取最近一次成功构建的产物。
- `release-weekly.yml` / `release-monthly.yml` 现在还要逐日读取日版的 `server-data-*.tar.gz` 并重新打包内部布局，单次运行时间较此前增加；仍应在工作流的 90 分钟超时内，放量后需复核。
- `collect.yml` 的缓存与日志 artifact 保留 14 天。
- 多数节目单上游只有国内网络可达，日常抓取在本机进行，Actions 只做归档与周期版合并。

## 镜像仓库

| 仓库 | 地址 | 注意事项 |
|---|---|---|
| GHCR | `ghcr.io/dolacmeo/cnepg-server`、`ghcr.io/dolacmeo/cnepg-collector` | 用仓库自带的 `GITHUB_TOKEN` 推送（`permissions.packages: write`）；发布后到仓库 Packages 把该包设为 public，否则拉取要先 `docker login ghcr.io` |
| Docker Hub | `docker.io/<DOCKERHUB_USERNAME>/cnepg-server`、`…/cnepg-collector` | 需要仓库 Secrets `DOCKERHUB_USERNAME` 与 `DOCKERHUB_TOKEN`；未配置时工作流跳过 Docker Hub 推送并在 job summary 注明；匿名拉取有速率限制 |

## 本机运行

- 采集器每轮运行需要能连通各上游（港澳台源与 GitHub raw 需经代理，`epg/ops.json` 的 `proxy`）。
- `dist/bundle` 保留 30 天、`site/` 与 `dist/collection` 保留 7 天；`tmp/` 与 `data/` 下的缓存随运行清理。
- 计划任务用 `scripts/register_schedule.ps1` 注册，Windows 下以 `pythonw.exe` 运行。
