//! ingest：扫描 bundle 目录 → 校验 `checksums.json`（sha256）→ 解析 site 分片 → 入库。
//!
//! 原始 bundle 不复制，只在 `bundles` 表记录路径与校验结果。增量：同一路径、同一 D、同一 `generatedAt` 且上次状态 ok 则跳过；
//! `--reingest` 清空全部入库数据后全量重做。只有列在 checksums 里的文件会被校验与入库。
use std::{
    collections::{BTreeSet, HashSet},
    fs,
    path::{Component, Path, PathBuf},
};

use anyhow::{Context, Result, bail};
use rusqlite::{Connection, params, params_from_iter};
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::{
    AppCtx,
    model::{BundleManifest, Channel, Checksums, CoverageFile, DayProgrammes, SearchIndex, SiteIndex},
    remote,
    store,
    timeutil,
};

/// 单个 bundle 的处理结果。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Outcome {
    /// 已入库（数据有变化）。
    Ingested,
    /// 增量判断为未变化，跳过。
    Skipped,
    /// 校验失败或读取失败，未入库数据（只记录结果）。
    Failed,
}

/// 单个 bundle 的报告行。
#[derive(Debug, Clone)]
pub struct BundleLine {
    pub path: String,
    pub d: String,
    pub outcome: Outcome,
    pub detail: String,
    pub stats: Option<BundleStats>,
}

/// 入库统计。
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct BundleStats {
    pub channels: usize,
    pub day_shards: usize,
    pub programmes: usize,
    pub verified_files: usize,
    pub total_files: usize,
}

/// 一轮 ingest 的报告。
#[derive(Debug, Clone, Default)]
pub struct IngestReport {
    pub reingest: bool,
    pub lines: Vec<BundleLine>,
}

impl IngestReport {
    fn count(&self, o: Outcome) -> usize {
        self.lines.iter().filter(|l| l.outcome == o).count()
    }

    /// 已入库数。
    pub fn ingested(&self) -> usize {
        self.count(Outcome::Ingested)
    }

    /// 跳过数。
    pub fn skipped(&self) -> usize {
        self.count(Outcome::Skipped)
    }

    /// 失败数。
    pub fn failed(&self) -> usize {
        self.count(Outcome::Failed)
    }

    /// 一行摘要（日志用）。
    pub fn summary(&self) -> String {
        let mut s = format!(
            "ingest{}: {} ingested, {} skipped, {} failed",
            if self.reingest { "(reingest)" } else { "" },
            self.ingested(),
            self.skipped(),
            self.failed()
        );
        for l in &self.lines {
            s.push_str(&format!("\n  [{:?}] {} D={} {}", l.outcome, l.path, l.d, l.detail));
        }
        s
    }
}

/// 校验通过并解析完成的 bundle。
#[derive(Default)]
struct LoadedBundle {
    dir: PathBuf,
    dir_str: String,
    manifest: Option<BundleManifest>,
    manifest_raw: String,
    status: &'static str,
    total_files: usize,
    verified: usize,
    failures: Vec<String>,
    index: Option<SiteIndex>,
    all: Option<SearchIndex>,
    coverage: Option<CoverageFile>,
    coverage_raw: Option<String>,
    channels: Vec<Channel>,
    days: Vec<DayProgrammes>,
}

/// 扫描一轮：本地目录（含远端拉取）→ 逐个 bundle 校验与入库。reingest=true 时先清空。
pub async fn ingest_all(ctx: &AppCtx, reingest: bool) -> IngestReport {
    let mut report = IngestReport { reingest, lines: Vec::new() };
    if reingest {
        if let Err(e) = ctx.store.wipe().await {
            tracing::error!(error = format!("{e:#}"), "清空数据库失败");
            report.lines.push(BundleLine {
                path: "<database>".into(),
                d: "-".into(),
                outcome: Outcome::Failed,
                detail: format!("清空失败: {e:#}"),
                stats: None,
            });
            return report;
        }
        ctx.cache.clear();
    }
    if ctx.cfg.backup_keep_days > 0 {
        let root = ctx.cfg.data_dir.join("bundles");
        let keep = ctx.cfg.backup_keep_days;
        let today = ctx.clock.now().date_naive();
        match tokio::task::spawn_blocking(move || cleanup_backups(&root, keep, today)).await {
            Ok(removed) if !removed.is_empty() => tracing::info!(?removed, keep_days = keep, "pruned old bundle backups"),
            Ok(_) => {}
            Err(e) => tracing::warn!(error = %e, "清理旧备份的任务失败"),
        }
    }
    let mut dirs: Vec<PathBuf> = ctx.cfg.bundle_dirs.iter().flat_map(|r| discover_bundle_dirs(r)).collect();
    if !ctx.cfg.bundle_urls.is_empty() {
        match remote::pull_bundles(&ctx.cfg).await {
            Ok(pulled) => dirs.extend(pulled),
            Err(e) => tracing::warn!(error = format!("{e:#}"), "远端 bundle 拉取失败"),
        }
    }
    let mut changed = false;
    for dir in dirs {
        let line = ingest_bundle(ctx, &dir, reingest).await;
        changed |= line.outcome == Outcome::Ingested;
        report.lines.push(line);
    }
    if let Some(path) = &ctx.cfg.search_index {
        match apply_search_index_file(ctx, path).await {
            Ok(true) => changed = true,
            Ok(false) => {}
            Err(e) => tracing::warn!(path = %path.display(), error = format!("{e:#}"), "应用外部搜索索引失败"),
        }
    }
    if changed {
        ctx.cache.clear();
    }
    report
}

