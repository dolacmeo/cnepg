# 路线图

> 状态：执行中 · 2026-12-05（S0 已完成；S1 / S2 大部分落地，剩余项见各节）
> 阶段划分沿用本文；目标拆解、决策门（D-00～D-06）与里程碑判据（M0～M4）以 [goals-plan.md](goals-plan.md) 为准，本文只引用、不重复。可执行清单见 [TODO.md](../TODO.md)。

## 阶段总览

| 阶段 | 交付 | 状态（2026-12-05） | 剩余阻塞 |
|---|---|---|---|
| S0 骨架 | 仓库、文档、数据契约定稿 | ✅ 完成：契约 v1.1 冻结，仓库已有 10+ 次提交 | — |
| S1 打通 | 本仓库管线出片 + 站点骨架（首页 / 列表 / 频道页 / 时间轴） | 🟡 管线与站点首版已通；归档未实跑 | `GITHUB_TOKEN`（G2-10）、Actions 连通性结论（G2-14） |
| S2 完整 | 筛选、搜索、导出、移动端 | 🟡 筛选 / 搜索 / 导出产物已做；移动端与无障碍走查、播放器实导未做 | G1-12、G2-12 验收 |
| S3 扩源 | 港澳台官方源接入（规则层） | ⬜ 可选，对应 TODO §4 COV-01～COV-06 | 渲染型源、许可（B-04） |
| S4 上线 | 部署、CI、监控、归档 | 🟡 调度与 CI 已就位；CF Pages 部署、Release 实发、7 天观察未做 | G1-13、G2-10、B-01 |

## S0 · 骨架（已完成）

- [x] 建立仓库 `dolacmeo/cnepg`（公开）
- [x] 目录结构与 `origin` 远端
- [x] README / plan / data-contract / architecture / sources / roadmap
- [x] 首次提交（`d0f5cda`，2026-12-04）；此后持续提交（2026-12-05 已有 10+ 次）
- [x] 数据契约 v1.1 冻结，配 JSON Schema 与契约测试（G1-03）

## S1 · 打通

**数据侧（原「锚点仓库侧」—— 锚点已移除 EPG 域，节目单改由本仓库产出）**

- [x] `scripts/run_pipeline.py` 11 步：采集 → 对齐 → 按档合并 → `site/` 分片（时间 ISO 8601 `+08:00`），取代原计划的 `gen_epg.py --emit-site`
- [x] 契约测试：`web/test/contract.test.ts` + `web/schema/*.schema.json`（v1.1）
- [x] 每日出片：`scripts/build_bundle.py` 产出 `dist/bundle/<D>/`（窗口 D-1 + D，幂等）
- [ ] 归档到 GitHub Release 并可从归档还原任一天分片（G2-10，需 `GITHUB_TOKEN`）

**站点侧**

- [x] Astro 工程初始化、路由骨架、样式变量与三态主题（G1-04）
- [x] `index.json` 消费 + 频道网格（含无台标 / 无节目降级）（G1-05 / G1-06）
- [x] 频道页 + 时间轴（有数据的天优先加载，当前时刻红线）（G1-07）
- [x] 构建期读取 `public/epg/`（由 `dist/bundle/<D>/site/` 复制）生成 SSG 壳

**验收**：本地打开能看到 CCTV-1 今天的节目，时间轴红线位置正确 —— G1-07 已按此验收勾选（TODO §3.2），`pnpm build` 产物在 `dist/web/`。

## S2 · 完整

- [x] 筛选：媒体类型 × 层级 × 省份 × 有无节目（URL 参数可分享）（G1-06）
- [x] 搜索：`all.json` 懒加载 + 键盘操作 + 拼音首字母（G1-08）
- [x] 导出产物：`guide.xml` 全量、按省子集 `guide-<gb>.xml.gz`、单日 `guide-d0|d1.xml.gz`（G2-12 产物侧）
- [ ] 导出验收：XMLTV 校验 0 错误、TVBox / Kodi 各实导一次（G2-12）
- [ ] 移动端（375px）与无障碍走查（G1-12）
- [x] 每页来源标注与 takedown 入口（G1-09）

## S3 · 扩源（可选）

- [ ] RTHK（字段最规整，先做）
- [ ] 公视 PTS / 华视 CTS / TVB / myTV SUPER / TaiwanPlus
- [ ] 每个源以规则层 YAML 接入并配 fixture 单测；失败不影响其他源

> 对应 TODO §4 COV-01～COV-06；能否进公开分发取决于许可（B-04）。

## S4 · 上线

- [ ] Cloudflare Pages 项目 + 自定义域（可选）（G1-13，D-06）
- [x] 每日自动出片：本机计划任务 03:30 / 11:30（`scripts/daily_run.py`）；GitHub Actions `ci.yml` 定时兜底（D-01）
- [x] 失败告警：非零退出 + 桌面通知 + 日志；连续 2 次失败用上一版 bundle 兜底出站
- [ ] Release 归档实发：日版保留 7 天 + 按月封存（G2-10，需 token）；R2 待凭据（B-01）
- [ ] 上线后 7 天观察：体积、LCP、错误率（M4）

## 里程碑

判据见 [goals-plan.md](goals-plan.md) §6（M0 决策门 / M1 闭环 / M2 质量 / M3 站点 / M4 可持续），此处只记进度：

| 里程碑 | 进度（2026-12-05） |
|---|---|
| M0 决策门 | ✅ D-00～D-06 已按默认采纳 |
| M1 闭环 | 🟡 bundle 已产出（`dist/bundle/2026-12-05/`）；归档未实跑；「连续 3 天成功」尚未起算 |
| M2 质量 | 🟡 按档合并已上线、重叠 0；`daysShortOfHalfDay` 712（判据为较 625 降 ≥30%，尚未达成）；XMLTV 校验未做 |
| M3 站点 | 🟡 本地构建可检索全部出片频道；线上未部署；性能预算未实测 |
| M4 可持续 | ⬜ 待 M1 完成后起算 |
