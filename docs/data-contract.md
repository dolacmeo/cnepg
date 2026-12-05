# 数据契约：`cnepg/site/v1`

> 状态：**v1.1 已冻结**（2026-12-04 晚）。生成端为本仓库 `scripts/build_bundle.py`（bundle 内 `site/`）与 `scripts/build_search_index.py`（`all.json`）；锚点仓库不再承担 `--emit-site`（其 EPG 域已移除）
> 版本：v1.1 · 2026-12-04（v1 → v1.1 变更见 §10；站点须同时兼容 v1 与 v1.1 一个发布周期）

本站只消费**分片 JSON**，不解析 XMLTV，也不做二次建库。本文件定义 `epg/site/` 目录的全部文件、字段与生成规则。

## 1. 为什么分片

| 指标 | 单文件方案 | 分片方案 |
|---|---|---|
| 715 频道 × 7 天体积 | 25–30MB | 首屏 150–250KB |
| 首屏可用性 | 不可接受 | 1 次请求 |
| 缓存粒度 | 整天失效 | 按频道/日期失效 |
| 增量更新 | 重下全量 | 只变当天 |

## 2. 目录结构

```
epg/site/
  manifest.json              # 版本、生成时间、文件数与校验和
  index.json                 # 首页：全部频道 + now/next
  all.json                   # 搜索索引（扁平）
  d/<YYYY-MM-DD>/<id>.json   # 单频道单日节目单
  ch/<id>.json               # 频道详情（含可用日期）
```

命名约束：

- `<id>` 必须是 cnrtinfos `channels.json` 中存在的 `id`，形如 `cctv1.cn`。
- `<YYYY-MM-DD>` 为 `Asia/Shanghai` 日期。
- 文件一律 UTF-8、无 BOM、LF 换行、4 空格缩进不强制（建议压缩输出 + 服务端 gzip）。

## 3. `manifest.json`

```json
{
  "schema": "cnepg/site/v1",
  "sourceSchema": "cnrtinfos/epg/v1",
  "generatedAt": "2026-12-04T03:00:00+08:00",
  "timezone": "Asia/Shanghai",
  "days": ["2026-12-04", "2026-12-05", "2026-12-06"],
  "files": { "index": 1, "all": 1, "channel": 712, "day": 4984 },
  "coverage": {
    "channels": 2124,
    "withProgrammes": 712,
    "bySource": { "cntv-zh": 7983 }
  }
}
```

`coverage.channels` 是全库频道数（2,124），`withProgrammes` 是有节目单的频道数。两者必须分开呈现——这是本站诚实度的核心指标。

## 4. `index.json`

首屏唯一必需文件。只含 `now` / `next` 两个节目，不含完整节目单。

```json
{
  "schema": "cnepg/site/v1",
  "generatedAt": "2026-12-04T03:00:00+08:00",
  "timezone": "Asia/Shanghai",
  "days": ["2026-12-04", "2026-12-05", "2026-12-06"],
  "channels": [
    {
      "id": "cctv1.cn",
      "number": "0000000001",
      "name": "CCTV-1 综合",
      "mediaType": "tv",
      "level": "central",
      "province": "北京",
      "gb": "110000",
      "logo": "/logos/x256/0000000001.png",
      "now":  { "s": "2026-12-04T19:00:00+08:00", "e": "2026-12-04T19:30:00+08:00", "title": "新闻联播" },
      "next": { "s": "2026-12-04T19:30:00+08:00", "e": "2026-12-04T20:00:00+08:00", "title": "天气预报" }
    },
    {
      "id": "cctv2.cn",
      "number": "0000000002",
      "name": "CCTV-2 财经",
      "mediaType": "tv",
      "level": "central",
      "province": "北京",
      "gb": "110000",
      "logo": null,
      "now": null,
      "next": null
    }
  ]
}
```

