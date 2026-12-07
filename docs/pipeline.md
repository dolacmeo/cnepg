# 采集管线

本文说明从抓取到归档的步骤、数据流、质量门、产物布局与调度。采集器的命令行用法与 Docker 运行见 [collector/README.md](../collector/README.md)，整体设计见 [architecture.md](architecture.md)。

## 1. 每日链路

```
scripts/daily_run.py（计划任务 cnepg-daily-0330 / cnepg-daily-1130）
  ├─ scripts/run_pipeline.py        抓取 → 对齐 → 合并出片 site/（含搜索索引 all.json）→ 质检 → 导出 XMLTV（§2 的步骤表）
  ├─ scripts/check_quality.py       质量门（A1–A9 硬断言，非零即停）
  ├─ scripts/build_bundle.py        dist/bundle/<D>/（窗口 D-1 + D，幂等）
  ├─ scripts/apply_corrections.py   与前一日归档比对，追加修正版本（append-only）
  ├─ scripts/publish_bundle_branch.py  转成对外布局并推送 a 分支 → archive.yml 自动归档
  └─ scripts/archive_release.py     归档到 GitHub Release（日版、latest、旧标签改名、滚动清理）
```

所有脚本在仓库根目录运行，Python 3.10+，只用标准库（有 pyyaml + jsonschema 时用完整实现，否则回退到标准库子集）；可选依赖清单见 [requirements.txt](../requirements.txt)。频道名录锚点仓库 cnrtinfos 默认在 `../cnrtinfos`，可用环境变量 `CNRTINFOS_PATH` 指定；本地没有检出时按
`CNRTINFOS_CDN@CNRTINFOS_REF`（默认 `https://cdn.jsdelivr.net/gh/dolacmeo/cnrtinfos@20261206`）回落到公开产物，
缓存落在 `tmp/cnrtinfos/<ref>/`（见 [collector/anchor.py](../collector/anchor.py)）。

退出码（采集器与 `daily_run.py` 一致）：**0** 成功；**2** 参数或预检失败；**3** 抓取或合并失败；**4** 质量门失败；**5** bundle 失败；**6** 归档失败（不阻断已推送的数据）；**7** 修正链路失败；**9** 数据分支推送失败（`daily_run.py`）。

`daily_run.py` 把连续失败次数记在 `tmp/schedule-state.json`；失败时发送桌面通知（Windows）并写 `logs/daily-<D>.log`。代理按 `epg/ops.json` 的 `proxy` 配置，只在端口可达时注入 `HTTPS_PROXY` / `HTTP_PROXY`。

## 2. 步骤表（`scripts/run_pipeline.py`）

```bash
python scripts/run_pipeline.py [--from N] [--only NAME] [--skip-fetch]
```

`--from N` 从第 N 步开始，`--only NAME` 只跑名字匹配的步骤，`--skip-fetch` 跳过所有联网步、只用已有 `tmp/` 与 `data/raw/` 产物重新出片。任一步失败即停止（退出码 3）；标注为可选的步骤失败只告警。每步的输出追加到 `logs/pipeline-<D>.log`，状态写 `tmp/pipeline-state.json`。

| # | 步名 | 脚本 | 联网 | 作用 |
|---|---|---|---|---|
| 1 | cnrtv_media | `scripts/cnrtv_media_all.py` | 是 | 枚举电台之家媒体页 → `tmp/cnrtv-media-all.json` |
| 2 | cnrtv_regions | `scripts/cnrtv_enumerate_regions.py` | 是（可选） | 扫地区页补媒体页漏掉的电台 → `tmp/cnrtv-extra-stations.json` |
| 3 | cnrtv_batch | `scripts/adapters/cnrtv_batch.py` | 是 | 逐台解析周表 → `tmp/cnrtv-all.json` |
| 4 | align | `scripts/align_channels.py` | 否 | 按 cnrtinfos 规范对齐电台频道 → `rules/cnrtv-channel-map.tsv` |
| 5 | cntv | `scripts/adapters/cntv_tv.py` | 是 | 央视网电视节目单 → `tmp/cntv-tv.json` |
| 6 | cnr | `scripts/adapters/cnr.py` | 是 | 央广网广播周表 → `tmp/cnr-weekly.json` |
| 7 | csztv | `scripts/adapters/csztv.py` | 是 | 苏州广电节目单 → `tmp/csztv-tv.json` |
| 8 | tvmao | `scripts/adapters/tvmao_tv.py` | 是 | 电视猫电视节目单 → `tmp/tvmao-tv.json` |
| 9 | rules | `scripts/exec_rules.py --feed … --force-fetch` | 是 | 按 `rules/rules/<feed>.yaml` 抓取规则源（港澳台、部分省级台、社区 XMLTV 等）→ `data/raw/<feed>/<D>.json` |
| 10 | crosscheck | `scripts/crosscheck_kuke31.py` | 否 | 社区 XMLTV 与适配器产物对拍，供合并时决定是否补位 |
| 11 | build | `scripts/build_unified.py` | 按需 | 按档合并出片 `site/`（`d/`、`ch/`、`index.json`、`manifest.json`；字段按 [data-contract.md](data-contract.md) §4 / §6） |
| 12 | search | `scripts/build_search_index.py` | 否 | 搜索索引 `site/all.json`（随 bundle 与 `a` 分支的 `s.json` 分发） |
| 13 | quality | `scripts/check_quality.py` | 否 | 质量门 A1–A9 |
| 14 | xmltv | `scripts/export_xmltv.py` | 否 | 导出 `dist/guide.xml` |
| 15 | xmltv-dtd | `scripts/validate_xmltv.py dist/guide.xml --dtd` | 否 | 结构校验 + XMLTV 官方 DTD 校验 |

