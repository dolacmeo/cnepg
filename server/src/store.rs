//! SQLite 存储（rusqlite，单文件）。
//!
//! 一条连接 + tokio 互斥锁，所有 SQL 在 `spawn_blocking` 上执行，不阻塞异步运行时；
//! schema 用 `PRAGMA user_version` + `schema_migrations` 表做版本迁移。
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
    time::Duration,
};

use anyhow::{Context, Result};
use rusqlite::{params, params_from_iter, Connection, OptionalExtension, Row, ToSql};
use serde_json::Value;
use tokio::sync::Mutex;

use crate::{
    cursor,
    model::{Channel, ChannelDay, CoverageFile, Programme},
    timeutil,
};

/// 迁移脚本：(版本, SQL)。只追加，不修改已发布的条目。
const MIGRATIONS: &[(i64, &str)] = &[(
    1,
    r#"
CREATE TABLE IF NOT EXISTS schema_migrations (
  version     INTEGER PRIMARY KEY,
  applied_at  TEXT NOT NULL
);
CREATE TABLE meta (
  key    TEXT PRIMARY KEY,
  value  TEXT NOT NULL
);
CREATE TABLE bundles (
  d                        TEXT NOT NULL,
  path                     TEXT NOT NULL,
  generated_at             TEXT NOT NULL,
  upstream_generated_at    TEXT,
  status                   TEXT NOT NULL,
  verified_files           INTEGER NOT NULL DEFAULT 0,
  total_files              INTEGER NOT NULL DEFAULT 0,
  failed_files             TEXT NOT NULL DEFAULT '[]',
  file_count               INTEGER,
  file_bytes               INTEGER,
  window                   TEXT NOT NULL DEFAULT '[]',
  sources                  TEXT NOT NULL DEFAULT '[]',
  publishable_sources      TEXT NOT NULL DEFAULT '[]',
  coverage_summary         TEXT,
  registry_channels        INTEGER,
  channels_with_programmes INTEGER,
  manifest_json            TEXT NOT NULL,
  channels                 INTEGER NOT NULL DEFAULT 0,
  programmes               INTEGER NOT NULL DEFAULT 0,
  ingested_at              TEXT NOT NULL,
  is_latest                INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (d, path)
);
CREATE INDEX bundles_latest_idx ON bundles (is_latest, d);

CREATE TABLE channels (
  id              TEXT PRIMARY KEY,
  number          TEXT NOT NULL DEFAULT '',
  name            TEXT NOT NULL DEFAULT '',
  media_type      TEXT NOT NULL DEFAULT 'tv',
  level           TEXT NOT NULL DEFAULT '',
  status          TEXT,
  province        TEXT NOT NULL DEFAULT '',
  gb              TEXT NOT NULL DEFAULT '',
  logo            TEXT,
  aliases         TEXT NOT NULL DEFAULT '[]',
  frequencies     TEXT NOT NULL DEFAULT '[]',
  pinyin          TEXT NOT NULL DEFAULT '',
  has_programmes  INTEGER NOT NULL DEFAULT 0,
  programme_count INTEGER NOT NULL DEFAULT 0,
  first_date      TEXT,
  last_date       TEXT,
  updated_at      TEXT NOT NULL
);
CREATE INDEX channels_order_idx ON channels (number, id);
CREATE INDEX channels_gb_idx ON channels (gb);

CREATE TABLE channel_days (
  channel_id TEXT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
  date       TEXT NOT NULL,
  count      INTEGER NOT NULL,
  source     TEXT,
  PRIMARY KEY (channel_id, date)
);

CREATE TABLE programmes (
  channel_id  TEXT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
  date        TEXT NOT NULL,
  idx         INTEGER NOT NULL,
  s           TEXT NOT NULL,
  e           TEXT NOT NULL,
  s_epoch     INTEGER NOT NULL,
  e_epoch     INTEGER NOT NULL,
  s_date      TEXT NOT NULL,
  title       TEXT NOT NULL,
  description TEXT,
  category    TEXT,
  rating      TEXT,
  source      TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (channel_id, date, idx)
);
CREATE INDEX programmes_time_idx ON programmes (s_epoch, e_epoch);
CREATE INDEX programmes_sdate_idx ON programmes (s_date, channel_id, s_epoch);

CREATE TABLE sources (
  id          TEXT PRIMARY KEY,
  tier        TEXT,
  publishable INTEGER NOT NULL DEFAULT 0,
  channels    INTEGER,
  programmes  INTEGER,
  last_status TEXT NOT NULL DEFAULT 'unknown',
  last_d      TEXT,
  updated_at  TEXT NOT NULL
);

CREATE TABLE coverage (
  d                    TEXT PRIMARY KEY,
  attempted            INTEGER,
  publishable          INTEGER,
  with_data_any_face   INTEGER,
  stripped_padded      INTEGER,
  by_source_channels   TEXT,
  by_source_programmes TEXT,
  faces                TEXT,
  collection_only      TEXT,
  uncovered            TEXT,
  window               TEXT,
  raw                  TEXT NOT NULL,
  updated_at           TEXT NOT NULL
);
"#,
),
// 2：bundle 长期备份记录（append-only 备份目录 <data_dir>/bundles/<D>/）
(
    2,
    r#"
ALTER TABLE bundles ADD COLUMN backup_status     TEXT NOT NULL DEFAULT 'disabled';
ALTER TABLE bundles ADD COLUMN backup_path       TEXT;
ALTER TABLE bundles ADD COLUMN backup_verified_at TEXT;
ALTER TABLE bundles ADD COLUMN backup_detail     TEXT;
"#,
),
// 3：台标绝对地址 logo_cdn（cnrtinfos 公开产物地址，见 docs/data-contract.md §6）
(
    3,
    r#"
ALTER TABLE channels ADD COLUMN logo_cdn TEXT;
"#,
),
// 4：源许可文本 license（coverage.faces.sourceLicense，见 docs/data-contract.md §10）
(
    4,
    r#"
ALTER TABLE sources ADD COLUMN license TEXT;
"#,
)];