字段说明：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string | 是 | 锚点唯一 ID，永不变 |
| `number` | string | 是 | 10–11 位台号 |
| `name` | string | 是 | 展示名（港澳台用 `nameHans`） |
| `mediaType` | `tv` / `radio` | 是 | 媒体类型 |
| `level` | `central` / `province` / `city` / `county` / `overseas` | 是 | 层级 |
| `province` | string | 是 | 省级名称（`region.province`） |
| `gb` | string | 是 | 6 位行政区划码 |
| `logo` | string / null | 是 | 站点内相对路径；无台标为 null |
| `now` / `next` | object / null | 是 | 当前/下一档；无节目单为 null |

`now` 与 `next` 的判定由生成端完成（按 `generatedAt` 落点），客户端不再计算，避免时钟漂移导致两端不一致。若 `generatedAt` 距浏览时刻超过 6 小时，客户端应显示「数据可能已过期」提示。

## 5. `d/<date>/<id>.json`

```json
{
  "schema": "cnepg/programmes/v1",
  "id": "cctv1.cn",
  "date": "2026-12-04",
  "timezone": "Asia/Shanghai",
  "source": "cntv-zh",
  "programmes": [
    { "s": "2026-12-04T00:51:00+08:00", "e": "2026-12-04T01:21:00+08:00", "title": "今日说法-2026-218" },
    { "s": "2026-12-04T01:21:00+08:00", "e": "2026-12-04T02:03:00+08:00", "title": "生活早参考-特别节目（生活圈）2026-329" }
  ]
}
```

- 时间一律 ISO 8601 带偏移（`+08:00`），**禁止** `12/01/2026 00:51:00` 这类本地化字符串。
- `programmes` 按 `s` 升序，允许跨零点（`e` 可落到次日）。
- `title` 保留原始节目名，不做「第 N 集」归一化——归一化属展示层。
- `source` 是合并后该日的主源 id（`cntv-zh` / `hmt-rthk` / 社区源 id），用于页脚标注。
- 可选字段 `desc` / `category` / `rating`：有则带上，无则省略，不要写 null。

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
  "province": "北京",
  "gb": "110000",
  "logo": "/logos/x256/0000000001.png",
  "frequencies": [],
  "days": [
    { "date": "2026-12-04", "count": 34, "source": "cntv-zh" },
    { "date": "2026-12-05", "count": 32, "source": "cntv-zh" }
  ],
  "brochure": false
}
```

`days` 同时也是「哪天有数据」的索引，客户端据此决定要不要请求 `d/` 分片。`frequencies` 仅广播有值，沿用锚点结构（`band` / `value` / `city`）。

## 7. `all.json`（搜索索引）

扁平数组，控制体积（目标 < 400KB）：

```json
{
  "schema": "cnepg/search/v1",
  "items": [
    ["cctv1.cn", "0000000001", "CCTV-1 综合", "tv|central|110000", "cctv1 央视一套 中央电视台综合频道", "cctv1"],
    ["cctv2.cn", "0000000002", "CCTV-2 财经", "tv|central|110000", "cctv2 央视二套", "cctv2"]
  ]
}
```

数组位置固定：`[id, number, name, facets, aliases, pinyin]`。`facets` 用 `|` 连接 `mediaType|level|gb`；`aliases` 空格连接；`pinyin` 为全拼首字母（可选，无则空串）。

用数组而非对象是为了压体积：2,124 条 × 约 120 字节 ≈ 250KB。

## 8 生成规则（本仓库 `scripts/build_bundle.py`；锚点不再承担 `--emit-site`）

```
guide.json (cnrtinfos/epg/v1)
  ├── 时间字符串 → ISO 8601 +08:00
  ├── 按 (id, date) 切分 → d/
  ├── 按 id 汇总 days → ch/
  └── channels + now/next → index, all