/// 某个根目录下的 bundle 目录：根本身含 manifest.json 时就是它，否则取含 manifest.json 的子目录（按名排序）。
pub fn discover_bundle_dirs(root: &Path) -> Vec<PathBuf> {
    if !root.exists() {
        tracing::warn!(dir = %root.display(), "bundle 目录不存在，跳过");
        return Vec::new();
    }
    if root.join("manifest.json").is_file() {
        return vec![root.to_path_buf()];
    }
    let mut out = Vec::new();
    match fs::read_dir(root) {
        Ok(rd) => {
            for entry in rd.flatten() {
                let p = entry.path();
                if p.join("manifest.json").is_file() {
                    out.push(p);
                }
            }
        }
        Err(e) => tracing::warn!(dir = %root.display(), error = %e, "无法读取 bundle 目录"),
    }
    out.sort();
    out
}

/// 处理单个 bundle 目录。
pub async fn ingest_bundle(ctx: &AppCtx, dir: &Path, force: bool) -> BundleLine {
    let dir_str = dir.display().to_string();
    let probe_dir = dir.to_path_buf();
    let probe = tokio::task::spawn_blocking(move || read_manifest(&probe_dir)).await;
    let (manifest, manifest_raw) = match probe {
        Ok(Ok(v)) => v,
        Ok(Err(e)) => {
            return BundleLine {
                path: dir_str,
                d: "?".into(),
                outcome: Outcome::Failed,
                detail: format!("manifest.json: {e:#}"),
                stats: None,
            }
        }
        Err(e) => {
            return BundleLine {
                path: dir_str,
                d: "?".into(),
                outcome: Outcome::Failed,
                detail: format!("读取 manifest 的任务失败: {e}"),
                stats: None,
            }
        }
    };
    let d = manifest.d.clone();

    if !force {
        match ctx.store.bundle_by_path(&dir_str).await {
            Ok(Some(row)) if row.status == "ok" && row.d == d && row.generated_at == manifest.generated_at => {
                return BundleLine {
                    path: dir_str,
                    d,
                    outcome: Outcome::Skipped,
                    detail: format!("unchanged since {}", manifest.generated_at),
                    stats: None,
                }
            }
            Ok(_) => {}
            Err(e) => tracing::warn!(error = format!("{e:#}"), "查询 bundle 记录失败，按需重新入库"),
        }
    }

    let load_dir = dir.to_path_buf();
    let loaded = tokio::task::spawn_blocking(move || load_and_verify(load_dir, manifest, manifest_raw)).await;
    let loaded = match loaded {
        Ok(Ok(l)) => l,
        Ok(Err(e)) => {
            return BundleLine {
                path: dir_str,
                d,
                outcome: Outcome::Failed,
                detail: format!("{e:#}"),
                stats: None,
            }
        }
        Err(e) => {
            return BundleLine {
                path: dir_str,
                d,
                outcome: Outcome::Failed,
                detail: format!("校验任务失败: {e}"),
                stats: None,
            }
        }
    };

    let ingested_at = timeutil::fmt_iso(&ctx.clock.now());
    let res = ctx
        .store
        .with(move |c| write_bundle(c, &loaded, &ingested_at))
        .await;
    match res {
        Ok(("ok", stats)) => {
            ctx.store.bump_generation();
            ctx.cache.clear();
            let backup = backup_after_ingest(ctx, dir, &d, &dir_str).await;
            BundleLine {
                path: dir_str,
                d,
                outcome: Outcome::Ingested,
                detail: format!(
                    "verified {}/{} files; {} channels, {} day shards, {} programmes; {}",
                    stats.verified_files, stats.total_files, stats.channels, stats.day_shards, stats.programmes, backup.summary()
                ),
                stats: Some(stats),
            }
        }
        Ok((status, stats)) => BundleLine {
            path: dir_str,
            d,
            outcome: Outcome::Failed,
            detail: format!("status={status}; {} of {} files failed: {}", stats.total_files - stats.verified_files, stats.total_files, loaded_failures_hint(&stats)),
            stats: Some(stats),
        },
        Err(e) => BundleLine {
            path: dir_str,
            d,
            outcome: Outcome::Failed,
            detail: format!("写入数据库失败: {e:#}"),
            stats: None,
        },
    }
}

