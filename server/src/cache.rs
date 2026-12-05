//! HTTP 缓存：moka LRU（两条 TTL 通道）+ ETag / Cache-Control；数据重新入库后整体失效。
//!
//! - 热通道：`/v1/now-next`，TTL = CNEPG_NOW_NEXT_TTL_SECS
//! - 冷通道：其余 `/v1/*` GET 成功响应，TTL = max(CNEPG_CACHE_TTL_SECS, CNEPG_PROGRAMMES_TTL_SECS)
//! - 键 = 数据代次 | 完整 URI | 是否接受 gzip；`If-None-Match` 命中返回 304
use std::{collections::HashMap, sync::Arc, time::Duration};

use axum::{
    body::{Body, Bytes, to_bytes},
    extract::State,
    http::{header, HeaderMap, HeaderName, StatusCode},
    middleware::Next,
    response::{IntoResponse, Response},
};
use moka::future::Cache;
use sha2::{Digest, Sha256};

use crate::{AppCtx, config::Config};

/// 缓存的响应（头部 + 正文）。
#[derive(Clone)]
pub struct CachedResponse {
    pub status: StatusCode,
    pub headers: HeaderMap,
    pub body: Bytes,
}

impl CachedResponse {
    fn to_response(&self) -> Response {
        let mut builder = Response::builder().status(self.status);
        for (k, v) in self.headers.iter() {
            builder = builder.header(k, v);
        }
        builder.body(Body::from(self.body.clone())).expect("cached response body")
    }
}

/// HTTP 缓存。
pub struct HttpCache {
    hot: Cache<String, Arc<CachedResponse>>,
    cold: Cache<String, Arc<CachedResponse>>,
    pub hot_ttl: Duration,
    pub cold_ttl: Duration,
}

/// 命中策略：返回 (是否热通道, Cache-Control 值)。None 表示不缓存。
fn policy(path: &str, cfg: &Config) -> Option<(bool, String)> {
    if path == "/v1/now-next" {
        return Some((true, format!("public, max-age={}", cfg.now_next_ttl_secs)));
    }
    if !path.starts_with("/v1/") || path == "/v1/health" {
        return None;
    }
    if path.contains("/programs") || path == "/v1/xmltv" {
        return Some((false, format!("public, max-age={}, stale-while-revalidate=86400", cfg.programmes_ttl_secs)));
    }
    Some((false, format!("public, max-age={}", cfg.cache_ttl_secs)))
}

impl HttpCache {
    /// 按配置构建两条通道。
    pub fn new(cfg: &Config) -> Self {
        let capacity = cfg.cache_capacity.max(16);
        let hot_ttl = Duration::from_secs(cfg.now_next_ttl_secs.max(1));
        let cold_ttl = Duration::from_secs(cfg.cache_ttl_secs.max(cfg.programmes_ttl_secs).max(1));
        HttpCache {
            hot: Cache::builder().max_capacity(capacity).time_to_live(hot_ttl).build(),
            cold: Cache::builder().max_capacity(capacity).time_to_live(cold_ttl).build(),
            hot_ttl,
            cold_ttl,
        }
    }

    /// 全部失效（ingest 之后调用）。
    pub fn clear(&self) {
        self.hot.invalidate_all();
        self.cold.invalidate_all();
    }

    /// 当前条目数（健康检查用）；先清空 moka 的待处理队列以保证准确。
    pub async fn entry_count(&self) -> u64 {
        self.hot.run_pending_tasks().await;
        self.cold.run_pending_tasks().await;
        self.hot.entry_count() + self.cold.entry_count()
    }

    fn cache(&self, hot: bool) -> &Cache<String, Arc<CachedResponse>> {
        if hot {
            &self.hot
        } else {
            &self.cold
        }
    }
}

