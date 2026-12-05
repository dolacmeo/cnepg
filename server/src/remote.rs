//! 远端 bundle：从 CNEPG_BUNDLE_URLS 下载 .tar.gz / .tgz / .tar，解压到 <data_dir>/downloads/ 后交给 ingest。
use std::{
    fs,
    io::Read,
    path::{Component, Path, PathBuf},
    time::Duration,
};

use anyhow::{Context, Result, bail};
use flate2::read::GzDecoder;

use crate::config::Config;

/// 拉取全部远端 bundle；单个失败只记录告警。返回可 ingest 的目录。
pub async fn pull_bundles(cfg: &Config) -> Result<Vec<PathBuf>> {
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(600))
        .user_agent(concat!("cnepg-server/", env!("CARGO_PKG_VERSION")))
        .build()?;
    let downloads = cfg.data_dir.join("downloads");
    fs::create_dir_all(&downloads)?;
    let mut out = Vec::new();
    for url in &cfg.bundle_urls {
        match pull_one(&client, url, &downloads).await {
            Ok(dir) => out.push(dir),
            Err(e) => tracing::warn!(url, error = format!("{e:#}"), "拉取远端 bundle 失败"),
        }
    }
    Ok(out)
}

async fn pull_one(client: &reqwest::Client, url: &str, downloads: &Path) -> Result<PathBuf> {
    let resp = client.get(url).send().await?.error_for_status()?;
    let name = archive_name(url)?;
    let bytes = resp.bytes().await?;
    let dest = downloads.join(&name);
    fs::write(&dest, &bytes).with_context(|| format!("写入 {} 失败", dest.display()))?;
    let stem = name
        .trim_end_matches(".tar.gz")
        .trim_end_matches(".tgz")
        .trim_end_matches(".tar")
        .to_string();
    let dir = downloads.join(format!("{stem}-extracted"));
    if dir.exists() {
        fs::remove_dir_all(&dir)?;
    }
    fs::create_dir_all(&dir)?;
    let cursor = std::io::Cursor::new(bytes.as_ref());
    if name.ends_with(".tar.gz") || name.ends_with(".tgz") {
        extract(tar::Archive::new(GzDecoder::new(cursor)), &dir)?;
    } else if name.ends_with(".tar") {
        extract(tar::Archive::new(cursor), &dir)?;
    } else {
        bail!("{}: 不支持的归档格式（需 .tar.gz / .tgz / .tar）", name);
    }
    let root = find_bundle_root(&dir)?;
    tracing::info!(url, dir = %root.display(), "远端 bundle 已下载并解压");
    Ok(root)
}

fn archive_name(url: &str) -> Result<String> {
    let parsed = reqwest::Url::parse(url).context("URL 无效")?;
    let last = match parsed.path_segments() {
        Some(mut segments) => segments.rfind(|p| !p.is_empty()).unwrap_or(""),
        None => "",
    };
    let clean: String = last
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
        .collect();
    if clean.is_empty() {
        bail!("无法从 URL 推断文件名: {url}");
    }
    Ok(clean)
}

fn extract<R: Read>(mut archive: tar::Archive<R>, dest: &Path) -> Result<()> {
    for entry in archive.entries()? {
        let mut entry = entry?;
        let path = entry.path()?.into_owned();
        let safe = path
            .components()
            .all(|c| matches!(c, Component::Normal(_) | Component::CurDir));
        if !safe {
            bail!("归档含非法路径: {}", path.display());
        }
        if !entry.unpack_in(dest)? {
            bail!("归档条目被跳过: {}", path.display());
        }
    }
    Ok(())
}

/// 解压目录可能再包一层（bundle-2026-12-05/manifest.json）：找到含 manifest.json 的那一层。
fn find_bundle_root(dir: &Path) -> Result<PathBuf> {
    if dir.join("manifest.json").is_file() {
        return Ok(dir.to_path_buf());
    }
    let mut candidates = Vec::new();
    for entry in fs::read_dir(dir)?.flatten() {
        if entry.path().join("manifest.json").is_file() {
            candidates.push(entry.path());
        }
    }
    candidates.sort();
    match candidates.len() {
        1 => Ok(candidates.remove(0)),
        n => bail!("解压目录 {} 中找到 {n} 个含 manifest.json 的子目录", dir.display()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn archive_name_from_url() {
        assert_eq!(archive_name("https://x.example/releases/bundle-2026-12-05.tar.gz").unwrap(), "bundle-2026-12-05.tar.gz");
        assert_eq!(archive_name("https://x.example/b.tgz?download=1").unwrap(), "b.tgz");
        assert!(archive_name("https://x.example/").is_err());
    }
}