fn loaded_failures_hint(stats: &BundleStats) -> String {
    // 失败明细在 bundles.failed_files；这里只给出数量提示
    format!("{} problems recorded", stats.total_files.saturating_sub(stats.verified_files))
}

fn read_manifest(dir: &Path) -> Result<(BundleManifest, String)> {
    let raw = fs::read_to_string(dir.join("manifest.json")).with_context(|| format!("{}: 缺少 manifest.json", dir.display()))?;
    let m: BundleManifest = serde_json::from_str(&raw).context("manifest.json 不是 cnepg/bundle/v1")?;
    if m.schema.as_deref() != Some("cnepg/bundle/v1") {
        tracing::warn!(dir = %dir.display(), schema = ?m.schema, "manifest.schema 不是 cnepg/bundle/v1，按兼容处理");
    }
    Ok((m, raw))
}

fn read_json_opt<T: serde::de::DeserializeOwned>(path: &Path) -> Result<Option<T>> {
    if !path.is_file() {
        return Ok(None);
    }
    let bytes = fs::read(path).with_context(|| format!("读取 {} 失败", path.display()))?;
    Ok(Some(serde_json::from_slice(&bytes).with_context(|| format!("{} 不是合法 JSON", path.display()))?))
}

/// 只允许相对路径且不含 `..`，防止 checksums 里的条目逃出 bundle 目录。
pub fn safe_join(root: &Path, rel: &str) -> Option<PathBuf> {
    let p = Path::new(rel);
    if p.is_absolute() {
        return None;
    }
    let mut out = root.to_path_buf();
    for comp in p.components() {
        match comp {
            Component::Normal(c) => out.push(c),
            _ => return None,
        }
    }
    Some(out)
}

fn load_and_verify(dir: PathBuf, manifest: BundleManifest, manifest_raw: String) -> Result<LoadedBundle> {
    let mut lb = LoadedBundle {
        dir_str: dir.display().to_string(),
        dir,
        manifest: Some(manifest),
        manifest_raw,
        status: "ok",
        ..LoadedBundle::default()
    };
    let Some(sums) = read_json_opt::<Checksums>(&lb.dir.join("checksums.json"))? else {
        bail!("{}: 缺少 checksums.json", lb.dir_str);
    };
    lb.total_files = sums.files.len();
    let mut keys: Vec<&String> = sums.files.keys().collect();
    keys.sort();
    for rel in keys {
        let entry = &sums.files[rel];
        if safe_join(&lb.dir, rel).is_none() {
            lb.failures.push(format!("{rel}: 非法路径"));
            continue;
        }
        let bytes = match check_entry(&lb.dir, rel, entry) {
            Ok(b) => b,
            Err(reason) => {
                lb.failures.push(format!("{rel}: {reason}"));
                continue;
            }
        };
        lb.verified += 1;
        parse_site_file(rel, &bytes, &mut lb);
    }
    if !lb.failures.is_empty() {
        lb.status = if lb.failures.iter().any(|f| f.contains("sha256") || f.contains("大小")) {
            "checksum-mismatch"
        } else {
            "invalid"
        };
    }
    Ok(lb)
}

/// 校验 checksums.json 里的单个条目（字节数 + sha256；normalized 条目按归一化内容计算）。成功返回原始字节。
fn check_entry(dir: &Path, rel: &str, entry: &crate::model::ChecksumEntry) -> std::result::Result<Vec<u8>, String> {
    let Some(path) = safe_join(dir, rel) else {
        return Err("非法路径".into());
    };
    let bytes = fs::read(&path).map_err(|_| "文件缺失".to_string())?;
    if bytes.len() as u64 != entry.bytes {
        return Err(format!("大小不符 ({} != {})", bytes.len(), entry.bytes));
    }
    let digest_input: Vec<u8> = if entry.normalized {
        normalize_index(&bytes).map_err(|e| format!("归一化失败: {e}"))?
    } else {
        bytes.clone()
    };
    let actual = hex::encode(Sha256::digest(&digest_input));
    if !actual.eq_ignore_ascii_case(&entry.sha256) {
        return Err("sha256 不符".into());
    }
    Ok(bytes)
}

/// 逐文件复核一个 bundle 目录（备份前/后都用它）。
fn verify_dir_checksums(dir: &Path) -> std::result::Result<usize, String> {
    if !dir.join("manifest.json").is_file() {
        return Err("缺少 manifest.json".into());
    }
    let sums: Checksums = serde_json::from_slice(&fs::read(dir.join("checksums.json")).map_err(|e| format!("读取 checksums.json 失败: {e}"))?)
        .map_err(|e| format!("checksums.json 解析失败: {e}"))?;
    let mut n = 0;
    for (rel, entry) in &sums.files {
        check_entry(dir, rel, entry).map_err(|reason| format!("{rel}: {reason}"))?;
        n += 1;
    }
    Ok(n)
}

