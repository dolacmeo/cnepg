# 采集 → 对齐 → 合并 → 出片：可复跑管线

> 状态：可跑通 · 2026-12-05（首次全量出片：1,368 频道 / 161,457 档 / 11 天）
> 所有步骤在 `D:/Project/cnepg` 下执行，Python 3.10+（本机 3.15），只用标准库；锚点仓库默认 `../cnrtinfos`，可用环境变量 `CNRTINFOS_PATH` 指定。

## 1. 每日链路

```
scripts/daily_run.py（计划任务 cnepg-daily-0330 / cnepg-daily-1130）
  ├─ scripts/run_pipeline.py       采集 → 对齐 → 合并出片 site/ → 质检 → dist/guide.xml（§2 的 11 步）
  ├─ scripts/check_quality.py      质量门（硬断言，非零即停）
  ├─ scripts/build_bundle.py       dist/bundle/<D>/（窗口 D-1 + D，幂等）
  ├─ scripts/apply_corrections.py  昨日回扑：与已归档 bundle 比对，追加修正版本（append-only）
  └─ scripts/archive_release.py    归档到 GitHub Release（日版保留 7 天 + 月封存；缺 GITHUB_TOKEN 时只打印计划）
```

退出码：0 成功；3 管线失败；4 质量门失败；5 bundle 失败；6 归档失败（不阻断出站）；7 修正链路失败。连续 ≥2 次失败 → 用上一版 bundle 的 `site/` 覆盖 `public/epg/` 兜底出站。GitHub Actions（`.github/workflows/ci.yml`）按 D-01 只做兜底与校验。

## 2. 步骤（`scripts/run_pipeline.py`，11 步）

| # | 步名 | 脚本 | 联网 | 作用 | 耗时（2026-12-04 首次全量） |
|---|---|---|---|---|---|
| 1 | cnrtv_media | `scripts/cnrtv_media_all.py` | 是 | 枚举 cnrtv 媒体页（211 页 / 986 台）→ `tmp/cnrtv-media-all.json` | 约 3 分 45 秒 |
| 2 | cnrtv_regions | `scripts/cnrtv_enumerate_regions.py` | 是 | 扫地区页补媒体页漏掉的台（+97）→ `tmp/cnrtv-extra-stations.json` | 约 5 分 45 秒 |
| 3 | cnrtv_batch | `scripts/adapters/cnrtv_batch.py` | 是 | 逐台解析 7 天周表（986 台，成功 975，129,317 档）→ `tmp/cnrtv-all.json` | 约 15 分钟（日志：950/986 时累计 866 秒） |
| 4 | align | `scripts/align_channels.py` | 否 | 按 cnrtinfos 规范对齐 → `rules/cnrtv-channel-map.tsv`（1,083 行） | 0.1 秒 |
| 5 | cntv | `scripts/adapters/cntv_tv.py` | 是 | 央视网电视节目单（85 频道 / 8,905 档）→ `tmp/cntv-tv.json` | 约 1 分 30 秒 |
| 6 | cnr | `scripts/adapters/cnr.py` | 是 | 央广网官方周表（14 套）→ `tmp/cnr-weekly.json` | 约 3 秒 |
| 7 | csztv | `scripts/adapters/csztv.py` | 是 | 苏州广电（4 频道 / 403 档）→ `tmp/csztv-tv.json` | 约 1 秒 |
| 8 | tvmao | `scripts/adapters/tvmao_tv.py` | 是 | 电视猫 718 频道 / 7 天（约 5,026 次请求，685 台有数据）→ `tmp/tvmao-tv.json` | 约 32 分钟 |
| 9 | build | `scripts/build_unified.py` | 按需 | 用 `tmp/` 产物按档合并出片 `site/`（`d/` 分片 + `ch/` + `index.json` + `all.json`）；仅对未缓存的 cnrtv 页按需抓取 | 约 1 分钟 |
| 10 | quality | `scripts/check_quality.py` | 否 | 质量门：A1–A9 硬断言 + 指标打印 | 约 2.3 秒 |
| 11 | xmltv | `scripts/export_xmltv.py` | 否 | 导出 `dist/guide.xml` | 约 2.5 秒 |
| 12 | xmltv-dtd | `scripts/validate_xmltv.py dist/guide.xml --dtd` | 否 | 结构校验 + XMLTV 官方 DTD 校验（`tmp/dtd/xmltv.dtd` 缓存，无缓存才联网；离线且无缓存时告警跳过） | 约 0.5 秒 |

- 用法：`python scripts/run_pipeline.py [--from N] [--only NAME] [--skip-fetch]`。`--skip-fetch` 跳过所有联网步，只用 `tmp/` 产物重新出片（约 1–2 分钟）。任一步失败即停止，退出码 3。
- 耗时口径：首次全量于 2026-12-04 23:29:20 启动、00:28:37 结束（约 59 分钟）。步 1–3、5–9 取各步产物落盘时间与上一步结束时间之差（`logs/pipeline-2026-12-04.log` 另有步 3 的累计秒数）；步 4、10、11 取 2026-12-05 复跑时 `tmp/pipeline-state.json` 记录的 `secs`。
- 每步 stdout/stderr 追加到 `logs/pipeline-<D>.log`，状态与秒数写 `tmp/pipeline-state.json`。
- 缓存：`tmp/cnrtv-cache/`（TTL 26 分钟）、`tmp/tvmao-cache/`（TTL 1,440 分钟），见 `epg/ops.json`。