/// SQL 参数（避免 `Box<dyn ToSql>` 的对象安全问题）。
#[derive(Debug, Clone)]
pub enum Val {
    Null,
    Text(String),
    Int(i64),
}

impl ToSql for Val {
    fn to_sql(&self) -> rusqlite::Result<rusqlite::types::ToSqlOutput<'_>> {
        use rusqlite::types::{ToSqlOutput, Value as V};
        Ok(match self {
            Val::Null => ToSqlOutput::Owned(V::Null),
            Val::Text(s) => ToSqlOutput::from(s.as_str()),
            Val::Int(i) => ToSqlOutput::from(*i),
        })
    }
}

/// 存储句柄。
pub struct Store {
    conn: Arc<Mutex<Connection>>,
    generation: AtomicU64,
}

/// 频道筛选条件。
#[derive(Debug, Clone, Default)]
pub struct ChannelFilter {
    pub media_type: Option<String>,
    pub level: Option<String>,
    pub gb: Option<String>,
    pub has_programmes: Option<bool>,
}

/// 分页结果。
#[derive(Debug, Clone)]
pub struct Page<T> {
    pub items: Vec<T>,
    pub next_cursor: Option<String>,
    pub total: i64,
}

/// 列表里的频道行。
#[derive(Debug, Clone)]
pub struct ChannelRow {
    pub id: String,
    pub number: String,
    pub name: String,
    pub media_type: String,
    pub level: String,
    pub province: String,
    pub gb: String,
    pub logo: Option<String>,
    /// 台标绝对地址（cnrtinfos 公开产物，按标签锁定）；无台标为 None
    pub logo_cdn: Option<String>,
    pub has_programmes: bool,
}

/// 频道详情行。
#[derive(Debug, Clone)]
pub struct ChannelDetailRow {
    pub id: String,
    pub number: String,
    pub name: String,
    pub aliases: Vec<String>,
    pub media_type: String,
    pub level: String,
    pub status: Option<String>,
    pub province: String,
    pub gb: String,
    pub logo: Option<String>,
    /// 台标绝对地址（cnrtinfos 公开产物，按标签锁定）；无台标为 None
    pub logo_cdn: Option<String>,
    pub frequencies: Vec<Value>,
    pub days: Vec<ChannelDay>,
}