/// 递归复制目录。
fn copy_dir_all(src: &Path, dst: &Path) -> std::io::Result<()> {
    fs::create_dir_all(dst)?;
    for entry in fs::read_dir(src)? {
        let entry = entry?;
        let target = dst.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            copy_dir_all(&entry.path(), &target)?;
        } else {
            fs::copy(entry.path(), target)?;
        }
    }
    Ok(())
}

/// 备份结果（记录到 bundles 表）。
#[derive(Debug, Clone)]
pub struct BackupInfo {
    /// disabled | copied | exists | conflict | failed
    pub status: &'static str,
    pub path: Option<String>,
    pub verified_at: Option<String>,
    pub detail: Option<String>,
    pub files: usize,
}

impl BackupInfo {
    fn disabled() -> Self {
        BackupInfo { status: "disabled", path: None, verified_at: None, detail: None, files: 0 }
    }

    fn summary(&self) -> String {
        match self.status {
            "copied" => format!("backup copied to {} ({} files re-verified)", self.path.as_deref().unwrap_or("-"), self.files),
            "exists" => format!("backup already present at {} ({} files re-verified)", self.path.as_deref().unwrap_or("-"), self.files),
            "conflict" => format!("backup refused: {}", self.detail.as_deref().unwrap_or("conflict")),
            "failed" => format!("backup failed: {}", self.detail.as_deref().unwrap_or("error")),
            _ => "backup disabled".to_string(),
        }
    }
}

/// 入库成功后的备份：复制到 <data_dir>/bundles/<D>/，并记录结果。
async fn backup_after_ingest(ctx: &AppCtx, dir: &Path, d: &str, dir_str: &str) -> BackupInfo {
    let now = timeutil::fmt_iso(&ctx.clock.now());
    let info = if ctx.cfg.backup_bundles {
        let root = ctx.cfg.data_dir.join("bundles");
        let src = dir.to_path_buf();
        let d = d.to_string();
        let at = now.clone();
        tokio::task::spawn_blocking(move || backup_bundle(&root, &src, &d, &at)).await.unwrap_or_else(|e| BackupInfo {
            status: "failed",
            path: None,
            verified_at: None,
            detail: Some(format!("备份任务失败: {e}")),
            files: 0,
        })
    } else {
        BackupInfo::disabled()
    };
    let _ = ctx
        .store
        .set_backup(
            d.to_string(),
            dir_str.to_string(),
            info.status,
            info.path.as_deref(),
            info.verified_at.as_deref(),
            info.detail.as_deref(),
        )
        .await;
    info
}

/// append-only 备份：目标已存在且 checksums.json 一致 → 跳过（并复核既有副本）；不一致 → 拒绝不覆盖；
/// 否则复制到临时目录、逐文件复核 sha256 后原子重命名为 <root>/<D>/。
pub fn backup_bundle(root: &Path, src: &Path, d: &str, now: &str) -> BackupInfo {
    let dst = root.join(d);
    if !src.join("manifest.json").is_file() || !src.join("checksums.json").is_file() {
        return BackupInfo { status: "failed", path: None, verified_at: None, detail: Some("来源缺少 manifest.json / checksums.json".into()), files: 0 };
    }
    let sums_src = fs::read(src.join("checksums.json")).unwrap_or_default();
    if dst.exists() {
        let same = fs::read(dst.join("checksums.json")).map(|b| b == sums_src).unwrap_or(false);
        let shown = dst.display().to_string();
        if !same {
            return BackupInfo {
                status: "conflict",
                path: None,
                verified_at: None,
                detail: Some(format!("{shown} 已存在且 checksums.json 不同（append-only，不覆盖）")),
                files: 0,
            };
        }
        return match verify_dir_checksums(&dst) {
            Ok(n) => BackupInfo { status: "exists", path: Some(shown), verified_at: Some(now.to_string()), detail: None, files: n },
            Err(e) => BackupInfo { status: "conflict", path: None, verified_at: None, detail: Some(format!("{shown} 已存在但复核失败: {e}")), files: 0 },
        };
    }
    let tmp = root.join(format!(".{d}.incoming-{}-{}", std::process::id(), &hex::encode(Sha256::digest(now.as_bytes()))[..12]));
    let failed = |detail: String| BackupInfo { status: "failed", path: None, verified_at: None, detail: Some(detail), files: 0 };
    if let Err(e) = fs::create_dir_all(root) {
        return failed(format!("创建备份根目录失败: {e}"));
    }
    if let Err(e) = copy_dir_all(src, &tmp) {
        let _ = fs::remove_dir_all(&tmp);
        return failed(format!("复制失败: {e}"));
    }
    match verify_dir_checksums(&tmp) {
        Ok(n) => match fs::rename(&tmp, &dst) {
            Ok(()) => BackupInfo { status: "copied", path: Some(dst.display().to_string()), verified_at: Some(now.to_string()), detail: None, files: n },
            Err(e) => {
                let _ = fs::remove_dir_all(&tmp);
                failed(format!("重命名为备份目录失败: {e}"))
            }
        },
        Err(e) => {
            let _ = fs::remove_dir_all(&tmp);
            failed(format!("备份副本复核失败: {e}"))
        }
    }
}