```

约束：

1. **幂等**：同一输入两次生成，除 `generatedAt` 外字节一致。
2. **不写空文件**：某频道某日无节目，不生成 `d/` 分片。
3. **原子性**：先写临时目录，全部成功后再整体替换，避免半套数据上线。
4. **校验和**：`manifest.json` 可加 `sha256` 汇总，站点启动时可选校验。

## 9. 站点侧约定

- 所有路径以 `/` 开头，直接 `fetch`，不加构建期依赖。
- `index.json` 缓存 `max-age=300`；`d/` 与 `ch/` 缓存 `max-age=3600, stale-while-revalidate=86400`。
- 数据缺失时降级：`logo` 为 null 用首字占位图；`now` 为 null 显示「暂无节目单」并链到频道页。
- 契约变更必须升版本号（`cnepg/site/v2`），站点同时兼容 N 与 N-1 一整个发布周期。

## 9a `index.json` v1.1 新增字段（bundle 内）

```json
{ "schema": "cnepg/site/v1", "generatedAt": "2026-12-04T11:30:00+08:00", "timezone": "Asia/Shanghai",
  "days": ["2026-12-03", "2026-12-04"], "window": { "D": "2026-12-04", "days": ["2026-12-03", "2026-12-04"] },
  "coverage": { "registryChannels": 2124, "channelsWithProgrammes": 102 },
  "channels": [ { "id": "cctv1.cn", "number": "0000000001", "name": "CCTV-1 综合", "mediaType": "tv",
                  "level": "central", "province": "中央", "gb": "000000", "logo": "/logos/x256/0000000001.webp",
                  "now": { "s": "…", "e": "…", "title": "…" }, "next": null } ] }
```

- `window`：本 bundle 锚定的 D 与两天窗口；`days` 只列窗口内有分片的日期。
- `coverage.registryChannels`（全库）与 `channelsWithProgrammes`（本 bundle）必须分开呈现。
- `channels[]` **只含 publishable 源**（D-02），按 `number` 再 `id` 排序；`now`/`next` 由生成端按 `generatedAt` 计算，客户端不重算；`generatedAt` 距浏览时刻 >6h 时客户端标「数据可能已过期」。
- `logo`：`/logos/x256/<台号>.webp`，锚点无 raw 台标时为 `null`（客户端用首字占位）。
- `ch/<id>.json` v1.1：`days[].source` 标明每日来源；新增 `status`、`gb`、`logo`。`d/<date>/<id>.json` 不变（v1）。

## 9b `all.json` v1.1

```json
{ "schema": "cnepg/search/v1", "count": 2124, "withProgrammes": 102,
  "items": [ ["cctv1.cn", "0000000001", "CCTV-1 综合", "tv|central|000000", "CCTV1 央视一套 …", "cctvzh"] ] }
```

`items` 位置数组同 v1 §7；`pinyin` 为全拼首字母（pypinyin），无则空串。`count` 必须等于锚点频道总数。

## 10 v1 → v1.1 变更清单（2026-12-04）

| # | 变更 | 兼容策略 |
|---|---|---|
| 1 | `index.json` 新增 `window`、`coverage` | v1 客户端忽略未知字段 |
| 2 | `index.channels[]` 新增 `gb`、`logo`、`now`、`next`；缺台标为 `null` | `null` 当「无台标」 |
| 3 | `index.channels[]` 只含 publishable 源 | 站点必须显式展示 `coverage` 两个数字 |
| 4 | `ch/<id>.json` 新增 `status`、`gb`、`logo`、`days[].source` | 可选字段 |
| 5 | `all.json` 由裸数组改为 `{schema,count,withProgrammes,items}` | 客户端先判 `Array.isArray` |
| 6 | `manifest.json` 改为 bundle 清单（`cnepg/bundle/v1`） | 站点读 `index.json.coverage`，不依赖 manifest |

契约测试：`web/test/contract.test.ts` + `web/schema/*.json` 对 bundle 内 `index.json` / `all.json` / `ch` / `d` 逐类校验。