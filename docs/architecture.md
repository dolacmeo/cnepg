# 架构与信息架构

> 状态：执行中 · 2026-12-05（§1 数据流已按本仓库管线与 D-00 更新；其余章节为设计约定，实现以 `src/` 为准）

## 1. 总体

本仓库同时承担两件事：**采集出片**（`scripts/` 的 Python 管线，G2）与**建站**（Astro 静态站，G1）。锚点仓库 cnrtinfos 只提供频道名录与台标原图，不再产出节目单（其 EPG 域与 `--emit-site` 已移除）。

```
上游节目单（cntv-zh · cnr-cn · csztv-cn · tvmao-zh · cnrtv-cn）
        │
        ▼
scripts/run_pipeline.py（11 步：枚举 → 抓取 → 对齐 → 按档合并 → site/ 分片 → 质检 → dist/guide.xml）
        │
        ▼
scripts/check_quality.py（硬断言，非零即阻断后续出站）
        │
        ▼
scripts/build_bundle.py ──▶ dist/bundle/<D>/      窗口 D-1 + D：manifest / coverage / checksums /
        │                    │                     guide-d0|d1.xml.gz / guide-<gb>.xml.gz / site/
        │                    │ site/ 复制          dist/collection/<D>/ 只放仅收集面的分片（不归档）
        │                    ▼
        │                public/epg/ ──▶ pnpm build ──▶ dist/web/ ──▶ Cloudflare Pages（待部署）
        ▼
scripts/apply_corrections.py（昨日回扑：与已归档 bundle 比对，追加修正版本，append-only）
        │
        ▼
scripts/archive_release.py ──▶ GitHub Release（日版 bundle-<D> 保留 7 天 + 月封存；需 GITHUB_TOKEN）

调度：scripts/daily_run.py ← 计划任务 cnepg-daily-0330 / cnepg-daily-1130；GitHub Actions ci.yml 兜底
```

- 数据生产与建站在同一仓库：`scripts/` 负责采集、合并、质检、归档；站点的**运行期**只消费分片 JSON（契约 v1.1），不解析 XMLTV、不做二次建库。
- 数据产物不进 git：`site/`、`dist/`、`tmp/`、`public/epg/`、`public/logos/` 均已 gitignore；本机每日两轮生成 bundle，归档走 GitHub Release（D-04；R2 待凭据 B-01）。
- `public/epg/` 的内容由 `dist/bundle/<D>/site/` 复制而来，`astro build` 在构建期读取它生成 SSG 壳；缺失时页面退化为「待浏览器加载」提示，构建不失败。
- 分发面分两面（D-02）：**公开面** = 官方 + 社区授权源（当前 cnr-cn / cntv-zh / csztv-cn，97 频道）；**收集面**另含商业源 tvmao-zh 与社区未授权源 cnrtv-cn，只进 `dist/collection/`，不进公开分发。

## 2. 路由与信息架构

| 路由 | 内容 | 渲染 |
|---|---|---|
| `/` | 正在播出（now/next）+ 分类入口 + 覆盖度说明 | SSG 壳 + 客户端 fetch |
| `/tv/` `/radio/` | 媒体类型列表（台标网格） | 客户端筛选 |
| `/province/<gb>/` | 按省 | 客户端筛选 |
| `/channel/<id>/` | 频道主页：台标、别名、频率、有数据的天的时间轴（D-03） | SSG 壳 + 分片 fetch |
| `/guide/<date>/` | 当日全表 | 未实现（暂缓） |
| `/search/` | 本地搜索（`all.json` 懒加载） | 客户端 |
| `/data/` | 契约说明 + `guide-*.xml.gz` 下载指引（指向 GitHub Release） | SSG |
| `/about/` | 来源、许可、takedown | SSG |

设计取舍：频道页做 SSG 壳（利于分享与爬虫），但**节目单不在构建期渲染**——2,124 个页面 × 多天会把构建时间拉爆。壳 + 分片是唯一可行解。

## 3. 前端技术栈

| 项 | 选择 | 理由 |
|---|---|---|
| 框架 | Astro（`output: static`） | 内容站、零 JS 默认、岛屿按需水合 |
| 交互 | Svelte 岛 | 时间轴/筛选/搜索三个岛，体积小 |
| 样式 | 原生 CSS + CSS 变量 | 无 Tailwind 依赖，暗色主题好做 |
| 状态 | URL 查询参数 + localStorage | 无全局 store，可分享可回退 |
| 图标 | 内联 SVG sprite | 避免图标库 |