/// 可选清理：删除 D 早于 today - keep_days 的备份目录，返回被删除的 D。
pub fn cleanup_backups(root: &Path, keep_days: u64, today: chrono::NaiveDate) -> Vec<String> {
    let mut removed = Vec::new();
    let Ok(rd) = fs::read_dir(root) else { return removed };
    for entry in rd.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        let Some(date) = timeutil::parse_date(&name) else { continue };
        if date < today - chrono::Duration::days(keep_days as i64) && entry.path().is_dir() {
            match fs::remove_dir_all(entry.path()) {
                Ok(()) => removed.push(name),
                Err(e) => tracing::warn!(dir = %name, error = %e, "删除旧备份失败"),
            }
        }
    }
    removed
}

fn parse_site_file(rel: &str, bytes: &[u8], lb: &mut LoadedBundle) {
    let mut fail = |e: anyhow::Error| {
        lb.failures.push(format!("{rel}: {e:#}"));
    };
    match rel {
        "site/index.json" => match serde_json::from_slice::<SiteIndex>(bytes) {
            Ok(v) => lb.index = Some(v),
            Err(e) => fail(e.into()),
        },
        "site/all.json" => match serde_json::from_slice::<SearchIndex>(bytes) {
            Ok(v) => lb.all = Some(v),
            Err(e) => fail(e.into()),
        },
        "coverage.json" => match serde_json::from_slice::<CoverageFile>(bytes) {
            Ok(v) => {
                lb.coverage = Some(v);
                lb.coverage_raw = Some(String::from_utf8_lossy(bytes).to_string());
            }
            Err(e) => fail(e.into()),
        },
        r if r.starts_with("site/ch/") && r.ends_with(".json") => match serde_json::from_slice::<Channel>(bytes) {
            Ok(mut ch) => {
                let stem = r.trim_start_matches("site/ch/").trim_end_matches(".json");
                if ch.id != stem {
                    fail(anyhow::anyhow!("id {} 与文件名不一致", ch.id));
                } else {
                    if ch.number.is_empty() {
                        ch.number = ch.id.clone();
                    }
                    lb.channels.push(ch);
                }
            }
            Err(e) => fail(e.into()),
        },
        r if r.starts_with("site/d/") && r.ends_with(".json") => match serde_json::from_slice::<DayProgrammes>(bytes) {
            Ok(day) => {
                let parts: Vec<&str> = r.split('/').collect();
                let stem = parts.last().copied().unwrap_or("").trim_end_matches(".json");
                let date = parts.get(2).copied().unwrap_or("");
                if day.id != stem || day.date != date || timeutil::parse_date(&day.date).is_none() {
                    fail(anyhow::anyhow!("分片路径与内容不一致 (id={}, date={})", day.id, day.date));
                } else if let Some(bad) = day.programmes.iter().find(|p| timeutil::epoch_of(&p.s).is_none() || timeutil::epoch_of(&p.e).is_none()) {
                    fail(anyhow::anyhow!("时间格式非法: s={} e={}", bad.s, bad.e));
                } else {
                    lb.days.push(day);
                }
            }
            Err(e) => fail(e.into()),
        },
        _ => {}
    }
}

/// 归一化 index.json（与 scripts/build_bundle.py 的 norm_index 一致）：去掉 generatedAt 与各频道的 now/next，
/// 再按键排序紧凑输出。
fn normalize_index(bytes: &[u8]) -> Result<Vec<u8>> {
    let mut v: Value = serde_json::from_slice(bytes).context("index.json 不是合法 JSON")?;
    if let Value::Object(top) = &mut v {
        top.remove("generatedAt");
        if let Some(Value::Array(chs)) = top.get_mut("channels") {
            for c in chs {
                if let Value::Object(m) = c {
                    m.remove("now");
                    m.remove("next");
                }
            }
        }
    }
    Ok(canonical_json(&v).into_bytes())
}

/// Python `json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False)` 的等价输出。
pub fn canonical_json(v: &Value) -> String {
    let mut out = String::new();
    write_canonical(v, &mut out);
    out
}

fn write_canonical(v: &Value, out: &mut String) {
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => out.push_str(&n.to_string()),
        Value::String(s) => out.push_str(&serde_json::to_string(s).expect("string serializes")),
        Value::Array(a) => {
            out.push('[');
            for (i, x) in a.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_canonical(x, out);
            }
            out.push(']');
        }
        Value::Object(m) => {
            let mut keys: Vec<&String> = m.keys().collect();
            keys.sort();
            out.push('{');
            for (i, k) in keys.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                out.push_str(&serde_json::to_string(k).expect("key serializes"));
                out.push(':');
                write_canonical(&m[*k], out);
            }
            out.push('}');
        }
    }
}

