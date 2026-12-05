# 音乐与影视元数据采集：设计说明

本文说明音乐与影视元数据采集（刮削）这条线的设计：目标、数据流、参考实现要点，以及它与 EPG 线的关系。实现位于 `scripts/scrape_music.py`、`scripts/scrape_video.py`、`scripts/adapters/scrape_core.py`、`scripts/adapters/music_sources.py` 与 `scripts/adapters/video_sources.py`。

## 1. 目标

| 项目 | 覆盖 | 产物 |
|---|---|---|
| 音乐 | 单曲 track / 专辑 album / 歌手 artist | `dist/scrape/music/<kind>/<slug>.json` |
| 影视 | 电影 movie / 电视剧 tv / 动漫 anime | `dist/scrape/video/<kind>/<slug>.json` |

与 EPG 线相同的规则：官方优先、商业次之、社区补充；只取元数据与封面地址，不下载任何媒体文件。它目前是查询式工具，不在采集器的日常管线内。

## 2. 数据流

```
查询（--kind、--q，可选 --artist / --year）
   │
   ▼
各源适配器（music_sources.py / video_sources.py）──▶ 归一化候选记录 {provider, id, title, artists, album, year, cover, …}
   │   串行查询；单源失败只记录，连续失败触发熔断（Breaker）
   ▼
标题清洗（clean_title）──▶ 按标题聚类 ──▶ 置信度打分（confidence）──▶ 字段级互补（merge_fields）
   │
   ▼
dist/scrape/<music|video>/<kind>/<slug>.json
```

### 音乐源（`music/sources.tsv`）

| 源 | 层级 | 状态 | 说明 |
|---|---|---|---|
| MusicBrainz | 社区（事实标准） | working | 最权威；限速 1 req/s；中文覆盖一般 |
| 网易云音乐 | 商业 | working | 中文命中最好，含专辑与封面 |
| iTunes Search | 商业 | working | 带封面；中文查询命中低 |
| QQ 音乐 | 商业 | working | 中文单曲命中好 |
| 酷狗音乐 | 商业 | working | 中文单曲命中好 |
| Deezer | 商业 | limited | 间歇 403 限流 |
| 豆瓣音乐 | 商业 | limited | 接口可达，中文常返回空 |
| 咪咕音乐 | 商业 | blocked | 接口返回 HTML 壳并有反爬，需签名或 App 接口 |

### 影视源（`video/sources.tsv`）

| 源 | 层级 | 状态 | 说明 |
|---|---|---|---|
| Bangumi 番组计划 | 社区 | working | 动漫首选，中文名 / 封面 / 简介齐全 |
| TVmaze | 社区 | working | 欧美剧集权威，带首播日 |
| 豆瓣影视 | 商业 | working | 中文影视命中好，只取公开联想数据 |
| 维基数据 | 社区 | limited | 中文检索常空；价值在跨库 ID 映射 |
| TMDB | 官方级 | blocked | 需要 API Key |
| OMDb | 商业 | blocked | 需要 API Key |

## 3. 数据契约

### 音乐（`cnepg/music/v1`）

```json
{
  "schema": "cnepg/music/v1",
  "kind": "track",
  "query": "周杰伦 晴天",
  "generatedAt": "<ISO 8601，+08:00>",
  "providers": ["itunes", "netease"],
  "errors": {},
  "items": [{
    "title": "晴天",
    "titleVariants": ["晴天", "Qing Tian"],
    "artists": ["周杰伦"],
    "album": "叶惠美",
    "year": 2003,
    "cover": "https://…",
    "sources": [{"provider": "netease", "id": "…"}],
    "confidence": 0.95
  }]
}
```

### 影视（`cnepg/video/v1`）

```json
{
  "schema": "cnepg/video/v1",
  "kind": "movie",
  "query": "流浪地球",
  "providers": ["bangumi", "douban"],
  "items": [{
    "title": "流浪地球",
    "titleVariants": ["流浪地球", "The Wandering Earth"],
    "year": 2019,
    "cover": "https://…",
    "summary": "……",
    "sources": [{"provider": "douban", "id": "…"}],
    "confidence": 0.9
  }]
}
```

`sources` 记录该条目在哪些源被命中（各源 id），`titleVariants` 是各源返回的标题变体，`confidence` 是排序用的置信度，不做真假判定。

## 4. 参考实现要点

打分、互补、熔断与清洗集中在 `scripts/adapters/scrape_core.py`：

- **置信度打分**：`confidence = 标题相似度 × 0.7 + 源数量加分（每个源 0.08，最多 3 个）+ 年份加分（一致 +0.10，不一致 −0.05）+ 艺人加分（匹配 +0.25，不匹配 −0.30）+ 有封面 0.04`，上限 1。标题相似度取标题与全部 `titleVariants` 的最高值；给了 `--artist` 时，同名翻唱会被压到正确条目之后。
- **字段级互补**：`merge_fields` 按 `FIELD_PRIORITY` 为每个字段（title / cover / summary / year）依次查找有值的源，谁有就用谁。
- **熔断**：`Breaker(threshold, cooldown)`，同一源连续失败达到阈值后在冷却期内跳过，运行结果的 `_skipped_by_breaker` 记录被跳过的源。
- **标题清洗**：`clean_title` 去掉括号内的营销词与尾部后缀（中英文），保留正常的曲名括号内容。
- **限速**：各源适配器按主键限速（MusicBrainz 1 req/s）。

## 5. 用法

```bash
# 音乐
python scripts/scrape_music.py --kind track --q "coldplay yellow"
python scripts/scrape_music.py --kind album --q "范特西"
python scripts/scrape_music.py --kind artist --q "周杰伦"
python scripts/scrape_music.py --kind track --q "晴天" --artist "周杰伦"     # 用艺人名压制同名翻唱

# 影视
python scripts/scrape_video.py --kind anime --q "葬送的芙莉莲"
python scripts/scrape_video.py --kind movie --q "流浪地球"
python scripts/scrape_video.py --kind tv --q "dark"

# 批量（TSV：kind<TAB>query）
python scripts/scrape_music.py --batch queries.tsv
```

## 6. 已知限制

- 音乐与影视没有权威名录可对齐，因此不做规范 ID，只做跨源聚类。
- 中文查询的命中依赖网易云、豆瓣、Bangumi、QQ 音乐、酷狗；iTunes 与维基数据对中文支持弱。
- 合并只按标题聚类：同名不同作品（翻唱、续集）可能被并入同一簇，`titleVariants` 会暴露这一点，`--artist` 可消歧，但不自动处理。
- 需要 API Key 的源（TMDB、OMDb）与有反爬的源（咪咕）不接入。
- 不下载媒体文件，只取元数据与封面地址。

## 7. 与 EPG 线的关系

两条线相互独立，共用同一套「多源 → 归一化 → 合并 → 落盘」的方法论：EPG 线按「频道 × 日」合并并经质量门归档到 Release；元数据线按标题聚类并打分，产物只落在本机 `dist/scrape/`，不进 Release，也不进服务端。源登记分别放在 `music/sources.tsv`、`video/sources.tsv`，与 EPG 的 `rules/sources/` 互不读取。