/// axum 中间件。
pub async fn middleware(State(ctx): State<AppCtx>, req: axum::extract::Request, next: Next) -> Response {
    let method = req.method().clone();
    let uri = req.uri().clone();
    let path = uri.path().to_string();
    let Some((hot, cache_control)) = policy(&path, &ctx.cfg) else {
        return next.run(req).await;
    };
    if method != axum::http::Method::GET {
        return next.run(req).await;
    }
    let accepts_gzip = header_flag(req.headers(), &header::ACCEPT_ENCODING, "gzip");
    let if_none_match = req
        .headers()
        .get(header::IF_NONE_MATCH)
        .and_then(|v| v.to_str().ok())
        .map(str::to_string);
    let key = format!("{}|{uri}|gz={accepts_gzip}", ctx.store.generation());

    if let Some(hit) = ctx.cache.cache(hot).get(&key).await {
        if let Some(etag) = &if_none_match {
            if etag_matches(etag, &hit_etag(&hit.headers)) {
                return not_modified(&hit.headers);
            }
        }
        return hit.to_response();
    }

    let resp = next.run(req).await;
    let (mut parts, body) = resp.into_parts();
    if !parts.status.is_success() {
        return Response::from_parts(parts, body);
    }
    let bytes = match to_bytes(body, 64 * 1024 * 1024).await {
        Ok(b) => b,
        Err(e) => {
            tracing::warn!(error = %e, "response body too large to cache");
            return (parts.status, [(header::CONTENT_TYPE, "text/plain")], "response too large").into_response();
        }
    };
    let digest = Sha256::digest(&bytes);
    let etag = format!("\"{}\"", hex::encode(&digest[..16]));
    parts
        .headers
        .insert(header::ETAG, axum::http::HeaderValue::from_str(&etag).expect("etag header"));
    parts
        .headers
        .insert(header::CACHE_CONTROL, axum::http::HeaderValue::from_str(&cache_control).expect("cache-control header"));
    if let Some(client) = &if_none_match {
        if etag_matches(client, &etag) {
            return not_modified(&parts.headers);
        }
    }
    let cached = Arc::new(CachedResponse { status: parts.status, headers: parts.headers, body: bytes });
    let resp = cached.to_response();
    ctx.cache.cache(hot).insert(key, cached).await;
    resp
}

fn hit_etag(headers: &HeaderMap) -> String {
    headers.get(header::ETAG).and_then(|v| v.to_str().ok()).unwrap_or_default().to_string()
}

fn header_flag(headers: &HeaderMap, name: &HeaderName, flag: &str) -> bool {
    headers.get(name).and_then(|v| v.to_str().ok()).is_some_and(|v| {
        v.to_ascii_lowercase()
            .split(',')
            .any(|t| t.trim().split(';').next() == Some(flag))
    })
}

/// RFC 9110 弱比较：忽略 W/ 前缀；`*` 匹配一切。
fn etag_matches(client: &str, server: &str) -> bool {
    let norm = |s: &str| s.trim().trim_start_matches("W/").to_string();
    let server = norm(server);
    client.split(',').any(|c| {
        let c = c.trim();
        c == "*" || norm(c) == server
    })
}

fn not_modified(headers: &HeaderMap) -> Response {
    let mut resp = Response::builder().status(StatusCode::NOT_MODIFIED);
    for name in [header::ETAG, header::CACHE_CONTROL, header::VARY] {
        if let Some(v) = headers.get(&name) {
            resp = resp.header(&name, v);
        }
    }
    resp.body(Body::empty()).expect("304 response")
}

/// 把 HeaderMap 转成普通 map（测试/调试用）。
pub fn headers_to_map(headers: &HeaderMap) -> HashMap<String, String> {
    headers
        .iter()
        .map(|(k, v)| (k.to_string(), String::from_utf8_lossy(v.as_bytes()).to_string()))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn etag_weak_comparison() {
        assert!(etag_matches("\"abc\"", "\"abc\""));
        assert!(etag_matches("W/\"abc\"", "\"abc\""));
        assert!(etag_matches("\"x\", \"abc\"", "\"abc\""));
        assert!(!etag_matches("\"x\"", "\"abc\""));
        assert!(etag_matches("*", "\"abc\""));
    }
}
