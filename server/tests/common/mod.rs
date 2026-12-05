//! 集成测试辅助：用 fixture bundle 起一个真实的 HTTP 服务。
#![allow(dead_code)]

use std::{
    collections::HashMap,
    path::{Path, PathBuf},
};

use axum::{http::{header, HeaderMap, StatusCode}, response::IntoResponse, routing::get, Router};
use cnepg_server::{AppCtx, Clock, build_context, build_router, config::Config, ingest, timeutil};
use serde_json::Value;
use tempfile::TempDir;

/// fixture 路径：tests/fixtures/<name>
pub fn fixture(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests").join("fixtures").join(name)
}

/// 测试用配置：临时数据目录、随机端口、关闭周期刷新。
pub fn test_config(data_dir: PathBuf, bundle_dirs: Vec<PathBuf>, bundle_urls: Vec<String>) -> Config {
    Config {
        listen: "127.0.0.1:0".parse().expect("addr"),
        data_dir,
        bundle_dirs,
        bundle_urls,
        refresh_secs: 0,
        cache_ttl_secs: 300,
        now_next_ttl_secs: 15,
        programmes_ttl_secs: 3600,
        cache_capacity: 64,
        search_index: None,
        mcp_allowed_hosts: vec![],
        backup_bundles: true,
        backup_keep_days: 0,
    }
}

/// 运行中的测试服务。
pub struct TestServer {
    pub addr: String,
    pub ctx: AppCtx,
    pub data: TempDir,
}

impl TestServer {
    pub fn url(&self, path: &str) -> String {
        format!("http://{}{path}", self.addr)
    }
}

/// 固定时钟（Asia/Shanghai）。
pub fn fixed_clock(iso: &str) -> Clock {
    Clock::fixed(timeutil::parse_iso(iso).expect("iso"))
}

/// 用给定配置起服务；ingest_now 为 true 时先 ingest 一轮（必须无失败）。
pub async fn start_with(cfg: Config, clock: Option<Clock>, ingest_now: bool) -> TestServer {
    let data = TempDir::new().expect("tempdir");
    let cfg = Config { data_dir: data.path().join("data"), ..cfg };
    let ctx = build_context(cfg, clock.unwrap_or_default()).await.expect("context");
    if ingest_now {
        let report = ingest::ingest_all(&ctx, false).await;
        assert_eq!(report.failed(), 0, "{}", report.summary());
    }
    let app = build_router(ctx.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr").to_string();
    tokio::spawn(async move {
        axum::serve(listener, app).await.expect("serve");
    });
    TestServer { addr, ctx, data }
}

/// 默认 fixture + 固定时钟 + 立即 ingest。
pub async fn start_at(iso: &str) -> TestServer {
    start_with(test_config(PathBuf::new(), vec![fixture("bundle-2026-12-05")], vec![]), Some(fixed_clock(iso)), true).await
}

/// 默认：只挂好的 fixture，并立即 ingest。
pub async fn start() -> TestServer {
    start_with(test_config(PathBuf::new(), vec![fixture("bundle-2026-12-05")], vec![]), None, true).await
}

pub async fn get_json(url: &str) -> (StatusCode, HeaderMap, Value) {
    let (status, headers, text) = get_text(url).await;
    let body = serde_json::from_str(&text).unwrap_or_else(|e| panic!("json from {url}: {e}: {text}"));
    (status, headers, body)
}

pub async fn get_text(url: &str) -> (StatusCode, HeaderMap, String) {
    let client = reqwest::Client::new();
    let resp = client.get(url).send().await.expect("send");
    let status = resp.status();
    let headers = resp.headers().clone();
    let text = resp.text().await.expect("body");
    (status, headers, text)
}

/// 裸 HTTP/1.1 GET（不自动解压），用于验证 gzip 字节与原始响应头。
pub async fn raw_get(addr: &str, path: &str, headers: &[(&str, &str)]) -> (u16, HashMap<String, String>, Vec<u8>) {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let mut stream = tokio::net::TcpStream::connect(addr).await.expect("connect");
    let mut req = format!("GET {path} HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\n");
    for (k, v) in headers {
        req.push_str(&format!("{k}: {v}\r\n"));
    }
    req.push_str("\r\n");
    stream.write_all(req.as_bytes()).await.expect("write");
    let mut buf = Vec::new();
    stream.read_to_end(&mut buf).await.expect("read");
    let split = buf.windows(4).position(|w| w == b"\r\n\r\n").expect("header end");
    let head = String::from_utf8_lossy(&buf[..split]).to_string();
    let mut lines = head.lines();
    let status_line = lines.next().unwrap_or_default();
    let status: u16 = status_line.split_whitespace().nth(1).and_then(|s| s.parse().ok()).expect("status");
    let mut map = HashMap::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            map.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }
    (status, map, buf[split + 4..].to_vec())
}

/// 把目录打成 tar.gz（带顶层目录名），供远端拉取测试使用。
pub fn tar_gz_dir(root: &Path, top: &str) -> Vec<u8> {
    fn walk(dir: &Path, out: &mut Vec<PathBuf>) {
        let mut entries: Vec<PathBuf> = std::fs::read_dir(dir).expect("read_dir").flatten().map(|e| e.path()).collect();
        entries.sort();
        for p in entries {
            if p.is_dir() {
                walk(&p, out);
            } else {
                out.push(p);
            }
        }
    }
    let mut files = Vec::new();
    walk(root, &mut files);
    let mut builder = tar::Builder::new(flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast()));
    for f in files {
        let rel = f.strip_prefix(root).expect("rel").to_string_lossy().replace('\\', "/");
        let mut file = std::fs::File::open(&f).expect("open");
        let mut h = tar::Header::new_gnu();
        h.set_size(file.metadata().expect("meta").len());
        h.set_mode(0o644);
        h.set_cksum();
        builder.append_data(&mut h, format!("{top}/{rel}"), &mut file).expect("append");
    }
    builder.into_inner().expect("gz").finish().expect("finish")
}

/// 起一个只提供 tar.gz 的静态服务，返回其 URL。
pub async fn serve_bytes(path: &str, content_type: &'static str, bytes: Vec<u8>) -> String {
    let bytes = axum::body::Bytes::from(bytes);
    let app = Router::new().route(
        path,
        get(move || {
            let bytes = bytes.clone();
            async move { ([(header::CONTENT_TYPE, content_type)], bytes).into_response() }
        }),
    );
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.expect("bind");
    let addr = listener.local_addr().expect("addr");
    tokio::spawn(async move { axum::serve(listener, app).await.expect("serve") });
    format!("http://{addr}{path}")
}