不引入 UI 组件库：样式需求集中（网格、时间轴、列表），自写更可控且体积更小。

**与前端设计规范的关系（D-00）**：`docs/EPG站点前端页面设计方案.pdf` 是视觉与交互规范——三态主题（亮 / 暗 / 自动）、极简首页 + 联想搜索、电视 / 广播页「省级自动收起列表 + 右侧竖直时间轴」、详情页骨架屏；工程形态仍为上表的 Astro 静态壳 + Svelte 岛（`src/styles/global.css` 承载主题变量）。PDF 中与项目硬约束冲突的部分按 D-00 裁剪、不实现：节目窗口按 D-03（有数据的天，不承诺 7 天）、零播放地址（PDF 第 6 页「播放源信息」）、刮削两页（影视 / 音乐，刮削线冻结）、状态监控页只探测 EPG 源端点。

## 4. 关键组件

### 4.1 时间轴（`Timeline.svelte`）

- 输入：某频道有数据的天的 `d/` 分片（按需加载，先加载今天与明天；D-03）。
- 布局：纵向时间轴，每档一行（`时刻 + 标题 + 时长条`），当前时刻红线。
- 交互：日期切换、整点跳转、点击展开 `desc`。
- 移动端降级：改为「今天/明天」两列列表，不做横向滚动。
- 不做拖拽、不做缩放（收益低、复杂度高）。

### 4.2 频道网格（`ChannelBrowser.svelte` / `ListPage.astro`）

- 输入：`index.json`。
- 每个卡片：台标（或首字占位）、名称、台号、now 标题、来源角标。
- 无台标 / 无节目单必须显式呈现，不能与「有数据」视觉混淆。
- 虚拟滚动只在频道数 > 300 时启用（首屏 2,124 条，实际上需要）。

### 4.3 搜索（`Search.svelte`）

- 输入：`all.json`（实测约 210KB），首次聚焦时懒加载。
- 匹配：名称包含 > 别名包含 > 台号前缀 > 拼音首字母。
- 结果高亮命中片段，键盘上下选择。

## 5. 性能预算

| 指标 | 目标 |
|---|---|
| `index.json` 传输 | < 80KB（gzip） |
| 首屏 JS | < 60KB（gzip） |
| LCP（3G Fast） | < 2.5s |
| 频道页节目单就绪 | < 1.5s |
| 总台标请求 | 懒加载，首屏 ≤ 24 张 |

台标用 `loading=lazy` + 固定尺寸占位，避免 CLS。以上为预算，尚未做 Lighthouse 实测（G1-12）。

## 6. 部署与 CI

- **托管**：Cloudflare Pages（D-06；免费额度：500 build/月、20,000 文件/站、25MiB/文件、带宽不限）—— 待部署（G1-13）。
- **构建**：本机 `pnpm build` → `dist/web/`；GitHub Actions `.github/workflows/ci.yml`（push / 定时 / 手动触发）目前跑契约测试、质量门与上游连通性探测，尚未接入 Pages 部署。
- **数据获取**：不再依赖锚点 artifact；`public/epg/` 由本机 `dist/bundle/<D>/site/` 复制而来。
- **回滚**：Pages 保留最近部署，可直接回滚；数据侧连续 2 次运行失败时 `daily_run.py` 用上一版 bundle 兜底出站。
- **监控**：每日运行失败 → 非零退出 + 桌面通知 + `logs/daily-<D>.log`；覆盖度写进 `manifest.json` 与 bundle 的 `coverage.json`。

> GitHub Pages 的 100GB/月软带宽对「全国频道 EPG 站」是风险项，Cloudflare Pages 更稳。

## 7. 可访问性与 SEO

- 语义标签 + `aria-label`，时间轴提供文本替代。
- 每个频道页有独立 `<title>` 与 `description`（名称 + 省份 + 今日节目数）。
- `sitemap.xml` 由构建生成；`robots.txt` 允许索引但排除 `/data/`。
- 对比度 ≥ 4.5:1，暗色主题单独校验。

## 8. 明确不做

- 不做 SSR / 边缘函数（纯静态是硬要求）。
- 不做站内搜索服务（无后端）。
- 不做播放器入口（零播放地址）。
- 不做多语言（中文优先；港澳台用简体字段展示，原名可切换）。
