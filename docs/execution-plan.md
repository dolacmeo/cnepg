# 执行计划 · S0–S4

> 状态：**已被 [goals-plan.md](goals-plan.md) 取代**（存档，原文只读）· 2026-12-05
> **定位已变更**：项目当前阶段是 EPG 源收集与数据统一（见 `docs/epg-sources-plan.md`），本文件的展示层计划降为下游阶段。
> 依据：对锚点仓库 C:/Projects/cnrtinfos（HEAD 6b720b5，2026-12-04）与本站文档的逐项实测比对。
> 本文件是 docs/plan.md（定位）与 docs/roadmap.md（里程碑）之间的执行层：只写「先做什么、怎么算完成、卡在哪」。

> **已被取代（2026-12-05）**：本文件是 2026-12-04 的执行层草案，其基线（「本站代码 0 行、git 零提交」「锚点 `--emit-site` 不存在」）与阶段计划均已过时——管线、bundle、调度与 Astro 站点已经跑通，仓库已有 10+ 次提交。现行口径以 [goals-plan.md](goals-plan.md)（目标、决策门 D-00～D-06、里程碑 M0～M4）与 [TODO.md](../TODO.md) 为准；本文按「原件只读」原则保留原文，不再更新。注意：下文 §3 的 D-01～D-07 是当时的编号，与 goals-plan §4 的 D-00～D-06 不是同一组决策。

## 1. 实测基线

| 项 | 实测值 | 来源 |
|---|---|---|
| 频道总数 | 2,124（tv 1,114 / radio 1,010） | dist/cnrtinfos.json |
| 有节目单的频道 | 80（映射 82） | epg/guide.json stats |
| 覆盖天数 | 3 天（feeds.tsv cntv days=3） | epg/guide.json days |
| 节目条数 | 7,983，单一来源 cntv-zh | epg/guide.json stats.bySource |
| 时间格式 | 已是 ISO 8601 +08:00（start / stop） | epg/guide.json |
| 台标 | raw/ 1,435 张（PNG 1,424 + SVG 11）；x256/ = 0 张（只有 .gitkeep） | images/channels/ |
| 无台标频道 | 689 | 锚点 TODO.md |
| 层级分布 | 中央 96 / 省 594 / 市 1,426 / 县 8 | dist/cnrtinfos.json |
| 省级单元 | 35 个（含中央、香港、澳门、台湾） | 同上 region.province |
| channels.min.json 字段 | 仅 id/number/name/mediaType/level/gb，无 region.province、无 aliases | 同上 |
| gb 语义 | 频道自身行政区码（市台是 130100），中央 = 000000 | 同上 |
| --emit-site | gen_epg.py 无此参数；锚点 TODO.md 也无此任务 | scripts/gen_epg.py / TODO.md |
| 聚合站状态 | tvmao-zh 已在 feeds.tsv 标 pilot（7 天） | epg/feeds.tsv |
| 本站代码 | 0 行；git 零提交 | git log |

## 2. 必须修正的文档偏差

| # | 现有说法 | 实测 | 处理 |
|---|---|---|---|
| 1 | plan.md §6.3：guide.json 是 12/01/2026 00:51:00 本地化字符串，需转 ISO | 已是 ISO 8601 +08:00 | 删掉该约束；--emit-site 的重点从时间转换改为切片 + 补字段 |
| 2 | README / plan.md §1：7 天节目单 | A 级源只有 3 天；7 天只来自 tvmao（C 级，公开禁用） | 首期口径改 3 天，7 天挂 S5（港澳台 adapter） |
| 3 | data-contract.md §4：logo 指向 /logos/x256/ | x256/ 为空，且它依赖人工抠图（锚点 L5-01，agent 不做） | 台标改由本站构建期从 raw/ 转 256 WebP |
| 4 | data-contract.md §4：province / gb 为省级 | min.json 无 province；gb 是频道级行政区码 | emit 端读 dist/cnrtinfos.json 取 region；/province/<gb>/ 按 gb 前两位 + 0000 归并，中央单列 |
| 5 | plan.md §4：依赖锚点 --emit-site | 锚点仓库里不存在该任务 | 见 D-05：本站先自建 data-build，锚点后续收编 |
| 6 | data-contract.md 全篇：默认 guide.json 全部可发布 | tvmao-zh 已 pilot，其数据属 C 级 | 契约增加 publishable 白名单过滤 + CI 扫描（禁 tvmao / tvsou） |
| 7 | README：广播频率也看节目单 | 1,010 个广播频道零节目单 | 广播页首期只做名录，显式「暂无节目单」 |
## 3. 待决决策（含建议默认）

