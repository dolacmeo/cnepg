//! 配置：全部来自环境变量（无 TOML 文件），缺省值适合本机开发。
//!
//! | 变量 | 默认 | 说明 |
//! |---|---|---|
//! | CNEPG_LISTEN | 127.0.0.1:8080 | 监听地址 |
//! | CNEPG_DATA_DIR | ./data | SQLite 与下载目录 |
//! | CNEPG_BUNDLE_DIRS | （空） | 本地 bundle 目录列表，冒号分隔（Windows 也接受 ; 或 ,） |
//! | CNEPG_BUNDLE_URLS | （空） | 远端 bundle（.tar.gz / .tar）URL 列表，; 或空白分隔 |
//! | CNEPG_REFRESH_SECS | 3600 | 周期性重新扫描/拉取的间隔；0 关闭 |
//! | CNEPG_CACHE_TTL_SECS | 300 | 列表类接口的服务端缓存 TTL |
//! | CNEPG_NOW_NEXT_TTL_SECS | 15 | now-next 的服务端缓存 TTL |
//! | CNEPG_PROGRAMMES_TTL_SECS | 3600 | 节目单/XMLTV 的 Cache-Control max-age |
//! | CNEPG_CACHE_CAPACITY | 1024 | LRU 条目上限 |
//! | CNEPG_BACKUP_BUNDLES | true | 校验通过的 bundle 完整复制到 <data_dir>/bundles/<D>/（append-only：已存在且 checksums 一致则跳过，不一致则拒绝并记录） |
//! | CNEPG_BACKUP_KEEP_DAYS | 0 | 备份保留天数（按 D 距今天计）；0 = 永久保留 |
//! | CNEPG_MCP_ALLOWED_HOSTS | （空=全部） | MCP 端点 /mcp 允许的 Host 头（host 或 host:port），; 或 , 分隔；默认只允许 localhost / 127.0.0.1 / ::1 |
//! | CNEPG_SEARCH_INDEX | （空） | bundle 之外的全库搜索索引 all.json 路径（当前 bundle 不含 all.json 时用它补别名与拼音首字母） |
use std::{env, net::SocketAddr, path::PathBuf};

use anyhow::{Context, Result, bail};

/// 服务配置。
#[derive(Debug, Clone)]
pub struct Config {
    pub listen: SocketAddr,
    pub data_dir: PathBuf,
    pub bundle_dirs: Vec<PathBuf>,
    pub bundle_urls: Vec<String>,
    pub refresh_secs: u64,
    pub cache_ttl_secs: u64,
    pub now_next_ttl_secs: u64,
    pub programmes_ttl_secs: u64,
    pub cache_capacity: u64,
    /// bundle 之外的全库搜索索引（all.json）路径；可选
    pub search_index: Option<PathBuf>,
    /// MCP /mcp 允许的 Host（DNS 重绑定防护）；为空表示允许全部
    pub mcp_allowed_hosts: Vec<String>,
    /// 校验通过的 bundle 完整复制到 <data_dir>/bundles/<D>/（append-only 长期备份）
    pub backup_bundles: bool,
    /// 备份保留天数；0 = 永久保留
    pub backup_keep_days: u64,
}

impl Config {
    /// 从环境变量读取；非法值返回带变量名的错误。
    pub fn from_env() -> Result<Self> {
        Ok(Self {
            listen: env::var("CNEPG_LISTEN")
                .unwrap_or_else(|_| "127.0.0.1:8080".into())
                .parse()
                .context("CNEPG_LISTEN 应为 ip:port，例如 127.0.0.1:8080")?,
            data_dir: PathBuf::from(env::var("CNEPG_DATA_DIR").unwrap_or_else(|_| "./data".into())),
            bundle_dirs: split_list(&env::var("CNEPG_BUNDLE_DIRS").unwrap_or_default(), true)
                .into_iter()
                .map(PathBuf::from)
                .collect(),
            bundle_urls: split_list(&env::var("CNEPG_BUNDLE_URLS").unwrap_or_default(), false),
            refresh_secs: env_u64("CNEPG_REFRESH_SECS", 3600)?,
            cache_ttl_secs: env_u64("CNEPG_CACHE_TTL_SECS", 300)?,
            now_next_ttl_secs: env_u64("CNEPG_NOW_NEXT_TTL_SECS", 15)?,
            programmes_ttl_secs: env_u64("CNEPG_PROGRAMMES_TTL_SECS", 3600)?,
            cache_capacity: env_u64("CNEPG_CACHE_CAPACITY", 1024)?,
            search_index: env::var("CNEPG_SEARCH_INDEX").ok().filter(|s| !s.trim().is_empty()).map(PathBuf::from),
            mcp_allowed_hosts: split_list(&env::var("CNEPG_MCP_ALLOWED_HOSTS").unwrap_or_default(), false),
            backup_bundles: env_bool("CNEPG_BACKUP_BUNDLES", true)?,
            backup_keep_days: env_u64("CNEPG_BACKUP_KEEP_DAYS", 0)?,
        })
    }

