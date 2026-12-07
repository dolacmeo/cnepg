# 音乐与影视元数据采集：设计说明

本文说明音乐与影视元数据采集（刮削）这条线的设计：目标、数据流、契约（含音乐 v2 的歌词与封面来源）、CLI 契约，以及与 EPG 线的关系。实现位于 `scripts/scrape_music.py`、`scripts/scrape_video.py`、`scripts/adapters/scrape_core.py`、`scripts/adapters/music_sources.py`、`scripts/adapters/lyrics_sources.py` 与 `scripts/adapters/video_sources.py`。

## 1. 目标

| 项目 | 覆盖 | 产物 |
|---|---|---|
| 音乐 | 单曲 track / 专辑 album / 歌手 artist | `dist/scrape/music/<kind>/<slug>.json`（`cnepg/music/v1` 或 v2） |
| 影视 | 电影 movie / 电视剧 tv / 动漫 anime | `dist/scrape/video/<kind>/<slug>.json`（`cnepg/video/v1`） |

与 EPG 线相同的规则：官方优先、商业次之、社区补充；只取元数据、封面地址与歌词文本，不下载任何媒体文件。它目前是查询式工具，不在采集器的日常管线内。

## 2. 数据流

```
查询（--kind、--q，可选 --artist）
   │
   ▼
各源适配器（music_sources.py / video_sources.py）──▶ 归一化候选记录 {provider, id, title, artists, album, year, cover, …}
   │   串行查询；单源失败只记录，连续失败触发熔断（Breaker）
   ▼
标题清洗（clean_title）──▶ 按标题聚类 ──▶ 置信度打分（confidence）──▶ 字段级互补（merge_fields）
   │   （仅 --contract v2）歌词 LRCLIB / 专辑封面 Cover Art Archive，带 source 与 license
   ▼
dist/scrape/<music|video>/<kind>/<slug>.json
```

### 音乐源（`music/sources.tsv`）

| 源 | 层级 | 状态 | 说明 |
|---|---|---|---|
| MusicBrainz | 社区（事实标准） | working | 最权威；限速 1 req/s；中文覆盖一般；数据 CC0 |
| 网易云音乐 | 商业 | working | 中文命中最好，含专辑与封面 |
| iTunes Search | 商业 | working | 带封面；中文查询命中低 |
| QQ 音乐 | 商业 | working | 中文单曲命中好 |
| 酷狗音乐 | 商业 | working | 中文单曲命中好 |
| Deezer | 商业 | limited | 间歇 403 限流 |
| 豆瓣音乐 | 商业 | limited | 接口可达，中文常返回空 |
| LRCLIB | 社区（开放，无 Key） | working | 歌词源（LRC 时间轴）；无硬限速，按 1 req/s 保守使用 |
| Cover Art Archive | 社区（MusicBrainz 配套） | working | 专辑前封面；按 release-group 取图，封面版权归原权利人 |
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

### 音乐 v1（`cnepg/music/v1`，上一版，仍在产出）

```json
{
  "schema": "cnepg/music/v1",
  "kind": "track",
  "query": "coldplay yellow",
  "generatedAt": "<ISO 8601，+08:00>",
  "providers": ["itunes", "netease"],
  "errors": {},
  "items": [{
    "title": "Yellow",
    "titleVariants": ["Yellow", "Yellow (Live)"],
    "artists": ["Coldplay"],
    "album": "Parachutes",
    "year": 2000,
    "cover": "https://…",
    "sources": [{"provider": "itunes", "id": "…"}],
    "confidence": 2,
    "score": 0.93
  }]
}
```

`confidence` 是命中的源数量，`score` 是 `scrape_core.confidence` 算出的排序分（0–1）。旧文档把它混写成 `confidence: 0.95`，以本表为准。

### 音乐 v2（`cnepg/music/v2`，当前，`--contract v2` 默认）

```json
{
  "schema": "cnepg/music/v2",
  "kind": "track",
  "query": "coldplay yellow",
  "generatedAt": "<ISO 8601，+08:00>",
  "providers": ["itunes", "lrclib", "musicbrainz", "netease"],
  "errors": {},
  "items": [{
    "title": "Yellow",
    "titleVariants": ["Yellow"],
    "artists": ["Coldplay"],
    "album": "Parachutes",
    "year": 2000,
    "cover": {"url": "https://…", "source": "itunes", "license": "source-terms"},
    "lyrics": {
      "format": "lrc", "synced": true,
      "lines": [{"at": 0.0, "text": "Look at the stars"}, {"at": 12.34, "text": "Look how they shine for you"}],
      "source": "lrclib", "license": "none-declared"
    },
    "sources": [
      {"provider": "itunes", "id": "…", "license": "source-terms"},
      {"provider": "musicbrainz", "id": "…", "license": "cc0-1.0"}
    ],
    "confidence": 2,
    "score": 0.93
  }]
}
```