缓存：`tmp/cnrtv-cache/`、`tmp/tvmao-cache/`（TTL 见 `epg/ops.json`）与 `tmp/exec-cache/<feed>/`（规则源，TTL 见规则的 `runtime.cache_ttl`）。规则执行器在 `tmp/pipeline-state.json` 的 `ok` 不为 true 时视为管线仍在运行而不发请求（`--force-fetch` 越过，`--offline` 永不联网）。

## 3. 合并

`scripts/merge_sources.py` 以「频道 × 日」为单位合并：

- 对该日有数据的源里，`priority` 数字最小者为主源，主源的档全部保留；相邻档重叠时裁到下一档开始。
- 其余源按 `priority` 升序补缺：只有起点落在缺口里的档才会补进来，并带 `"padded": "<feed>"`。
- 同一起点多源标题不同时，`priority` 小者胜，并写一条到 `data/conflicts/<D>.tsv`。
- `merge.fill_only` 的源只补位不作主源；`merge.crosscheck` 的源只在对拍报告通过的频道日补位。
- 不插值、不补造节目。
- 可选字段（`desc` / `category` / `rating`）随档保留：主源的档原样带出，补位的档也带上该源给出的值；空值不落盘、不写 `null`。

优先级、是否可分发、是否只补位以 `rules/rules/<feed>.yaml` 的 `merge` 段为准。

## 4. 质量门（`scripts/check_quality.py`）

对 `site/` 逐分片断言，任一失败即非零退出，结论只看退出码：

| 断言 | 内容 |
|---|---|
| A1 | `schema` 为 `cnepg/programmes/v1`，`id` / `date` / `timezone` / `source` 齐全 |
| A2 | 时间可解析且带 `+08:00` 偏移 |
| A3 | `programmes` 按 `s` 单调递增且无重叠 |
| A4 | `e > s` |
| A5 | `title` 为非空字符串 |
| A6 | 有节目单的分片档数大于 0（不写空文件） |
| A7 | 单分片 gzip 后不超过 25 MiB（`--max-gzip-bytes`） |
| A8 | `manifest.coverage.channelsWithProgrammes`、`index.json` 的频道数与 `ch/` 文件数三方一致 |
| A9 | 单文件不超过 25 MiB，目录不超过 500 MiB（`--max-dir-mb`） |

```bash
python scripts/check_quality.py [--site site] [--report-only]
```

## 5. 产物与布局

### 内部布局（`dist/bundle/<D>/`）

服务端读取的格式，窗口为 D-1 + D；随日版 Release 以 `server-data-<yyyymmdd>.tar.gz` 发布（顶层目录 `<D>/`）。
周 / 月版另以 `server-data-<起>-<止>.tar.gz` 追加内部布局包：把周期内各日版的那份包原样并入一个归档（顶层目录各为 `<D>/`，
同一路径以后发布的日版为准），解压到同一父目录后 `CNEPG_BUNDLE_DIRS` 指向父目录即可逐日载入历史，用于冷启动与迁移。

bundle 的 `site/d/` 除窗口 D-1 与 D 外，还会带 D+1 … D+6 的未来日分片（E-10）：`build_bundle.py` 从根 `site/` 里存在分片的未来日期取，只写公开面、且只限窗口里已有数据的频道；`manifest.json` 的 `futureDays` 列出这些日期，`ch/<id>.json` 的 `days` 条目带 `future: true`。这些分片**不进** `coverage.json`、`corrections.json`，也不改 `window`（归档语义仍是 D-1 + D）。

| 路径 | 内容 |
|---|---|
| `manifest.json` | 窗口、来源、覆盖、分发面、版本 |
| `coverage.json` | attempted / withDataAnyFace / publishable / bySourceChannels / bySourceProgrammes / uncovered；`faces` 含 `publishableTiers`、`sourceTier`、`sourceLicense`（源侧许可原文） |
| `checksums.json` | bundle 内全部文件的 sha256 |
| `corrections.json`（及 `corrections-v<n>.json`、`manifest-v<n>.json`） | 相对上一版归档的差异；修正版本 append-only |
| `guide-d0.xml.gz` · `guide-d1.xml.gz` | 当日 / 前一日 XMLTV |
| `guide-<gb>.xml.gz` | 按省（市）XMLTV 子集 |
| `site/index.json` · `site/ch/` · `site/d/<date>/<id>.json` | 契约分片（见 [data-contract.md](data-contract.md)）；`site/d/` 可含 D+1 … D+6 的未来日（E-10） |
| `site/all.json` | 搜索索引 `cnepg/search/v1`（管线第 12 步生成；随 bundle 分发，服务端 `/v1/search` 直接使用） |
| `conflicts-d0.tsv` · `release.json` | 当日冲突台账 · 归档信息 |