/// 把一个校验通过的 bundle 写入数据库（单事务）。返回 (status, stats)。
fn write_bundle(conn: &Connection, lb: &LoadedBundle, ingested_at: &str) -> Result<(&'static str, BundleStats)> {
    let tx = conn.unchecked_transaction()?;
    let manifest = lb.manifest.as_ref().context("manifest 缺失")?;
    let mut stats = BundleStats { verified_files: lb.verified, total_files: lb.total_files, ..BundleStats::default() };
    let ok = lb.status == "ok";
    if ok {
        stats.channels = lb.channels.len();
        stats.day_shards = lb.days.len();
        stats.programmes = lb.days.iter().map(|d| d.programmes.len()).sum();
    }
    let failed_json = serde_json::to_string(&lb.failures)?;
    let window_json = serde_json::to_string(&manifest.window)?;
    let sources_json = serde_json::to_string(&manifest.sources)?;
    let publishable_json = serde_json::to_string(&manifest.publishable_sources)?;
    let coverage_summary = match &manifest.coverage {
        Some(c) => Some(serde_json::to_string(c)?),
        None => None,
    };
    let registry_channels = lb.index.as_ref().and_then(|i| i.coverage.as_ref()).and_then(|c| c.registry_channels);
    let channels_with_programmes = lb.index.as_ref().and_then(|i| i.coverage.as_ref()).and_then(|c| c.channels_with_programmes);
    tx.execute(
        "INSERT OR REPLACE INTO bundles (d, path, generated_at, upstream_generated_at, status, verified_files, total_files, failed_files, file_count, file_bytes, window, sources, publishable_sources, coverage_summary, registry_channels, channels_with_programmes, manifest_json, channels, programmes, ingested_at, is_latest)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16, ?17, ?18, ?19, ?20, 0)",
        params![
            manifest.d,
            lb.dir_str,
            manifest.generated_at,
            manifest.upstream_generated_at,
            lb.status,
            lb.verified as i64,
            lb.total_files as i64,
            failed_json,
            manifest.files.as_ref().and_then(|f| f.count),
            manifest.files.as_ref().and_then(|f| f.bytes),
            window_json,
            sources_json,
            publishable_json,
            coverage_summary,
            registry_channels,
            channels_with_programmes,
            lb.manifest_raw,
            stats.channels as i64,
            stats.programmes as i64,
            ingested_at,
        ],
    )?;
    if !ok {
        update_latest(&tx)?;
        tx.commit()?;
        return Ok((lb.status, stats));
    }

    // 1) ch/<id>.json：频道属性（别名、频率等）
    for ch in &lb.channels {
        let v = store::channel_values(ch, ingested_at)?;
        tx.execute(
            "INSERT INTO channels (id, number, name, media_type, level, status, province, gb, logo, logo_cdn, aliases, frequencies, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13)
             ON CONFLICT(id) DO UPDATE SET number = excluded.number, name = excluded.name, media_type = excluded.media_type,
               level = excluded.level, status = excluded.status, province = excluded.province, gb = excluded.gb,
               logo = COALESCE(excluded.logo, channels.logo),
               logo_cdn = COALESCE(excluded.logo_cdn, channels.logo_cdn),
               aliases = excluded.aliases, frequencies = excluded.frequencies, updated_at = excluded.updated_at",
            params_from_iter(v.iter()),
        )?;
    }
    // 2) index.json：公开面频道的基础字段
    if let Some(idx) = &lb.index {
        for c in &idx.channels {
            tx.execute(
                "INSERT INTO channels (id, number, name, media_type, level, province, gb, logo, logo_cdn, updated_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)
                 ON CONFLICT(id) DO UPDATE SET
                   number = CASE WHEN excluded.number != '' THEN excluded.number ELSE channels.number END,
                   name = CASE WHEN excluded.name != '' THEN excluded.name ELSE channels.name END,
                   media_type = excluded.media_type, level = excluded.level, province = excluded.province, gb = excluded.gb,
                   logo = COALESCE(excluded.logo, channels.logo),
                   logo_cdn = COALESCE(excluded.logo_cdn, channels.logo_cdn), updated_at = excluded.updated_at",
                params![c.id, c.number, c.name, c.media_type, c.level, c.province, c.gb, c.logo, c.logo_cdn, ingested_at],
            )?;
        }
    }
    // 3) all.json：全库频道登记 + 搜索字段（别名、拼音首字母）
    if let Some(all) = &lb.all {
        apply_search_index(&tx, all, ingested_at)?;
    }
    // 4) d/<date>/<id>.json：节目单（整日替换）
    let mut touched: HashSet<String> = HashSet::new();
    for day in &lb.days {
        tx.execute("INSERT OR IGNORE INTO channels (id, updated_at) VALUES (?1, ?2)", params![day.id, ingested_at])?;
        tx.execute("DELETE FROM programmes WHERE channel_id = ?1 AND date = ?2", params![day.id, day.date])?;
        for (i, p) in day.programmes.iter().enumerate() {
            let s_epoch = timeutil::epoch_of(&p.s).with_context(|| format!("{}: 非法开始时间 {}", day.id, p.s))?;
            let e_epoch = timeutil::epoch_of(&p.e).with_context(|| format!("{}: 非法结束时间 {}", day.id, p.e))?;
            tx.execute(
                "INSERT INTO programmes (channel_id, date, idx, s, e, s_epoch, e_epoch, s_date, title, description, category, rating, source)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13)",
                params![
                    day.id,
                    day.date,
                    i as i64,
                    p.s,
                    p.e,
                    s_epoch,
                    e_epoch,
                    timeutil::fmt_epoch_date(s_epoch),
                    p.title,
                    p.desc,
                    p.category,
                    p.rating,
                    day.source,
                ],
            )?;
        }
        let source: Option<&str> = if day.source.is_empty() { None } else { Some(day.source.as_str()) };
        tx.execute(
            "INSERT INTO channel_days (channel_id, date, count, source) VALUES (?1, ?2, ?3, ?4)
             ON CONFLICT(channel_id, date) DO UPDATE SET count = excluded.count, source = COALESCE(excluded.source, channel_days.source)",
            params![day.id, day.date, day.programmes.len() as i64, source],
        )?;
        touched.insert(day.id.clone());
    }
    for id in &touched {
        tx.execute(
            "UPDATE channels SET
               has_programmes = EXISTS(SELECT 1 FROM programmes p WHERE p.channel_id = channels.id),
               programme_count = (SELECT COUNT(*) FROM programmes p WHERE p.channel_id = channels.id),
               first_date = (SELECT MIN(date) FROM channel_days d WHERE d.channel_id = channels.id AND d.count > 0),
               last_date = (SELECT MAX(date) FROM channel_days d WHERE d.channel_id = channels.id AND d.count > 0)
             WHERE id = ?1",
            params![id],
        )?;
    }
    // 5) sources / coverage：只让最新 D 覆盖
    let newest: String = tx.query_row("SELECT COALESCE(MAX(d), '') FROM bundles WHERE status = 'ok'", [], |r| r.get(0))?;
    if let Some(cov) = &lb.coverage {
        if manifest.d >= newest {
            let tiers = cov.faces.as_ref().map(|f| f.source_tier.clone()).unwrap_or_default();
            let mut ids: BTreeSet<String> = BTreeSet::new();
            ids.extend(cov.by_source_channels.keys().cloned());
            ids.extend(cov.by_source_programmes.keys().cloned());
            ids.extend(manifest.sources.iter().cloned());
            for id in ids {
                let channels = cov.by_source_channels.get(&id).copied();
                let programmes = cov.by_source_programmes.get(&id).copied();
                let tier = tiers.get(&id).cloned();
                let license = cov.faces.as_ref().and_then(|f| f.source_license.get(&id)).cloned();
                let publishable = manifest.publishable_sources.iter().any(|s| s == &id);
                tx.execute(
                    "INSERT INTO sources (id, tier, license, publishable, channels, programmes, last_status, last_d, updated_at)
                     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)
                     ON CONFLICT(id) DO UPDATE SET tier = excluded.tier, license = COALESCE(excluded.license, sources.license),
                       publishable = excluded.publishable, channels = excluded.channels,
                       programmes = excluded.programmes, last_status = excluded.last_status, last_d = excluded.last_d, updated_at = excluded.updated_at",
                    params![
                        id,
                        tier,
                        license,
                        publishable as i64,
                        channels,
                        programmes,
                        if channels.is_some() { "ok" } else { "no-data" },
                        manifest.d,
                        ingested_at,
                    ],
                )?;
            }
            tx.execute(
                "INSERT OR REPLACE INTO coverage (d, attempted, publishable, with_data_any_face, stripped_padded, by_source_channels, by_source_programmes, faces, collection_only, uncovered, window, raw, updated_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13)",
                params![
                    cov.d,
                    cov.attempted,
                    cov.publishable,
                    cov.with_data_any_face,
                    cov.stripped_padded,
                    serde_json::to_string(&cov.by_source_channels)?,
                    serde_json::to_string(&cov.by_source_programmes)?,
                    cov.faces.as_ref().map(serde_json::to_string).transpose()?,
                    serde_json::to_string(&cov.collection_only)?,
                    serde_json::to_string(&cov.uncovered)?,
                    serde_json::to_string(&cov.window)?,
                    lb.coverage_raw.as_deref().unwrap_or("{}"),
                    ingested_at,
                ],
            )?;
        }
    }
    update_latest(&tx)?;
    tx.commit()?;
    Ok(("ok", stats))
}