v2 相对 v1 只增字段：`cover` 由字符串改为 `{url, source, license}`（无封面为 `null`）、新增 `lyrics`（无歌词时省略该字段）、`sources[]` 每项增 `license`。缺省输出 v2；v1 仍可显式产出（`--contract v1`），保留一个发布周期后退役。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `cover.url` | string | 是（有封面时） | 封面地址；只取地址，不下载 |
| `cover.source` | string | 是（有封面时） | 命中该封面的源 id；来自 Cover Art Archive 时为 `coverart` |
| `cover.license` | string | 是（有封面时） | 许可取值，见 §3.1 |
| `lyrics.format` | `lrc` / `text` | 是 | `lrc` 表示带时间轴 |
| `lyrics.synced` | bool | 是 | `true` 时 `lines[].at` 有值 |
| `lyrics.lines` | array | 是 | `[{at, text}]`；`at` 为相对开头的秒数（float，两位小数）；`format=text` 时省略 `at` |
| `lyrics.source` | string | 是 | 歌词源 id（当前 `lrclib`） |
| `lyrics.license` | string | 是 | 许可取值，见 §3.1 |

### 3.1 license 取值

| 取值 | 含义 | 出现位置 |
|---|---|---|
| `cc0-1.0` | 源的核心数据以 CC0 发布 | MusicBrainz 的 `sources[].license` |
| `source-terms` | 源条款允许的目录查询（只取元数据与封面地址，不转载内容） | iTunes、网易云、Deezer、豆瓣音乐、QQ 音乐、酷狗；来自它们的封面 |
| `owner-copyright` | 图片 / 文本版权归原权利人（本工具只引用地址或文本片段） | Cover Art Archive 的封面 |
| `none-declared` | 源未声明许可，或该源未登记 | LRCLIB 的歌词；任何未登记的源 |

取值表分别由 `scripts/adapters/music_sources.py` 的 `PROVIDER_LICENSE`（源）与 `scripts/adapters/lyrics_sources.py` 的 `LICENSE`（歌词）维护；未登记的源一律 `none-declared`，不臆测许可。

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
    "confidence": 2,
    "score": 0.9
  }]
}
```

影视仍是 v1（未加歌词与封面许可；需要时按音乐 v2 的方式升版本）。`sources` 记录该条目在哪些源被命中（各源 id），`titleVariants` 是各源返回的标题变体，`score` 是排序用的置信度，不做真假判定。

## 4. 参考实现要点

打分、互补、熔断与清洗集中在 `scripts/adapters/scrape_core.py`：

- **置信度打分**：`confidence = 标题相似度 × 0.7 + 源数量加分（每个源 0.08，最多 3 个）+ 年份加分（一致 +0.10，不一致 −0.05）+ 艺人加分（匹配 +0.25，不匹配 −0.30）+ 有封面 0.04`，上限 1。标题相似度取标题与全部 `titleVariants` 的最高值；给了 `--artist` 时，同名翻唱会被压到正确条目之后。
- **字段级互补**：`merge_fields` 按 `FIELD_PRIORITY` 为每个字段（title / cover / summary / year）依次查找有值的源，谁有就用谁。
- **熔断**：`Breaker(threshold, cooldown)`，同一源连续失败达到阈值后在冷却期内跳过，运行结果的 `_skipped_by_breaker` 记录被跳过的源。
- **标题清洗**：`clean_title` 去掉括号内的营销词与尾部后缀（中英文），保留正常的曲名括号内容。
- **限速**：各源适配器按主机限速（MusicBrainz 1 req/s、LRCLIB 1 req/s、Cover Art Archive 1 req/s）。

## 5. 用法与 CLI 契约

### 5.1 命令行

```bash
# 音乐（默认契约 v2：含歌词与封面来源）
python scripts/scrape_music.py --kind track --q "coldplay yellow"
python scripts/scrape_music.py --kind album --q "范特西"
python scripts/scrape_music.py --kind artist --q "周杰伦"
python scripts/scrape_music.py --kind track --q "晴天" --artist "周杰伦"   # 用艺人名压制同名翻唱
python scripts/scrape_music.py --kind track --q "晴天" --contract v1      # 旧契约（保留一个发布周期）

# 影视
python scripts/scrape_video.py --kind anime --q "葬送的芙莉莲"
python scripts/scrape_video.py --kind movie --q "流浪地球"
python scripts/scrape_video.py --kind tv --q "dark"