    /// 供日志输出的摘要。
    pub fn summary(&self) -> String {
        format!(
            "listen={} data_dir={} bundle_dirs={:?} bundle_urls={} refresh_secs={} cache_ttl={}s now_next_ttl={}s",
            self.listen,
            self.data_dir.display(),
            self.bundle_dirs.iter().map(|p| p.display().to_string()).collect::<Vec<_>>(),
            self.bundle_urls.len(),
            self.refresh_secs,
            self.cache_ttl_secs,
            self.now_next_ttl_secs
        )
    }
}

fn env_bool(key: &str, default: bool) -> Result<bool> {
    match env::var(key) {
        Ok(v) if !v.trim().is_empty() => match v.trim().to_ascii_lowercase().as_str() {
            "true" | "1" | "yes" | "on" => Ok(true),
            "false" | "0" | "no" | "off" => Ok(false),
            _ => bail!("{key} 应为 true/false"),
        },
        _ => Ok(default),
    }
}

fn env_u64(key: &str, default: u64) -> Result<u64> {
    match env::var(key) {
        Ok(v) if !v.trim().is_empty() => v.trim().parse().with_context(|| format!("{key} 应为非负整数")),
        _ => Ok(default),
    }
}

/// 拆分列表。按约定用冒号分隔；为兼容 Windows 盘符（`D:/a:D:/b`），单个字母后紧跟 `/` 或 `\` 的冒号视为盘符。
/// 同时接受 `;`、`,` 与空白作为分隔符。URL 列表（`colon_sep = false`）不按冒号拆分。
pub fn split_list(raw: &str, colon_sep: bool) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    let chars: Vec<char> = raw.chars().collect();
    for (i, c) in chars.iter().enumerate() {
        match c {
            ';' | ',' | ' ' | '\t' | '\n' | '\r' => flush(&mut out, &mut cur),
            ':' if colon_sep => {
                let drive = cur.chars().count() == 1
                    && cur.chars().next().is_some_and(|c| c.is_ascii_alphabetic())
                    && matches!(chars.get(i + 1), Some('/') | Some('\\'));
                if drive {
                    cur.push(':');
                } else {
                    flush(&mut out, &mut cur);
                }
            }
            _ => cur.push(*c),
        }
    }
    flush(&mut out, &mut cur);
    out
}

fn flush(out: &mut Vec<String>, cur: &mut String) {
    let s = cur.trim().to_string();
    cur.clear();
    if !s.is_empty() {
        out.push(s);
    }
}

#[cfg(test)]
mod tests {
    use super::split_list;

    #[test]
    fn colon_separated_with_drive_letters() {
        assert_eq!(split_list("D:/a:D:/b", true), vec!["D:/a", "D:/b"]);
        assert_eq!(split_list("/srv/bundles:/srv/archive", true), vec!["/srv/bundles", "/srv/archive"]);
    }

    #[test]
    fn also_accepts_semicolon_comma_and_whitespace() {
        assert_eq!(split_list("D:\\a;E:\\b", true), vec!["D:\\a", "E:\\b"]);
        assert_eq!(split_list(" a , b ", true), vec!["a", "b"]);
        assert_eq!(split_list("", true), Vec::<String>::new());
    }

    #[test]
    fn urls_are_not_split_on_colon() {
        assert_eq!(
            split_list("https://x/b.tar.gz;https://y/b.tar.gz", false),
            vec!["https://x/b.tar.gz", "https://y/b.tar.gz"]
        );
    }
}