/// 节目行。
#[derive(Debug, Clone)]
pub struct ProgrammeRow {
    pub s: String,
    pub e: String,
    pub s_epoch: i64,
    pub e_epoch: i64,
    pub title: String,
    pub description: Option<String>,
    pub category: Option<String>,
    pub rating: Option<String>,
}

impl ProgrammeRow {
    /// 转成契约对象。
    pub fn to_programme(&self) -> Programme {
        Programme {
            s: self.s.clone(),
            e: self.e.clone(),
            title: self.title.clone(),
            desc: self.description.clone(),
            category: self.category.clone(),
            rating: self.rating.clone(),
        }
    }
}

/// 搜索用的频道行。
#[derive(Debug, Clone)]
pub struct SearchRow {
    pub id: String,
    pub number: String,
    pub name: String,
    pub aliases: Vec<String>,
    pub pinyin: String,
    pub media_type: String,
    pub level: String,
    pub gb: String,
    pub has_programmes: bool,
}

/// 来源行。
#[derive(Debug, Clone)]
pub struct SourceRow {
    pub id: String,
    pub tier: Option<String>,
    pub license: Option<String>,
    pub publishable: bool,
    pub channels: Option<i64>,
    pub programmes: Option<i64>,
    pub last_status: String,
    pub last_d: Option<String>,
}

/// 已入库 bundle 行。
#[derive(Debug, Clone)]
pub struct BundleRow {
    pub d: String,
    pub path: String,
    pub generated_at: String,
    pub upstream_generated_at: Option<String>,
    pub status: String,
    pub verified_files: i64,
    pub total_files: i64,
    pub failed_files: Vec<String>,
    pub file_count: Option<i64>,
    pub file_bytes: Option<i64>,
    pub window: Vec<String>,
    pub sources: Vec<String>,
    pub publishable_sources: Vec<String>,
    pub coverage_summary: Option<Value>,
    pub registry_channels: Option<i64>,
    pub channels_with_programmes: Option<i64>,
    pub ingested_at: String,
    pub is_latest: bool,
    pub channels: i64,
    pub programmes: i64,
    /// disabled | copied | exists | conflict | failed
    pub backup_status: String,
    pub backup_path: Option<String>,
    pub backup_verified_at: Option<String>,
    pub backup_detail: Option<String>,
}

/// 健康检查用的数据版本。
#[derive(Debug, Clone, Default)]
pub struct HealthData {
    pub bundles: i64,
    pub latest_d: Option<String>,
    pub generated_at: Option<String>,
    pub ingested_at: Option<String>,
    pub channels: i64,
    pub channels_with_programmes: i64,
    pub programmes: i64,
    pub channel_days: i64,
}

/// now/next 原始结果（按频道 id）。
#[derive(Debug, Default)]
pub struct NowNextRaw {
    pub now: HashMap<String, ProgrammeRow>,
    pub next: HashMap<String, ProgrammeRow>,
}

/// XMLTV 导出用的数据。
#[derive(Debug, Default)]
pub struct XmltvData {
    pub channels: Vec<(String, String, String)>, // (id, number, name)
    pub programmes: Vec<(String, ProgrammeRow)>,  // (channel_id, programme)
}

fn json<T: serde::de::DeserializeOwned>(raw: Option<String>) -> Result<T> {
    match raw {
        Some(s) => serde_json::from_str(&s).context("解析 JSON 列失败"),
        None => serde_json::from_str("null").context("解析 JSON 列失败"),
    }
}

fn json_text<T: serde::Serialize>(v: &T) -> Result<String> {
    Ok(serde_json::to_string(v)?)
}

/// 行映射闭包内用的 JSON 列解析（把 anyhow 错误转成 rusqlite 错误）。
fn json_col<T: serde::de::DeserializeOwned>(r: &Row<'_>, idx: usize) -> rusqlite::Result<T> {
    let raw: Option<String> = r.get(idx)?;
    let parsed = match raw {
        Some(s) => serde_json::from_str::<T>(&s),
        None => serde_json::from_str::<T>("null"),
    };
    parsed.map_err(|e| rusqlite::Error::FromSqlConversionFailure(idx, rusqlite::types::Type::Text, Box::new(e)))
}