| ID | 决策 | 建议默认 | 影响 |
|---|---|---|---|
| D-01 | EPG 源策略 | A 官方源 + B 社区源；按 source 白名单发布 | 覆盖率与合规底线 |
| D-02 | 公开度 | 允许收录，robots.txt 排除 /data/ 与 /epg/ | sitemap 与 CF 缓存策略 |
| D-03 | 域名 | 先用 cnepg.pages.dev | 上线成本 |
| D-04 | 台标来源 | 本站构建期从锚点 raw/ 转 256 WebP，不等 x256/ | 解锁 S2 视觉 |
| D-05 | 分片由谁产出 | 本站自建 data-build（读 guide.json + cnrtinfos.json），锚点侧后续收编 | 决定 S1 能否开工 |
| D-06 | 数据分发通道 | 锚点 CI 出 Release asset（artifact 需鉴权且 14 天过期） | 决定每日构建取数方式 |
| D-07 | 节目单天数 | 首期 3 天 | 决定首页与频道页文案 |

## 4. 阶段计划

| 阶段 | 内容 | 人日 | 完成判据 |
|---|---|---|---|
| S0 收尾 | 首次提交、7 条文档偏差落改、schema/site.v1.json | 0.5 | git log 有首个提交；schema 校验通过 |
| S1 数据接通 | scripts/data-build.ts：3 个输入 -> site/ 分片；fixture 快照 + 契约测试 | 1.5 | 本地跑出 manifest/index/all/ch/d，2,124 条对得上 |
| S2 骨架 | Astro + Svelte 岛；/ /tv/ /radio/ /province/ /channel/<id>/ | 2.5 | 本地可看 CCTV-1 三天时间轴，红线位置正确 |
| S3 完整 | 筛选、搜索、XMLTV 导出、移动端、来源标注 | 2.5 | 首屏 < 80KB gzip；375px 无横向滚动 |
| S4 上线 | CF Pages、每日定时构建、失败告警、覆盖率日志 | 1 | 线上可访问，覆盖度明示 |
| S5 扩源（可选） | 港澳台 5 adapter（锚点侧） | 3–5 | 任一 adapter 有 fixture 单测 |
| 合计 | | 8–10（不含 S5） | |

> 比 roadmap.md 的 12–19 人日下调：偏差 #1 抹掉了时间转换，D-05 抹掉了跨仓库等待。

## 5. 关键路径与 MVP-0

关键路径：D-05 定案 -> data-build 跑通 -> 站点才有数据。在 D-05 定案前，契约字段不应冻结。

MVP-0（约 1 小时，纯本地，不写站点代码）：用一次性脚本把 guide.json 切成 index.json + 1 个 d/ 分片，反推契约字段，验证 now/next 落点、跨零点、无节目降级三件事，再回头冻结 data-contract.md。

## 6. 风险增补

| 风险 | 说明 | 缓解 |
|---|---|---|
| 覆盖长期偏低 | 2,124 个频道只有 80 个有节目（3.8%） | 首页明示「有节目单 80 / 共 2,124」，按覆盖率排序推荐 |
| 契约过早冻结 | 字段没经过真实数据反推 | 先跑 MVP-0 |
| 无提交历史 | 当前 6 份文档未提交，覆盖即不可恢复 | 第一步先 commit |
| 聚合站数据混入 | tvmao-zh 已 pilot | emit 端硬过滤 + CI 扫描 |
| 上游仅 3 天 | 观众周五看不到周一 | 时间轴只渲染有数据的天并标注「暂无」 |

## 7. 下一步（按序）

1. 提交现有 6 份文档（消除不可恢复风险）。
2. 拍板 D-04 / D-05 / D-06 / D-07（台标来源、数据产出归属、分发通道、天数）。
3. 跑 MVP-0，用真实数据反推契约，再落改文档与 TODO。
