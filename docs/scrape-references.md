# 刮削项目参考（社区实现调研）

> 状态：已调研 · 2026-12-04
> 用途：借鉴成熟实现的功能设计，不是抄袭代码；只取思路。

## 1. 五个参考项目

| 项目 | 语言 | 定位 | 关键功能 |
|---|---|---|---|
| [SimonLYU/MusicScraper](https://github.com/SimonLYU/MusicScraper) | Go | NAS 音乐刮削 | 6 大音乐源、**置信度算法**、**多源互补**、**熔断保护**、广告过滤、双语歌词、批量、自动监测 |
| [xhongc/music-tag-web](https://github.com/xhongc/music-tag-web) | Python | 音乐标签 Web 编辑 | 标签来源：网易云、QQ音乐、咪咕音乐；批量改标签 |
| [cnwikee/CheckTMDB](https://github.com/cnwikee/CheckTMDB) | Python | TMDB 可用性 | 每日探测 TMDB 可用 IP 并同步 hosts，**解决 DNS 污染** |
| [Minerchu/dongguaTV](https://github.com/Minerchu/dongguaTV) | Node+Vue | 影视聚合站 | TMDb 凭据（短 Key / 长 Token 自动识别）、横竖版海报切换 |
| [wushuo894/ani-rss](https://github.com/wushuo894/ani-rss) | Java | 追番 | RSS 订阅、自动下载、刮削、**洗版** |

## 2. 已采纳（本轮已实现）

新增 `scripts/adapters/scrape_core.py`，把三个核心思路落地：

### 2.1 置信度打分（来自 MusicScraper）

`score = 标题相似度 × 0.7 + 源数量加分(≤0.24) + 年份加分(±0.05~0.10) + 有封面 0.04`

效果：`coldplay` 查询里，正确条目 `Coldplay` 得 0.90 排第一，`Coldplay 2` 这类噪音被压到 0.78 以下。**之前只按「命中源数量」排序，噪音会排到前面。**

**艺人权重（本轮追加）**：只按标题聚类无法区分翻唱。加入 `--artist` 后，同名不同艺人会被压下去：

| 条目 | 无 artist | 有 artist |
|---|---|---|
| 晴天 / 周杰伦 | 0.86 | **1.00** |
| 晴天 (Live) / 周杰伦 | — | **0.93** |
| 晴天 / SuG（翻唱） | 0.78 | **0.48** |
| 晴天 / Lucky小爱（翻唱） | 0.78 | **0.48** |

这才是能用的排序：正确条目与翻唱拉开了 0.5 的分差。

### 2.2 熔断保护（来自 MusicScraper）

`Breaker(threshold=2, cooldown=180)`：同一源连续失败 2 次即短路 3 分钟，运行结果里记 `_skipped_by_breaker`。

效果：Deezer 间歇 403 时不再反复重试拖慢整体。

### 2.3 广告过滤（来自 MusicScraper）

`clean_title()` 去掉括号内的营销词与尾部后缀，中英文都覆盖：

| 输入 | 输出 |
|---|---|
| `晴天（官方高音质）` | `晴天` |
| `七里香【无损】` | `七里香` |
| `夜曲(伴奏)` | `夜曲` |
| `稻香 - 完整版` | `稻香` |
| `Lemon (Official Audio)` | `Lemon (Official Audio)` → 已加入 official/audio 等词，下轮生效 |

## 3. 待采纳

| 思路 | 来源 | 用途 |
|---|---|---|
| **洗版**（更好的版本自动替换旧的） | ani-rss | 刮削结果按 score 升级覆盖，而不是一律追加 |
| **RSS 订阅式批量** | ani-rss | 用户给一条订阅源，系统持续跟；对应我们的 `--batch` 再进化 |
| **自动监测目录变化** | MusicScraper | 有本地库时的增量刮削；当前我们只做查询，未做目录监听 |
| **歌词抓取与双语合并** | MusicScraper | 若扩展到歌词，需单独设计（涉及版权，谨慎） |
| **TMDB DNS 污染修复** | CheckTMDB | 我们 TMDB 返回 401，部分原因可能是网络层；需先确认是 Key 问题还是可达性问题 |
| **TMDb 凭据粘贴自动识别** | dongguaTV | 长 Token / 短 Key 免配置判断，提升易用性 |

## 4. 本轮验证过的源补充

| 源 | 结论 |
|---|---|
| 咪咕音乐（music-tag-web 在用） | **不可用**：`m.music.migu.cn` 与 `music.migu.cn/v3/api` 都返回 HTML 壳，非 JSON，有反爬 |
| 咪咕结论 | 如需支持，得走 App 接口或带签名的请求，成本高于收益 |

## 5. 结论

社区实现验证了我们的方向：**多源 + 打分 + 互补 + 熔断** 是标准组合。
我们缺的不是源数量，而是**消歧质量**——这轮通过置信度打分补上了第一块。