impl Store {
    /// 打开（或创建）数据库并执行迁移。
    pub async fn open(path: &Path) -> Result<Store> {
        let path: PathBuf = path.to_path_buf();
        let conn = tokio::task::spawn_blocking(move || -> Result<Connection> {
            if let Some(parent) = path.parent() {
                std::fs::create_dir_all(parent)?;
            }
            let conn = Connection::open(&path).with_context(|| format!("无法打开数据库 {}", path.display()))?;
            conn.busy_timeout(Duration::from_secs(10))?;
            conn.pragma_update(None, "journal_mode", "WAL")?;
            conn.pragma_update(None, "synchronous", "NORMAL")?;
            conn.pragma_update(None, "foreign_keys", "ON")?;
            migrate(&conn)?;
            Ok(conn)
        })
        .await
        .context("打开数据库的任务失败")??;
        Ok(Store { conn: Arc::new(Mutex::new(conn)), generation: AtomicU64::new(1) })
    }

    /// 在阻塞线程上持锁执行 SQL。
    pub async fn with<T, F>(&self, f: F) -> Result<T>
    where
        T: Send + 'static,
        F: FnOnce(&Connection) -> Result<T> + Send + 'static,
    {
        let guard = self.conn.clone().lock_owned().await;
        tokio::task::spawn_blocking(move || f(&guard)).await.context("数据库任务异常终止")?
    }

    /// 数据代次：每次成功入库 +1，用于缓存键。
    pub fn generation(&self) -> u64 {
        self.generation.load(Ordering::Acquire)
    }

    /// 数据代次 +1。
    pub fn bump_generation(&self) -> u64 {
        self.generation.fetch_add(1, Ordering::AcqRel) + 1
    }

    /// 清空全部入库数据（--reingest 用）。
    pub async fn wipe(&self) -> Result<()> {
        self.with(|c| {
            let tx = c.unchecked_transaction()?;
            tx.execute_batch(
                "DELETE FROM programmes; DELETE FROM channel_days; DELETE FROM channels; DELETE FROM sources; DELETE FROM coverage; DELETE FROM bundles;",
            )?;
            tx.commit()?;
            Ok(())
        })
        .await
    }

    /// 健康检查与数据版本。
    pub async fn health_data(&self) -> Result<HealthData> {
        self.with(|c| {
            let mut h = HealthData {
                bundles: c.query_row("SELECT COUNT(*) FROM bundles", [], |r| r.get(0))?,
                channels: c.query_row("SELECT COUNT(*) FROM channels", [], |r| r.get(0))?,
                channels_with_programmes: c.query_row("SELECT COUNT(*) FROM channels WHERE has_programmes = 1", [], |r| r.get(0))?,
                programmes: c.query_row("SELECT COUNT(*) FROM programmes", [], |r| r.get(0))?,
                channel_days: c.query_row("SELECT COUNT(*) FROM channel_days", [], |r| r.get(0))?,
                ..HealthData::default()
            };
            let latest: Option<(String, String, String)> = c
                .query_row(
                    "SELECT d, generated_at, ingested_at FROM bundles WHERE status = 'ok' ORDER BY d DESC, ingested_at DESC LIMIT 1",
                    [],
                    |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
                )
                .optional()?;
            if let Some((d, g, i)) = latest {
                h.latest_d = Some(d);
                h.generated_at = Some(g);
                h.ingested_at = Some(i);
            }
            Ok(h)
        })
        .await
    }

    /// 最新入库 bundle 的 generatedAt（数据版本）。
    pub async fn latest_generated_at(&self) -> Result<Option<String>> {
        self.with(|c| {
            Ok(c.query_row(
                "SELECT generated_at FROM bundles WHERE status = 'ok' ORDER BY d DESC, ingested_at DESC LIMIT 1",
                [],
                |r| r.get(0),
            )
            .optional()?)
        })
        .await
    }

