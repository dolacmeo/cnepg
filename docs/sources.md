# 来源策略

本文说明节目单来源的分级、采信规则、许可注意事项，以及源登记文件 `rules/sources/<feed>.yaml` 的字段与新增源的步骤。规则文件（怎么取数）见 [architecture.md](architecture.md#3-源与规则解耦)。

## 1. 分级

每个源在 `channel_tier` 里归入一层，`origin` 标明是否为播出机构自办：

| 层级（`channel_tier`） | 定义 | `origin` | 代表源 |
|---|---|---|---|
| 官方 `official` | 播出机构自有站点、官方 JSON / XML 接口 | `broadcaster` | 央视网 `cntv-zh`、央广网 `cnr-cn`、苏州广电 `csztv-cn`、广东 `gdtv-cn`、河北 `hebtv-cn`、山西 `sxrtv-cn`；港澳台 `rthk-hk` / `tvb-hk` / `mytvsuper-hk` / `pts-tw` / `cts-tw` |
| 商业 `commercial` | 商业站、聚合站，无再分发许可 | `aggregator` | 电视猫 `tvmao-zh`、喜马拉雅 `ximalaya-radio`、搜视 `tvsou-zh` |
| 社区 `community` | 社区项目维护的 XMLTV 或配置 | `aggregator` | 电台之家 `cnrtv-cn`、`kuke31-xmltv`、`ccsh-iptv-xmltv`、`laozhang-xmltv` |

## 2. 采信规则

**收集面**：不设门槛。任何匿名可访问的源都可以抓取、入库，但必须逐条登记许可、robots 与备注。

**合并**：同一频道同一天多源有数据时按 `priority`（数字小者优先）合并；官方源优先于商业与社区源；补位的档带 `padded` 标记；不插值、不补造节目。

**分发面**：对外归档包含哪些源由 `epg/window.json` 的 `faces.publishableTiers` 决定，当前公开归档包含全部已收集的源；`coverage.json` 的 `faces.sourceTier` 与 `faces.sourceLicense` 按源标注层级与许可原文（`sources.tsv` 的 `license` 列），服务端经 `GET /v1/sources`、`GET /v1/coverage` 下发，消费方可据此筛选。

**红线**：

- 不抓取需要登录、验证码、签名或破解的源；这类源登记为 `status: rejected` 或 `excluded`，不投入适配器。
- 不绕过 robots；例如电视猫的 robots 禁止 `/data/` 与 `/js/`，只取 `/program/`。
- 只取节目单元数据：不下载媒体、不取播放地址，渲染型源在取数时拦截全部媒体请求。
- 上游改版导致规则或适配器失败时，宁可缺数据也不回退到来路不明的源。

## 3. 许可注意事项

- `license` 字段写明许可或版权备注；未声明的写 `null`，不得臆造。该字段原文透传到 `coverage.json.faces.sourceLicense` 与接口，服务端不做许可判定，由消费方按需过滤。
- `sources.tsv` 里 `license` 为 `-` 的源不会出现在 `faces.sourceLicense` 中（`-` 表示表内空值）。
- 商业源与未声明许可的社区源，节目单版权归原权利人；对外分发时在 `DISCLAIMER.md` 声明并保留通知删除通道。
- 每个源登记 `probe`（探测记录说明；探测输出只在本机保留，不入库）与 `note`，便于核对来源与变更原因。
- 台标、节目简介等附带内容的权利归原权利人，本仓库只做识别用途的整理。

## 4. 源登记文件 `rules/sources/<feed>.yaml`

一源一文件，是该项源信息的唯一事实来源；`rules/sources.tsv` 由 `scripts/gen_sources_tsv.py` 从全部 YAML 反向生成，勿手改。字段契约见 `rules/schema/source.schema.json`，前 13 个字段对应生成的 TSV 列。

| 字段 | 取值 | 说明 |
|---|---|---|
| `feed_id` | 小写字母 / 数字 / 连字符 | 源唯一标识，必须与文件名（不含 `.yaml`）一致 |
| `name` | string | 源名称 |
| `channel_tier` | `official` / `commercial` / `community` | 分层 |
| `origin` | `broadcaster` / `aggregator` / `null` | 播出机构自办或聚合站；`null` 仅用于尚未归类的参考条目 |
| `adapter` | string / `null` | 抓取适配器标识；`null` 表示无（配置型、未接入，或走规则层） |
| `url` | string / `null` | 上游地址或地址模板（`{date}` / `{code}` 占位符） |
| `days` | 整数 / `null` | 上游可得的节目天数；0 = 当前拿不到；`null` = 不适用 |
| `coverage` | string | 覆盖情况（频道数、档数等） |
| `priority` | 整数 | 合并优先级，数字小者优先 |
| `status` | `pilot` / `candidate` / `pending` / `reference` / `rejected` / `excluded` | `pilot` 参与合并；`candidate` 已验证待启用；`pending` 就绪未启用或受限；`reference` 只作参考不抓取；`rejected` 已否决；`excluded` 停用 |
| `license` | string / `null` | 许可 / 版权备注；生成 `rules/sources.tsv` 的 `license` 列，并随 bundle 的 `coverage.json` 的 `faces.sourceLicense` 下发（`/v1/sources`、`/v1/coverage`） |
| `probe` | string / `null` | 探测记录文件名或分组名 |
| `note` | string | 人工备注 |
| `runtime.cors` | boolean / `null` | 上游是否允许浏览器跨域直连；`null` = 未探测（见 `corsNote`） |
| `runtime.render` | boolean（默认 `false`） | 是否需要浏览器渲染才能取得节目数据 |
| `runtime.throttleMs` | 整数（默认 300） | 请求间隔 |
| `runtime.corsNote` | string | `cors` 取值的依据 |

示例：

```yaml
feed_id: rthk-hk
name: 香港电台 RTHK
channel_tier: official
origin: broadcaster
adapter: rthk
url: "https://www.rthk.hk/timetable/main_timetable/{date}"
days: 7
coverage: "13 频道（电视 5 + 广播 8）"
priority: 2
status: pilot
license: 版权归 RTHK
probe: rthk-hk.json
note: JSON 包 HTML；T+6 仍有表
runtime:
  cors: null
  render: false
  throttleMs: 300
  corsNote: 未探测
```

## 5. 新增一个源

1. 新建 `rules/sources/<feed>.yaml`，`status` 先填 `candidate`；运行 `python scripts/gen_sources_tsv.py` 校验并生成 `rules/sources.tsv`。
2. 新建 `rules/rules/<feed>.yaml`（契约 `rules/schema/rule.schema.json`）：频道映射、请求计划、取数方式、时间解析、字段映射、合并策略与运行参数；复杂源改为在 `adapter` 填 Python handler 模块名并实现 `scripts/adapters/<name>.py`。
3. 用 `python scripts/exec_rules.py --check`、`--dry-run` 与 `--feed <feed>` 验证规则与取数结果；有同源适配器时用 `scripts/diff_rules_vs_adapters.py` 对拍。
4. 把 `--feed <feed>` 加进 `scripts/run_pipeline.py` 的 `rules` 步骤，跑通合并与质量门。
5. 把 `status` 改为 `pilot`；需要进入分发面时在 `epg/window.json` 的 `faces.sourceTier` 登记层级并确认 `publishableTiers` 包含该层级。

详细步骤见 [architecture.md](architecture.md#新增或替换一个源)。
