# 数据契约（v1.3）

> 版本记录
> - **v1.3（2026-12-07）**：bundle 可带未来日分片（E-10）：`site/d/` 可出现 D+1…D+6，`ch/<id>.json` 的 `days` 条目可带可选 `future: true`，`manifest.json` 增可选 `futureDays`；归档窗口、`coverage.json`、`corrections.json` 与 `index.json` 的 `window` 不变。只增可选内容，schema 标识仍为 `v1`。
> - **v1.2（2026-12-07）**：根目录 `site/`（`scripts/build_unified.py`）补齐 §4 / §6 的契约字段，与 bundle 内的 `site/`（`scripts/build_bundle.py`）同构；新增 §10 `coverage.json`（`cnepg/coverage/v1`）说明与可选字段 `faces.sourceLicense`。本版只**新增可选字段**，消费方忽略未知字段即不受影响，因此 schema 标识仍为 `v1`；破坏性变更仍按 §9 末的规则升 `cnepg/…/v2`。
> - **v1.1**：新增 `logoCdn`（台标绝对地址，按 `CNRTINFOS_REF` 锁定）。

本文定义采集器产出的分片 JSON 的全部文件、字段与生成规则。消费方是服务端（接入 bundle 内的 `site/`）与归档（Release 资产、`a` 分支文件）；两者都只消费分片 JSON，不解析 XMLTV，也不做二次建库。生成端为 `scripts/build_unified.py`（`site/`）、`scripts/build_search_index.py`（`all.json`）与 `scripts/build_bundle.py`（bundle 内的 `site/` 与清单文件）；两个 `site/` 生成端共用 `scripts/site_common.py` 拼装频道字段。

| schema | 文件 |
|---|---|
| `cnepg/programmes/v1` | `d/<date>/<id>.json` 单频道单日节目单 |
| `cnepg/channel/v1` | `ch/<id>.json` 频道详情 |
| `cnepg/site/v1` | `index.json` 频道清单、`manifest.json` |
| `cnepg/search/v1` | `all.json` 搜索索引 |
| `cnepg/bundle/v1` · `cnepg/checksums/v1` · `cnepg/release/v1` | bundle 的 `manifest.json`、`checksums.json`、`release.json` |

## 1. 为什么分片

完整节目单是一个很大的 XML；按「频道 × 日」切片后，单次请求只取需要的那一天，缓存按频道与日期失效，更新时只重传变化的日期。完整多日节目单仍以 XMLTV 形式随 Release 分发（`e*.xml.gz`）。

## 2. 目录结构

```
site/（或 bundle 内的 site/）
  manifest.json                 版本、生成时间、覆盖
  index.json                    频道清单（含 now / next）
  all.json                      搜索索引
  d/<YYYY-MM-DD>/<id>.json      单频道单日节目单
  ch/<id>.json                  频道详情（含可用日期）
```

命名约束：

- `<id>` 必须是 cnrtinfos 频道名录中存在的 `id`，形如 `cctv1.cn`。
- `<YYYY-MM-DD>` 为 `Asia/Shanghai` 日期。
- 文件一律 UTF-8、无 BOM、LF 换行；同一输入两次生成，除 `generatedAt` 外字节一致。

两处 `site/` 同构：仓库根的 `site/` 是采集器的中间产物（`scripts/build_unified.py` 直接产出，随后由 `build_search_index.py` 补 `all.json`），bundle 内的 `site/` 是归档版本（`scripts/build_bundle.py` 按窗口裁剪并重算 `now` / `next`）。两者共用 `scripts/site_common.py` 拼装频道字段，因此 §4 / §6 的字段在两边一致；差别只在**范围**（根 `site/` 含全部已采日期，bundle 只含 D-1 与 D）与**分发面**（bundle 只含 publishable 源）。

## 3. `manifest.json`