    /// 按路径查 bundle 行。
    pub async fn bundle_by_path(&self, path: &str) -> Result<Option<BundleRow>> {
        let path = path.to_string();
        self.with(move |c| {
            Ok(c.query_row(
                "SELECT d, path, generated_at, upstream_generated_at, status, verified_files, total_files, failed_files, file_count, file_bytes, window, sources, publishable_sources, coverage_summary, registry_channels, channels_with_programmes, ingested_at, is_latest, channels, programmes, backup_status, backup_path, backup_verified_at, backup_detail FROM bundles WHERE path = ?1",
                params![path],
                bundle_row,
            )
            .optional()?)
        })
        .await
    }

    /// 记录某个 bundle 的备份结果。
    pub async fn set_backup(&self, d: String, path: String, status: &str, backup_path: Option<&str>, verified_at: Option<&str>, detail: Option<&str>) -> Result<()> {
        let status = status.to_string();
        let backup_path = backup_path.map(str::to_string);
        let verified_at = verified_at.map(str::to_string);
        let detail = detail.map(str::to_string);
        self.with(move |c| {
            c.execute(
                "UPDATE bundles SET backup_status = ?3, backup_path = ?4, backup_verified_at = ?5, backup_detail = ?6 WHERE d = ?1 AND path = ?2",
                params![d, path, status, backup_path, verified_at, detail],
            )?;
            Ok(())
        })
        .await
    }

    /// 频道列表（筛选 + 游标分页）。
    pub async fn list_channels(&self, f: ChannelFilter, after: Option<(String, String)>, limit: u32) -> Result<Page<ChannelRow>> {
        self.with(move |c| list_channels(c, &f, after, limit)).await
    }

    /// 频道详情。
    pub async fn channel_detail(&self, id: String) -> Result<Option<ChannelDetailRow>> {
        self.with(move |c| {
            let d = c
                .query_row(
                    "SELECT id, number, name, aliases, media_type, level, status, province, gb, logo, logo_cdn, frequencies FROM channels WHERE id = ?1",
                    params![id],
                    |r| {
                        Ok(ChannelDetailRow {
                            id: r.get(0)?,
                            number: r.get(1)?,
                            name: r.get(2)?,
                            aliases: json_col(r, 3)?,
                            media_type: r.get(4)?,
                            level: r.get(5)?,
                            status: r.get(6)?,
                            province: r.get(7)?,
                            gb: r.get(8)?,
                            logo: r.get(9)?,
                            logo_cdn: r.get(10)?,
                            frequencies: json_col(r, 11)?,
                            days: Vec::new(),
                        })
                    },
                )
                .optional()?;
            match d {
                None => Ok(None),
                Some(mut d) => {
                    let mut stmt = c.prepare_cached("SELECT date, count, source FROM channel_days WHERE channel_id = ?1 ORDER BY date")?;
                    let days = stmt
                        .query_map(params![d.id], |r| Ok(ChannelDay { date: r.get(0)?, count: r.get(1)?, source: r.get(2)? }))?
                        .collect::<rusqlite::Result<Vec<_>>>()?;
                    d.days = days;
                    Ok(Some(d))
                }
            }
        })
        .await
    }

    /// 单频道单日节目单；频道不存在返回 Ok(None)。
    pub async fn programmes(&self, id: String, date: String) -> Result<Option<(String, Vec<ProgrammeRow>)>> {
        self.with(move |c| {
            let name: Option<String> = c
                .query_row("SELECT name FROM channels WHERE id = ?1", params![id], |r| r.get(0))
                .optional()?;
            let Some(name) = name else { return Ok(None) };
            let mut stmt = c.prepare_cached(
                "SELECT s, e, s_epoch, e_epoch, title, description, category, rating FROM programmes WHERE channel_id = ?1 AND date = ?2 ORDER BY s_epoch, idx",
            )?;
            let rows = stmt.query_map(params![id, date], programme_row)?.collect::<rusqlite::Result<Vec<_>>>()?;
            Ok(Some((name, rows)))
        })
        .await
    }

