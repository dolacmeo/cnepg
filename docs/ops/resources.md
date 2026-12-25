# 资源额度与注意事项

> **2026-12-25 起节目单的 Release 归档、`a` 分支与定时发布已停用**，以下相关条目仅作存档；仅镜像发布与本机手工运行仍在用。
> 额度以各服务官方定价页为准，放量前请复核。

## GitHub Release（已停用）

- 单文件上限 2 GB，流量不计费，公开仓库免费。
- 发布用 Actions 自带的 `GITHUB_TOKEN`（`permissions: contents: write`），不需要额外凭据。
- 资产必须经 `uploads.github.com` 上传；`api.github.com` 对资产上传返回 404。
- 历史 Release 已删除；`release_tags.py`、`archive_release.py`、`build_period_release.py` 已移除。
- 日版 bundle 自 v0.2.1 起带 D+1 … D+6 的未来日分片（E-10），`server-data-<yyyymmdd>.tar.gz` 约为原来的 2–3 倍（2026-12-07 实测 1.69 MB → 4.18 MB，文件数 3,175 → 10,703）；这条只影响本地 bundle。

## jsDelivr（已停用，`a` 分支已删除）

- 地址 `https://cdn.jsdelivr.net/gh/dolacmeo/cnepg@a/<路径>`，免费。
- 缓存约 12 小时；单文件上限 20 MB，因此分支上只放单日、按省与按频道的文件。
- 仓库或分支被删除、超过大小限制时文件不可用；它只是加速层，不是存储。

## GitHub Actions

- 公开仓库的托管 runner 免费；arm64 镜像在 runner 上由 QEMU 模拟构建，耗时明显长于 amd64，依赖层走 GHA 缓存（`type=gha`）。
- `release-bin.yml`、`release-weekly.yml` / `release-monthly.yml` / `release-yearly.yml`、`collect.yml` 均已移除。
- 现在只剩 `ci.yml`（push / 手动的单测与红线扫描）与 `images.yml`（镜像构建与推送）。
- 多数节目单上游只有国内网络可达，抓取只能在本机手工运行。

## 镜像仓库

| 仓库 | 地址 | 注意事项 |
|---|---|---|
| GHCR | `ghcr.io/dolacmeo/cnepg-server`、`ghcr.io/dolacmeo/cnepg-collector` | 用仓库自带的 `GITHUB_TOKEN` 推送（`permissions.packages: write`）；发布后到仓库 Packages 把该包设为 public，否则拉取要先 `docker login ghcr.io` |
| Docker Hub | `docker.io/<DOCKERHUB_USERNAME>/cnepg-server`、`…/cnepg-collector` | 需要仓库 Secrets `DOCKERHUB_USERNAME` 与 `DOCKERHUB_TOKEN`；未配置时工作流跳过 Docker Hub 推送并在 job summary 注明；匿名拉取有速率限制 |

## 本机运行

- 采集器每轮运行需要能连通各上游（港澳台源与 GitHub raw 需经代理，`epg/ops.json` 的 `proxy`）。
- `dist/bundle` 保留 30 天、`site/` 与 `dist/collection` 保留 7 天；`tmp/` 与 `data/` 下的缓存随运行清理。
- 计划任务与 `scripts/register_schedule.ps1` 已移除；采集器只手工运行。