非分发面来源的分片只写入 `dist/collection/<D>/site/`，本地保留，不归档。

幂等复核：`python scripts/build_bundle.py --date <D> --check` 会把 bundle 重建到临时目录并逐文件比对。比对时用已归档 bundle 的 `generatedAt` 作为 `now/next` 的判定时刻，因此跨时段跑也不会因为「此刻播的节目变了」而误报差异。

### 对外布局（`a` 分支与 Release 资产）

`scripts/publish_bundle_branch.py` 推送前把内部布局转换为对外布局，`archive_release.py` 归档时用同一套转换，因此两个入口的资产一致：

| 路径 | 来源 |
|---|---|
| `e.xml.gz` · `e.xml` | `guide-d0.xml.gz`（当日） |
| `e-1.xml.gz` | `guide-d1.xml.gz`（前一日） |
| `p-<gb>.xml.gz` | `guide-<gb>.xml.gz`（只在 `a` 分支） |
| `a.json` | `site/index.json` |
| `s.json` | `site/all.json` |
| `c/<id>.json` | `site/ch/<id>.json` |
| `d/<date>/<id>.json` | `site/d/<date>/<id>.json`（含未来日分片，见上） |
| `coverage.json` · `manifest.json` · `corrections.json` | 同名文件 |
| `checksums.json` | 按对外布局重新计算：除本文件外每个文件的 sha256 |

推送前先按内部布局的 `checksums.json` 复核源数据，不符则不推送。分支里同时保留 `.github/workflows/archive.yml` 与归档脚本，归档逻辑与推送的数据布局属于同一版本。

`s.json`（`site/all.json`）由管线第 12 步生成，bundle 与 `a` 分支都带着它；服务端的 `CNEPG_SEARCH_INDEX` 只用于补「不含 `all.json` 的旧 bundle」或再叠加一份全库名录。

## 6. XMLTV 校验

`scripts/validate_xmltv.py` 先做结构校验（根元素 `<tv>`、`<channel id>` 唯一且有 `<display-name>`、`<programme>` 的 start / stop 格式与先后、channel 引用已声明、`<title>` 非空、频道内时间升序），`--dtd` 时再用 XMLTV 官方仓库的 `xmltv.dtd` 校验。DTD 缓存在 `tmp/dtd/xmltv.dtd`，有缓存则离线可用，没有缓存时才联网下载；网络不可用且无缓存时打印警告并跳过 DTD 校验。周 / 月 / 年版合并后的 XMLTV 同样经 DTD 校验后才上传。

```bash
python scripts/validate_xmltv.py <file.xml|.xml.gz> [--dtd]
```

## 7. 调度

| 入口 | 时间 | 作用 |
|---|---|---|
| 计划任务 `cnepg-daily-0330` → `scripts/daily_run.py --slot 0330` | 每天 03:30（Asia/Shanghai） | 补全前一天（D-1）的节目单，生成 D-1 的修正版本 |
| 计划任务 `cnepg-daily-1130` → `scripts/daily_run.py --slot 1130` | 每天 11:30 | 刷新当天（D）午后与晚间档 |
| `.github/workflows/archive.yml` | `a` 分支有推送时；也可手动触发 | 创建日版与 `latest` Release、附带程序包、旧标签改名、滚动清理 |
| `release-weekly.yml` / `release-monthly.yml` / `release-yearly.yml` | 北京时间每周一 00:10 / 每月 1 日 00:20 / 每年 1 月 1 日 00:30；也可手动指定日期 | 运行 `build_period_release.py` 合并周 / 月 / 年版 |
| `release-bin.yml` | main 上 `server/**`、`rules/**` 变化时；也可手动触发 | 构建三平台 `cnepg-server` 程序包并保存 90 天 |
| `collect.yml` | 仅手动触发 | 在 runner 上构建采集器镜像并运行完整采集（供能连通全部上游的环境使用） |
| `ci.yml` | push 到 main、每日定时、手动 | 静态编译、单元测试、红线扫描，以及海外 runner 对各上游的连通性检查 |

计划任务用 `scripts/register_schedule.ps1` 注册或注销（`-Unregister`）。Windows 下任务以 `pythonw.exe` 运行，避免控制台事件中断子进程。

窗口契约（运行时刻、归档窗口、采集天数、分发面、保留策略）集中在 `epg/window.json`，运行参数（缓存 TTL、代理、保留天数）集中在 `epg/ops.json`。