    /// 当前时刻 t（epoch 秒）全库的 now / next。
    pub async fn now_next_raw(&self, t: i64) -> Result<NowNextRaw> {
        self.with(move |c| {
            let mut out = NowNextRaw::default();
            {
                let mut stmt = c.prepare_cached(
                    "SELECT channel_id, s, e, s_epoch, e_epoch, title, description, category, rating FROM programmes WHERE s_epoch <= ?1 AND e_epoch > ?2 ORDER BY s_epoch",
                )?;
                let rows = stmt.query_map(params![t, t], |r| Ok((r.get::<_, String>(0)?, programme_row_at(r, 1)?)))?;
                for row in rows {
                    let (id, p) = row?;
                    out.now.insert(id, p); // 重叠时取 s 最大者，与生成端一致
                }
            }
            {
                let horizon = t + 7 * 24 * 3600;
                let mut stmt = c.prepare_cached(
                    "SELECT channel_id, s, e, s_epoch, e_epoch, title, description, category, rating FROM programmes WHERE s_epoch > ?1 AND e_epoch > ?2 AND s_epoch <= ?3 ORDER BY s_epoch",
                )?;
                let rows = stmt.query_map(params![t, t, horizon], |r| Ok((r.get::<_, String>(0)?, programme_row_at(r, 1)?)))?;
                for row in rows {
                    let (id, p) = row?;
                    out.next.entry(id).or_insert(p);
                }
            }
            Ok(out)
        })
        .await
    }

    /// 搜索用的全部频道行。
    pub async fn search_rows(&self) -> Result<Vec<SearchRow>> {
        self.with(|c| {
            let mut stmt =
                c.prepare_cached("SELECT id, number, name, aliases, pinyin, media_type, level, gb, has_programmes FROM channels")?;
            let rows = stmt
                .query_map([], |r| {
                    Ok(SearchRow {
                        id: r.get(0)?,
                        number: r.get(1)?,
                        name: r.get(2)?,
                        aliases: json_col(r, 3)?,
                        pinyin: r.get(4)?,
                        media_type: r.get(5)?,
                        level: r.get(6)?,
                        gb: r.get(7)?,
                        has_programmes: r.get::<_, i64>(8)? != 0,
                    })
                })?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            Ok(rows)
        })
        .await
    }

    /// 来源登记。
    pub async fn sources(&self) -> Result<Vec<SourceRow>> {
        self.with(|c| {
            let mut stmt = c.prepare_cached("SELECT id, tier, license, publishable, channels, programmes, last_status, last_d FROM sources ORDER BY id")?;
            let rows = stmt
                .query_map([], |r| {
                    Ok(SourceRow {
                        id: r.get(0)?,
                        tier: r.get(1)?,
                        license: r.get(2)?,
                        publishable: r.get::<_, i64>(3)? != 0,
                        channels: r.get(4)?,
                        programmes: r.get(5)?,
                        last_status: r.get(6)?,
                        last_d: r.get(7)?,
                    })
                })?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            Ok(rows)
        })
        .await
    }

    /// 最新 D 的 coverage.json。
    pub async fn coverage_latest(&self) -> Result<Option<CoverageFile>> {
        self.with(|c| {
            let raw: Option<String> = c
                .query_row("SELECT raw FROM coverage ORDER BY d DESC LIMIT 1", [], |r| r.get(0))
                .optional()?;
            match raw {
                None => Ok(None),
                Some(s) => Ok(Some(serde_json::from_str::<CoverageFile>(&s).context("coverage.json 解析失败")?)),
            }
        })
        .await
    }

    /// 已入库 bundle 列表。
    pub async fn bundles(&self) -> Result<Vec<BundleRow>> {
        self.with(|c| {
            let mut stmt = c.prepare_cached(
                "SELECT d, path, generated_at, upstream_generated_at, status, verified_files, total_files, failed_files, file_count, file_bytes, window, sources, publishable_sources, coverage_summary, registry_channels, channels_with_programmes, ingested_at, is_latest, channels, programmes, backup_status, backup_path, backup_verified_at, backup_detail FROM bundles ORDER BY d DESC, generated_at DESC, path",
            )?;
            let rows = stmt.query_map([], bundle_row)?.collect::<rusqlite::Result<Vec<_>>>()?;
            Ok(rows)
        })
        .await
    }