# 批量（TSV：kind<TAB>query；# 开头与空行跳过）与机器可读输出
python scripts/scrape_music.py --batch queries.tsv --json
```

### 5.2 参数

| 参数 | 音乐 | 影视 | 说明 |
|---|---|---|---|
| `--kind` | `track` / `album` / `artist`（默认 track） | `movie` / `tv` / `anime`（默认 movie） | 查询类型，同时决定产物子目录 |
| `--q` | ✓ | ✓ | 查询词；与 `--batch` 可同时给 |
| `--batch FILE` | ✓ | ✓ | TSV，每行 `kind<TAB>query`；多余列忽略，缺列、空列或未知 `kind` 视为参数错误（退出码 2） |
| `--limit N` | ✓ | ✓ | 每个源最多取几条候选（默认 5） |
| `--artist NAME` | ✓ | — | 用艺人名压制同名翻唱 |
| `--contract v1\|v2` | ✓ | — | 音乐输出契约，默认 v2；v1 保留一个发布周期 |
| `--enrich-top N` | ✓ | — | v2 只对排序前 N 条补歌词 / 封面（默认 3；0 = 不补，但仍输出 v2 形状） |
| `--no-enrich` | ✓ | — | 完全不做网络补全（只用搜索结果） |
| `--out DIR` | ✓ | ✓ | 产物根目录，默认 `dist/scrape` |
| `--json` | ✓ | ✓ | stdout **只**输出一份 JSON 运行报告；逐条摘要不打印（错误信息仍写 stderr） |
| `--quiet` | ✓ | ✓ | 不打印逐条摘要（错误仍写 stderr / 报告） |

### 5.3 产物与工作目录

- 产物路径：`<out>/music/<kind>/<slug>.json`、`<out>/video/<kind>/<slug>.json`；`<out>` 默认 `dist/scrape`，`<slug>` 由查询词清洗而来（最长 60 字符，空则 `unknown`）。同名查询重复运行**覆盖**同一文件。
- 工作目录无关：脚本用 `__file__` 定位仓库根，可在任意 cwd 下运行（`python C:\\Projects\\cnepg\\scripts\\scrape_music.py` 也可）。
- 原子写：先写同目录临时文件 `.\<slug>.json.tmp` 再 `os.replace`，不会留下半截文件。
- 幂等：同一输入两次运行，除 `generatedAt` 外字节一致（键排序 `sort_keys=True`、固定 `indent=1`、`ensure_ascii=False`）。查询本身依赖源站返回顺序，源站变化会导致条目顺序变化，属预期。
- 不写空文件？**不**——查不到时仍写一份 `items: []` 的文档，并带 `providers` / `errors`，消费方可据此区分「无结果」与「源失败」。

### 5.4 退出码

| 码 | 含义 |
|---|---|
| 0 | 所有 job 都写出了产物（允许「查不到」的空结果） |
| 1 | 至少一个 job 的所有源都失败（`providers` 为空且 `errors` 非空），或写盘失败 |
| 2 | 参数错误（argparse）、`--batch` 文件读不到、既无 `--q` 也无 `--batch` |

### 5.5 `--json` 运行报告（`cnepg/scrape/v1`）

```json
{
  "schema": "cnepg/scrape/v1",
  "tool": "scrape_music",
  "contract": "v2",
  "startedAt": "<ISO 8601，+08:00>",
  "finishedAt": "<ISO 8601，+08:00>",
  "elapsedMs": 1234,
  "out": "<产物根目录绝对路径>",
  "jobs": [{
    "kind": "track", "query": "晴天",
    "out": "<产物绝对路径>",
    "schema": "cnepg/music/v2",
    "items": 2,
    "providers": ["itunes", "netease"],
    "errors": {"lrclib": "TimeoutError: …", "_skipped_by_breaker": ["deezer"]},
    "elapsedMs": 987
  }],
  "breaker": {"providers": {"itunes": {"fails": 0, "open": false}}, "lyrics": {"lrclib": {"fails": 1, "open": false}}}
}
```

- `jobs[].errors` 含 `_skipped_by_breaker`（被熔断跳过的源）与逐源异常摘要（截断 120 字符）；`breaker` 给出每个源的失败计数与是否处于冷却。
- `--batch` 串行执行（不做并发）：同一时刻只有一个在途请求，限速按主机生效；一个 job 失败不中断后续 job，最终退出码汇总。

### 5.6 依赖

`requirements.txt` 列出全部可选依赖（Python >= 3.10，CI 用 3.12）。两个刮削脚本只用标准库：不装任何包也能运行，缺失的可选依赖会降级（见 `requirements.txt` 注释）。

## 6. 已知限制

- 音乐与影视没有权威名录可对齐，因此不做规范 ID，只做跨源聚类。
- 中文查询的命中依赖网易云、豆瓣、Bangumi、QQ 音乐、酷狗；iTunes 与维基数据对中文支持弱。
- 合并只按标题聚类：同名不同作品（翻唱、续集）可能被并入同一簇，`titleVariants` 会暴露这一点，`--artist` 可消歧，但不自动处理。
- 歌词只有 LRCLIB 一个源：它覆盖欧美与常见华语曲目，冷门曲目常无结果；歌词文本的版权归原权利人，`license` 记 `none-declared`，本工具只引用文本、不转载成套歌词库。
- 封面补全：来自搜索结果的封面按该源的 `license` 记录；只有专辑（MusicBrainz 命中）在无封面时回填 Cover Art Archive，单曲不额外探测。
- 需要 API Key 的源（TMDB、OMDb）与有反爬的源（咪咕）不接入。
- 不下载媒体文件，只取元数据、封面地址与歌词文本。

## 7. 与 EPG 线的关系

两条线相互独立，共用同一套「多源 → 归一化 → 合并 → 落盘」的方法论：EPG 线按「频道 × 日」合并并经质量门归档到 Release；元数据线按标题聚类并打分，产物只落在本机 `dist/scrape/`，不进 Release，也不进服务端。源登记分别放在 `music/sources.tsv`、`video/sources.tsv`，与 EPG 的 `rules/sources/` 互不读取。