/// all.json（cnepg/search/v1）→ 全库频道登记 + 搜索字段（别名、拼音首字母）。只补搜索字段，不覆盖 ch/ 已写入的属性。
pub fn apply_search_index(conn: &Connection, all: &SearchIndex, updated_at: &str) -> Result<()> {
    for item in &all.items {
        if item.len() < 6 {
            continue;
        }
        let facets: Vec<&str> = item[3].split('|').collect();
        let (media_type, level, gb) = match facets.as_slice() {
            [m, l, g, ..] => (m.to_string(), l.to_string(), g.to_string()),
            _ => (String::from("tv"), String::new(), String::new()),
        };
        let aliases: Vec<String> = item[4].split_whitespace().map(str::to_string).collect();
        let aliases_json = serde_json::to_string(&aliases)?;
        conn.execute(
            "INSERT INTO channels (id, number, name, media_type, level, gb, aliases, pinyin, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)
             ON CONFLICT(id) DO UPDATE SET
               aliases = CASE WHEN excluded.aliases != '[]' THEN excluded.aliases ELSE channels.aliases END,
               pinyin = CASE WHEN excluded.pinyin != '' THEN excluded.pinyin ELSE channels.pinyin END,
               number = CASE WHEN channels.number = '' THEN excluded.number ELSE channels.number END,
               name = CASE WHEN channels.name = '' THEN excluded.name ELSE channels.name END,
               updated_at = excluded.updated_at",
            params![item[0], item[1], item[2], media_type, level, gb, aliases_json, item[5], updated_at],
        )?;
    }
    Ok(())
}