    /// XMLTV 导出数据：s 落在 date 的节目（可选按 gb）。
    pub async fn xmltv(&self, date: String, gb: Option<String>) -> Result<XmltvData> {
        self.with(move |c| {
            let mut out = XmltvData::default();
            let (gb_sql, p): (String, Vec<Val>) = match &gb {
                Some(g) => (" AND c.gb = ?2".to_string(), vec![Val::Text(date.clone()), Val::Text(g.clone())]),
                None => (String::new(), vec![Val::Text(date.clone())]),
            };
            let sql = format!(
                "SELECT DISTINCT c.id, c.number, c.name FROM programmes p JOIN channels c ON c.id = p.channel_id WHERE p.s_date = ?1{gb_sql} ORDER BY c.id"
            );
            let mut stmt = c.prepare(&sql)?;
            out.channels = stmt
                .query_map(params_from_iter(p.iter()), |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            drop(stmt);
            let sql = format!(
                "SELECT p.channel_id, p.s, p.e, p.s_epoch, p.e_epoch, p.title, p.description, p.category, p.rating FROM programmes p JOIN channels c ON c.id = p.channel_id WHERE p.s_date = ?1{gb_sql} ORDER BY p.channel_id, p.s_epoch, p.idx"
            );
            let mut stmt = c.prepare(&sql)?;
            out.programmes = stmt
                .query_map(params_from_iter(p.iter()), |r| Ok((r.get(0)?, programme_row_at(r, 1)?)))?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            Ok(out)
        })
        .await
    }
}

fn migrate(conn: &Connection) -> Result<()> {
    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);",
    )?;
    let mut current: i64 = conn.query_row("PRAGMA user_version", [], |r| r.get(0))?;
    if current == 0 {
        // 以迁移表为准（user_version 与表同步维护）
        current = conn
            .query_row("SELECT COALESCE(MAX(version), 0) FROM schema_migrations", [], |r| r.get(0))
            .unwrap_or(0);
    }
    for (version, sql) in MIGRATIONS {
        if *version <= current {
            continue;
        }
        let tx = conn.unchecked_transaction()?;
        tx.execute_batch(sql)?;
        tx.execute(
            "INSERT OR REPLACE INTO schema_migrations (version, applied_at) VALUES (?1, ?2)",
            params![version, timeutil::fmt_iso(&timeutil::now())],
        )?;
        tx.pragma_update(None, "user_version", version)?;
        tx.commit()?;
        tracing::info!(version, "applied schema migration");
    }
    Ok(())
}

fn filter_sql(f: &ChannelFilter) -> (String, Vec<Val>) {
    let mut conds: Vec<&str> = Vec::new();
    let mut p: Vec<Val> = Vec::new();
    if let Some(v) = &f.media_type {
        conds.push("c.media_type = ?");
        p.push(Val::Text(v.clone()));
    }
    if let Some(v) = &f.level {
        conds.push("c.level = ?");
        p.push(Val::Text(v.clone()));
    }
    if let Some(v) = &f.gb {
        conds.push("c.gb = ?");
        p.push(Val::Text(v.clone()));
    }
    if let Some(v) = f.has_programmes {
        conds.push("c.has_programmes = ?");
        p.push(Val::Int(v as i64));
    }
    (conds.join(" AND "), p)
}