```json
{
  "schema": "cnepg/site/v1",
  "generatedAt": "<ISO 8601，+08:00>",
  "timezone": "Asia/Shanghai",
  "days": ["<YYYY-MM-DD>", "..."],
  "futureDays": ["<YYYY-MM-DD>", "..."],
  "coverage": { "channelsWithProgrammes": 0, "bySource": { "<feed>": 0 } },
  "merge": { "ruleSources": { "<feed>": { "priority": 0, "publishable": true, "fillOnly": false, "inOutput": 0 } } }
}
```

`coverage.channelsWithProgrammes` 是有节目单的频道数，必须与 `index.json` 的频道数和 `ch/` 文件数一致（质量门 A8）。全库频道数（规范频道）与有节目单的频道数分开呈现，见 `coverage.json`。

`futureDays`（可选，v1.3）是本 bundle 额外带的未来日（D+1 … D+6，见 §5 的未来日分片）；它**不进**归档窗口，也不影响 `coverage` 与 `corrections`。老消费方忽略该字段即可。

## 4. `index.json`

只含每个频道的 `now` / `next` 两个节目，不含完整节目单。

```json
{
  "schema": "cnepg/site/v1",
  "generatedAt": "<ISO 8601，+08:00>",
  "timezone": "Asia/Shanghai",
  "days": ["<YYYY-MM-DD>", "..."],
  "window": { "D": "<YYYY-MM-DD>", "days": ["<D-1>", "<D>"] },
  "coverage": { "registryChannels": 0, "channelsWithProgrammes": 0 },
  "channels": [
    {
      "id": "cctv1.cn", "number": "0000000001", "name": "CCTV-1 综合",
      "mediaType": "tv", "level": "central", "province": "中央", "gb": "000000",
      "logo": "/logos/x256/0000000001.webp",
      "logoCdn": "https://cdn.jsdelivr.net/gh/dolacmeo/cnrtinfos@20261206/images/channels/x256/0000000001.webp",
      "now":  { "s": "<ISO 8601>", "e": "<ISO 8601>", "title": "新闻联播" },
      "next": { "s": "<ISO 8601>", "e": "<ISO 8601>", "title": "天气预报" }
    },
    { "id": "cctv2.cn", "number": "0000000002", "name": "CCTV-2 财经", "mediaType": "tv",
      "level": "central", "province": "中央", "gb": "000000", "logo": null, "now": null, "next": null }
  ]
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string | 是 | 规范频道 id，永不变 |
| `number` | string | 是 | 台号 |
| `name` | string | 是 | 展示名 |
| `mediaType` | `tv` / `radio` | 是 | 媒体类型 |
| `level` | `central` / `province` / `city` / `county` / `overseas` | 是 | 层级 |
| `province` | string | 是 | 省级名称 |
| `gb` | string | 是 | 6 位行政区划码（中央级为 `000000`） |
| `logo` | string / null | 是 | 台标路径（站点内相对路径）；无台标为 `null` |
| `logoCdn` | string / null | 否 | 台标绝对地址（cnrtinfos 公开产物，按 `CNRTINFOS_REF` 锁定）；无台标或未启用回落为 `null` |
| `now` / `next` | object / null | 是 | 当前 / 下一档；无节目单为 `null` |

- `window`：bundle 锚定的 D 与两天窗口；`days` 只列窗口内有分片的日期。根 `site/` 的 `window.D` 是生成当日、`window.days` 是全部有分片的日期。
- bundle 可以额外带未来日分片（§5），但 `index.json` 的 `days` / `window` 与各频道 `now` / `next` 仍只按归档窗口计算——未来日只出现在 `site/d/` 与 `ch/<id>.json` 的 `days`（`future: true`）。
- 每个频道的可用日期不放在 `index.json`（避免与 `ch/` 重复），见 §6 的 `days`。
- `coverage.registryChannels`（全库频道数）与 `channelsWithProgrammes`（有节目单的频道数）必须分开呈现。
- `now` / `next` 由生成端按 `generatedAt` 计算，消费方不重算；`generatedAt` 距当前超过 6 小时，消费方可据此提示数据可能过期。

## 5. `d/<date>/<id>.json`

```json
{
  "schema": "cnepg/programmes/v1",
  "id": "cctv1.cn",
  "date": "<YYYY-MM-DD>",
  "timezone": "Asia/Shanghai",
  "source": "cntv-zh",
  "programmes": [
    { "s": "<ISO 8601>", "e": "<ISO 8601>", "title": "今日说法" },
    { "s": "<ISO 8601>", "e": "<ISO 8601>", "title": "生活早参考", "padded": "<feed>" }
  ]
}
```

- 时间一律 ISO 8601 带偏移（`+08:00`），禁止本地化时间字符串。
- `programmes` 按 `s` 升序，允许跨零点（`e` 可落到次日）；跨零点的档归起始日。
- `title` 保留原始节目名，不做归一化。
- `source` 是合并后该日的主源 id。
- 可选字段 `desc` / `category` / `rating`：有则带上，无则省略，不写 `null`；合并层（`scripts/merge_sources.py`）逐档透传，主源与补位档都一样。
- 由次优先源补位的档带 `padded: "<feed>"`（补位来源的 id）；补不上的缺口保留为缺口。
- **未来日分片（v1.3，E-10）**：bundle 的 `site/d/` 除窗口两天外，还可含 D+1 … D+6 的日期（有上游前瞻数据的源才有，见 `manifest.futureDays`）。这些分片只用于前瞻展示，不进 `coverage.json` / `corrections.json`，不改变 `window`；同一频道也可在 `ch/<id>.json` 的 `days` 里看到对应条目（带 `future: true`）。

## 6. `ch/<id>.json`

```json
{
  "schema": "cnepg/channel/v1",
  "id": "cctv1.cn",
  "number": "0000000001",
  "name": "CCTV-1 综合",
  "aliases": ["CCTV1", "央视一套", "中央电视台综合频道"],
  "mediaType": "tv",
  "level": "central",
  "status": "active",
  "province": "中央",
  "gb": "000000",
  "logo": "/logos/x256/0000000001.webp",
  "logoCdn": "https://cdn.jsdelivr.net/gh/dolacmeo/cnrtinfos@20261206/images/channels/x256/0000000001.webp",
  "frequencies": [],
  "days": [
    { "date": "<YYYY-MM-DD>", "count": 34, "source": "cntv-zh" },
    { "date": "<YYYY-MM-DD>", "count": 32, "source": "cntv-zh" }
  ]
}
```

`days` 是「哪天有数据」的索引，`source` 标明每日的主源；消费方据此决定是否请求 `d/` 分片。`frequencies` 仅广播有值，沿用 cnrtinfos 的结构（`band` / `value` / `city`）。v1.3 起，D+1 … D+6 的未来日条目带可选 `future: true`（与 `manifest.futureDays` 对应），归档窗口内的条目不带该字段。

## 7. `all.json`（搜索索引）

```json
{
  "schema": "cnepg/search/v1",
  "count": 0,
  "items": [
    ["cctv1.cn", "0000000001", "CCTV-1 综合", "tv|central|000000", "CCTV1 央视一套 中央电视台综合频道", "cctvzh"]
  ]
}
```

数组位置固定：`[id, number, name, facets, aliases, pinyin]`。`facets` 用 `|` 连接 `mediaType|level|gb`；`aliases` 空格连接；`pinyin` 为全拼首字母（pypinyin），无则空串。`count` 等于规范频道总数。用数组而非对象是为了压缩体积。

## 8. 生成规则

```
各源原始节目单（data/raw/<feed>/<D>.json、tmp/*.json）
  ├── 时间字符串 → ISO 8601 +08:00
  ├── 按 (id, date) 合并 → d/
  ├── 按 id 汇总 days → ch/
  └── channels + now/next → index.json，全部频道 → all.json
```

1. **幂等**：同一输入两次生成，除 `generatedAt` 外字节一致。
2. **不写空文件**：某频道某日无节目，不生成 `d/` 分片。
3. **原子性**：先写临时目录，全部成功后再整体替换。
4. **校验和**：bundle 的 `checksums.json`（`cnepg/checksums/v1`）列出 bundle 内全部文件的字节数与 sha256；`index.json` 按归一化后的内容计算。

## 9. 消费方约定

- 时间以带偏移的 ISO 8601 为准，消费方不重新解释时区。
- 服务端对 `/v1/*` 响应带 `ETag` / `Cache-Control`：列表类接口的 `max-age` 由 `CNEPG_CACHE_TTL_SECS` 决定，`/v1/now-next` 由 `CNEPG_NOW_NEXT_TTL_SECS` 决定，节目单与 XMLTV 由 `CNEPG_PROGRAMMES_TTL_SECS` 决定并附带 `stale-while-revalidate=86400`。
- 数据缺失时的降级：`logo` 为 `null` 表示无台标；`now` 为 `null` 表示暂无节目单。
- 台标两个字段并存：`logo` 是站点内相对路径（本地已镜像时才给），`logoCdn` 是 cnrtinfos 公开产物上的绝对地址，
  与 `CNRTINFOS_REF` 同一个不可变标签。消费方优先用 `logoCdn`（不依赖本站是否拷贝了图片），没有再用 `logo`；
  两者都为 `null` 表示该频道确实没有台标（cnrtinfos 名录里 `logos-*.json` 的 `missing`）。
- 频道名录由 [collector/anchor.py](../collector/anchor.py) 取用：本地 `CNRTINFOS_PATH` 优先，缺失时按
  `CNRTINFOS_CDN@CNRTINFOS_REF` 拉 `min/cnrtinfos.json` 并缓存到 `tmp/cnrtinfos/<ref>/`。
- 契约变更必须升版本号（`cnepg/…/v2`），消费方同时兼容当前与上一版一个发布周期。

## 10. `coverage.json`（`cnepg/coverage/v1`）

bundle 根目录的 `coverage.json` 与 `manifest.json` 一起归档，描述「本窗口尝试了哪些频道、各源出了多少」。服务端入库后经 `GET /v1/coverage` 下发。

```json
{
  "D": "<YYYY-MM-DD>",
  "window": ["<D-1>", "<D>"],
  "attempted": 0, "withDataAnyFace": 0, "publishable": 0, "strippedPadded": 0,
  "bySourceChannels": { "<feed>": 0 },
  "bySourceProgrammes": { "<feed>": 0 },
  "faces": {
    "publishableTiers": ["official"],
    "sourceTier": { "<feed>": "official" },
    "sourceLicense": { "<feed>": "版权归 …" }
  },
  "uncovered": ["<id>"],
  "collectionOnly": ["<id>"]
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `faces.publishableTiers` | string[] | 是 | 本 bundle 视为可公开分发的层级（`epg/window.json` 的 `faces.publishableTiers`） |
| `faces.sourceTier` | object | 是 | 各源层级（`official` / `community-authorized` / `community-unlicensed` / `commercial`） |
| `faces.sourceLicense` | object | 否 | 各源自行声明的许可原文（`rules/sources.tsv` 的 `license` 列）；未登记或为 `-` 的源不出现 |
| `bySourceChannels` / `bySourceProgrammes` | object | 是 | 各源在本窗口出的频道数 / 档数 |
| `uncovered` | string[] | 是 | 本窗口完全没有数据的规范频道 |
| `collectionOnly` | string[] | 是 | 只有非 publishable 源有数据、因此只进收集面的频道 |

`faces.sourceLicense` 是 v1.2 新增的可选字段：老 bundle 没有它时服务端按空表处理，`GET /v1/sources` 的 `license` 与 `GET /v1/coverage` 的 `faces.sourceLicense` 回落为 `null` / `{}`。`license` 只做原文透传，服务端不做许可判定。
