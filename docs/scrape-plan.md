# 刮削项目：音乐与视频元数据

> 状态：原型可跑通 · 2026-12-04
> 与 EPG 的关系：独立的两条线，共用同一套「多源 → 归一化 → 合并 → 落盘」方法论。

## 1. 目标

| 项目 | 覆盖 | 产物 |
|---|---|---|
| 音乐刮削 | 单曲 track / 专辑 album / 歌手 artist | `dist/scrape/music/<kind>/<slug>.json` |
| 视频刮削 | 电影 movie / 电视剧 tv / 动漫 anime | `dist/scrape/video/<kind>/<slug>.json` |

规则沿用 EPG 那条线：**官方优先、商业次之、社区补充**；只取元数据，不下载任何媒体文件。

## 2. 源清单

### 2.1 音乐（`music/sources.tsv`）

| 源 | 层级 | 状态 | 说明 |
|---|---|---|---|
| MusicBrainz | 社区（事实标准） | working | 最权威；限速 1 req/s；中文覆盖弱 |
| 网易云音乐 | 商业 | working | 中文命中最好，含专辑与封面 |
| iTunes Search | 商业 | working | 带封面；中文查询命中低 |
| QQ 音乐 | 商业 | working | 中文单曲命中好 |
| 酷狗音乐 | 商业 | working | 中文单曲命中好 |
| Deezer | 商业 | limited | 间歇 403 限流 |
| 豆瓣音乐 | 商业 | limited | 接口可达，中文常返空 |

### 2.2 视频（`video/sources.tsv`）

| 源 | 层级 | 状态 | 说明 |
|---|---|---|---|
| Bangumi 番组计划 | 社区 | working | 动漫首选，中文名/封面/简介齐全 |
| TVmaze | 社区 | working | 欧美剧集权威，带首播日 |
| 豆瓣影视 | 商业 | working | 中文影视命中好 |
| 维基数据 | 社区 | limited | 中文检索常空，价值在跨库 ID 映射 |
| TMDB | 官方级 | blocked | 需 API Key（401） |
| OMDb | 商业 | blocked | 需 API Key（401） |

## 3. 数据契约

### 3.1 音乐

```json
{
  "schema": "cnepg/music/v1",
  "kind": "track | album | artist",
  "query": "周杰伦 晴天",
  "generatedAt": "2026-12-04T15:23:55+08:00",
  "providers": ["itunes", "netease"],
  "errors": {},
  "items": [{
    "title": "晴天",
    "titleVariants": ["晴天", "Qing Tian"],
    "artists": ["周杰伦"],
    "album": "叶惠美",
    "year": 2003,
    "cover": "https://...",
    "sources": [{"provider": "netease", "id": "186016"}],
    "confidence": 2
  }]
}
```

`confidence` = 命中该条目的**不同源数量**，用于排序，不做真假判定。

### 3.2 视频

```json
{
  "schema": "cnepg/video/v1",
  "kind": "movie | tv | anime",
  "query": "流浪地球",
  "providers": ["bangumi", "douban"],
  "items": [{
    "title": "流浪地球",
    "titleVariants": ["流浪地球", "The Wandering Earth"],
    "year": 2019,
    "cover": "https://...",
    "summary": "……",
    "sources": [{"provider": "douban", "id": "26266893"}],
    "confidence": 2
  }]
}
```

## 4. 用法

```bash
# 音乐
python scripts/scrape_music.py --kind track --q "coldplay yellow"
python scripts/scrape_music.py --kind album --q "范特西"
python scripts/scrape_music.py --kind artist --q "周杰伦"
# 用艺人名压制同名翻唱（强烈建议）
python scripts/scrape_music.py --kind track --q "晴天" --artist "周杰伦"

# 视频
python scripts/scrape_video.py --kind anime --q "葬送的芙莉莲"
python scripts/scrape_video.py --kind movie --q "流浪地球"
python scripts/scrape_video.py --kind tv --q "dark"

# 批量（TSV：kind<TAB>query）
python scripts/scrape_music.py --batch queries.tsv
```

## 5. 已验证结果

| 查询 | 类型 | 条目 | 命中源 |
|---|---|---|---|
| coldplay yellow | track | 3 | deezer, itunes, netease |
| 周杰伦 | artist | 8 | deezer, itunes, musicbrainz, netease |
| 范特西 | album | 5–8 | itunes, netease（+musicbrainz 限流时缺失） |
| 葬送的芙莉莲 | anime | 4 | bangumi, douban |
| 流浪地球 | movie | 6 | bangumi, douban |
| dark | tv | 7 | bangumi, douban, tvmaze |

## 6. 已知限制

- **无官方渠道**：音乐/影视没有像广电总局那样的权威名录可对齐，因此不做「规范 ID」，只做跨源聚类。
- **中文查询是分水岭**：iTunes、维基数据对中文支持弱；网易云、豆瓣、Bangumi 才是中文主力。
- **限流**：MusicBrainz 必须 1 req/s；Deezer 会间歇 403。
- **合并只按标题**：同名不同作品（翻唱、续集）可能被并入同一簇，`titleVariants` 会暴露这一点但不自动消歧。
- **不做媒体下载**：只取元数据与封面 URL，不下载音频/视频文件。