fn list_channels(c: &Connection, f: &ChannelFilter, after: Option<(String, String)>, limit: u32) -> Result<Page<ChannelRow>> {
    let (where_sql, mut p) = filter_sql(f);
    let where_clause = if where_sql.is_empty() { String::new() } else { format!(" WHERE {where_sql}") };
    let total: i64 = c.query_row(
        &format!("SELECT COUNT(*) FROM channels c{where_clause}"),
        params_from_iter(p.iter()),
        |r| r.get(0),
    )?;
    if let Some((number, id)) = &after {
        p.push(Val::Text(number.clone()));
        p.push(Val::Text(id.clone()));
    }
    p.push(Val::Int(limit as i64 + 1));
    let sql = format!(
        "SELECT c.id, c.number, c.name, c.media_type, c.level, c.province, c.gb, c.logo, c.logo_cdn, c.has_programmes FROM channels c{where_clause}{} ORDER BY c.number, c.id LIMIT ?",
        match &after {
            Some(_) if where_clause.is_empty() => " WHERE (c.number, c.id) > (?, ?)",
            Some(_) => " AND (c.number, c.id) > (?, ?)",
            None => "",
        }
    );
    let mut stmt = c.prepare(&sql)?;
    let mut items = stmt
        .query_map(params_from_iter(p.iter()), channel_row)?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let has_more = items.len() as u32 > limit;
    items.truncate(limit as usize);
    let next_cursor = has_more.then(|| items.last().map(|c| cursor::encode(&c.number, &c.id))).flatten();
    Ok(Page { items, next_cursor, total })
}

fn channel_row(r: &Row<'_>) -> rusqlite::Result<ChannelRow> {
    Ok(ChannelRow {
        id: r.get(0)?,
        number: r.get(1)?,
        name: r.get(2)?,
        media_type: r.get(3)?,
        level: r.get(4)?,
        province: r.get(5)?,
        gb: r.get(6)?,
        logo: r.get(7)?,
        logo_cdn: r.get(8)?,
        has_programmes: r.get::<_, i64>(9)? != 0,
    })
}

fn programme_row(r: &Row<'_>) -> rusqlite::Result<ProgrammeRow> {
    programme_row_at(r, 0)
}

fn programme_row_at(r: &Row<'_>, o: usize) -> rusqlite::Result<ProgrammeRow> {
    Ok(ProgrammeRow {
        s: r.get(o)?,
        e: r.get(o + 1)?,
        s_epoch: r.get(o + 2)?,
        e_epoch: r.get(o + 3)?,
        title: r.get(o + 4)?,
        description: r.get(o + 5)?,
        category: r.get(o + 6)?,
        rating: r.get(o + 7)?,
    })
}

fn bundle_row(r: &Row<'_>) -> rusqlite::Result<BundleRow> {
    Ok(BundleRow {
        d: r.get(0)?,
        path: r.get(1)?,
        generated_at: r.get(2)?,
        upstream_generated_at: r.get(3)?,
        status: r.get(4)?,
        verified_files: r.get(5)?,
        total_files: r.get(6)?,
        failed_files: json(r.get(7)?).unwrap_or_default(),
        file_count: r.get(8)?,
        file_bytes: r.get(9)?,
        window: json(r.get(10)?).unwrap_or_default(),
        sources: json(r.get(11)?).unwrap_or_default(),
        publishable_sources: json(r.get(12)?).unwrap_or_default(),
        coverage_summary: json(r.get(13)?).ok(),
        registry_channels: r.get(14)?,
        channels_with_programmes: r.get(15)?,
        ingested_at: r.get(16)?,
        is_latest: r.get::<_, i64>(17)? != 0,
        channels: r.get(18)?,
        programmes: r.get(19)?,
        backup_status: r.get(20)?,
        backup_path: r.get(21)?,
        backup_verified_at: r.get(22)?,
        backup_detail: r.get(23)?,
    })
}

/// 把契约频道转成 upsert 用的列值（供 ingest 使用）。
pub fn channel_values(ch: &Channel, updated_at: &str) -> Result<Vec<Val>> {
    Ok(vec![
        Val::Text(ch.id.clone()),
        Val::Text(ch.number.clone()),
        Val::Text(ch.name.clone()),
        Val::Text(ch.media_type.clone()),
        Val::Text(ch.level.clone()),
        ch.status.clone().map(Val::Text).unwrap_or(Val::Null),
        Val::Text(ch.province.clone()),
        Val::Text(ch.gb.clone()),
        ch.logo.clone().map(Val::Text).unwrap_or(Val::Null),
        ch.logo_cdn.clone().map(Val::Text).unwrap_or(Val::Null),
        Val::Text(json_text(&ch.aliases)?),
        Val::Text(json_text(&ch.frequencies)?),
        Val::Text(updated_at.to_string()),
    ])
}