## 3. 产物（2026-12-05）

| 路径 | 内容 | 入库 |
|---|---|---|
| `rules/sources/<feed>.yaml` → `rules/sources.tsv` | 源登记 v2：一源一 YAML ×31 + JSON Schema，TSV 由 YAML 反向生成 | 是 |
| `rules/rules/<feed>.yaml` | 规则层：频道映射 / 时间解析 / 字段映射 / 合并优先级（5 个已通源） | 是 |
| `rules/cnrtv-channel-map.tsv` | 1,083 行对齐表（exact 385 / synonym 239 / manual 19 / review 1 / excluded 439） | 是 |
| `epg/coverage-by-province.tsv` · `epg/uncovered-channels.tsv` · `epg/gaps-province.md` | 按省账 / 未覆盖清单 / 缺口工单（2026-12-04 19:07 版） | 是 |
| `site/` | 统一分片：1,368 频道 / 7,489 个 `d/` 日分片 / 161,457 档 / 11 天 / 15.77 MiB；`index.json` 297,241 B、`all.json` 210,343 B | 否（生成物） |
| `dist/guide.xml` | XMLTV 全量导出，21,814,363 B（≈20.8 MiB，未压缩） | 否（生成物） |
| `dist/bundle/<D>/` | 日归档单元（窗口 D-1 + D）：`manifest.json`、`coverage.json`、`checksums.json`、`corrections.json`、`conflicts-d0.tsv`、`guide-d0|d1.xml.gz`、按省 `guide-<gb>.xml.gz`、`release.json`、`site/`（公开面 97 频道；首版 332 文件 / 1.21 MB） | 否（生成物） |
| `dist/collection/<D>/site/` | 仅收集面（非 publishable）的窗口内分片，本地保留，不归档 | 否 |
| `data/probe/<日期>/` · `data/conflicts/<D>.tsv` | 源探测证据 / 每日同档冲突台账 | 探测证据入库；冲突台账随 bundle 归档 |
| `public/epg/` | 由 `dist/bundle/<D>/site/` 复制，供 `astro build` 读取 | 否（gitignore） |

## 4. 数据契约

分片 JSON 的例子（单频道单日，键为 cnrtinfos 的 channel_id）：

```json
{ "schema": "cnepg/programmes/v1", "id": "zgzs.cn", "date": "2026-12-04",
  "timezone": "Asia/Shanghai", "source": "cnrtv-cn",
  "programmes": [{"s": "2026-12-04T00:00:00+08:00", "e": "2026-12-04T00:30:00+08:00", "title": "档案揭秘"}] }
```

- 时间一律 ISO 8601 带 `+08:00`；
- 跨零点归起始日；
- 源表重叠裁剪到下一档开始（manifest 记 `overlapsClipped`）；
- 缺口由次优先源补位时逐档标 `padded: <feed>`，同档冲突写 `data/conflicts/<D>.tsv`，不静默择一。

站点侧全部文件与字段见 [data-contract.md](data-contract.md)（v1.1，已冻结）。

## 5. 当前质量基线（2026-12-05，`site/manifest.json` 与 `dist/bundle/2026-12-05/coverage.json`）

| 指标 | 值 |
|---|---|
| 出片频道 | **1,368 / 2,124 = 64.4%** |
| 节目总量（11 天） | **161,457**（按源：cnrtv-cn 86,651 / tvmao-zh 49,503 / sxrtv-cn 5,708 / cntv-zh 8,905 / rthk-hk 2,792 / ximalaya-radio 2,431 / kuke31-xmltv 1,210 / 其余见 manifest） |
| 窗口内（D-1 + D） | 有数据频道 1,309（按源计：cnrtv 607 / tvmao 606 / cntv 85 / cnr 8 / csztv 4）；节目 52,444 档 |
| 展示天数 | 11 天（2026-11-30 → 12-10，随上游可得）；归档窗口只取 D-1 + D |
| 合并 | 按档合并（per-slot）：补位档 116 / 补位频道日 96 / 同档冲突 2,351 |
| 平均日覆盖率 | meanDayCoverage **85.55%** |
| 重叠 | 0（`overlapsClipped: true`） |
| 缺口 | manifest `daysWithGaps` 2,014；`check_quality.py` 计 gaps 6,254 |
| 日覆盖低于 50% 的日子 | **712** |
| 公开面（D-02） | 132 频道（官方源：cntv-zh / cnr-cn / csztv-cn / rthk-hk / tvb-hk / pts-tw / cts-tw / mytvsuper-hk / gdtv-cn / hebtv-cn / sxrtv-cn）；已剔除非公开源的补位档 |
| XMLTV 导出 | 1,368 频道 / 161,457 档 / 21,814,363 B |

## 6. 已知边界

- 广播：cnrtv 覆盖省级台全覆盖、地市台约 55%、县台基本没有；
- 规范内无数据的频道记入 `coverage.json` 的 `uncovered`（不算失败）；`epg/uncovered-channels.tsv` 仍是 2026-12-04 19:07 的旧账；
- 电视：央视网 85 + 电视猫 606 + 苏州官方 4（窗口内按源计，去重后并入上表 1,316）；
- 官方电视站多为 JS 渲染，能静态解析的目前只有苏州；
- 来源：广播 cnrtv-cn + cnr-cn，电视 cntv-zh + csztv-cn + tvmao-zh；港澳台与更多省级台待规则层接入（TODO §4）。