/// 应用 bundle 之外的外部搜索索引（CNEPG_SEARCH_INDEX，例如仓库根的 site/all.json）。返回是否写入了数据。
pub async fn apply_search_index_file(ctx: &AppCtx, path: &Path) -> Result<bool> {
    let path = path.to_path_buf();
    let shown = path.display().to_string();
    let all = tokio::task::spawn_blocking(move || -> Result<SearchIndex> {
        let bytes = fs::read(&path).with_context(|| format!("读取 {} 失败", path.display()))?;
        serde_json::from_slice(&bytes).with_context(|| format!("{} 不是 cnepg/search/v1", path.display()))
    })
    .await
    .context("读取搜索索引的任务失败")??;
    let updated_at = timeutil::fmt_iso(&ctx.clock.now());
    let n = ctx
        .store
        .with(move |c| {
            let tx = c.unchecked_transaction()?;
            apply_search_index(&tx, &all, &updated_at)?;
            tx.commit()?;
            Ok(all.items.len())
        })
        .await?;
    if n > 0 {
        ctx.store.bump_generation();
    }
    tracing::info!(path = %shown, items = n, "applied external search index");
    Ok(n > 0)
}

fn update_latest(tx: &rusqlite::Transaction<'_>) -> Result<()> {
    tx.execute(
        "UPDATE bundles SET is_latest = CASE WHEN status = 'ok' AND d = (SELECT MAX(d) FROM bundles WHERE status = 'ok') THEN 1 ELSE 0 END",
        [],
    )?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn canonical_json_matches_python_jdump() {
        // Python: json.dumps({"b": 1, "a": "中", "z": [True, None, "x"y"]}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        let v = json!({"z": [true, null, "x\"y"], "b": 1, "a": "中"});
        assert_eq!(canonical_json(&v), "{\"a\":\"中\",\"b\":1,\"z\":[true,null,\"x\\\"y\"]}");
    }

    #[test]
    fn normalized_index_drops_volatile_fields() {
        let bytes = br#"{"generatedAt":"2026-12-05T02:17:03+08:00","channels":[{"id":"a","now":{"s":"x"},"next":null}],"window":{"D":"2026-12-05"}}"#;
        let out = normalize_index(bytes).expect("normalize");
        let s = String::from_utf8(out).expect("utf8");
        assert_eq!(s, "{\"channels\":[{\"id\":\"a\"}],\"window\":{\"D\":\"2026-12-05\"}}");
    }

    #[test]
    fn safe_join_rejects_escape() {
        let root = Path::new("/srv/bundle");
        assert_eq!(safe_join(root, "site/index.json"), Some(PathBuf::from("/srv/bundle/site/index.json")));
        assert_eq!(safe_join(root, "../etc/passwd"), None);
        assert_eq!(safe_join(root, "/abs"), None);
    }

    #[test]
    fn canonicalizer_ignores_key_order() {
        let a: Value = serde_json::from_str(r#"{"b":{"y":1,"x":2},"a":[1,2]}"#).expect("json");
        let b: Value = serde_json::from_str(r#"{"a":[1,2],"b":{"x":2,"y":1}}"#).expect("json");
        assert_eq!(canonical_json(&a), canonical_json(&b));
        assert!(canonical_json(&a).contains("\"b\":{\"x\":2,\"y\":1}"));
    }
}
