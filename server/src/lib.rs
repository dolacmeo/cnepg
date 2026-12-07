//! cnepg-server 库：路线一「可部署服务端」。
//!
//! 服务端只消费路线二产出的归一化 bundle（`cnepg/programmes/v1`、`cnepg/channel/v1`、`cnepg/search/v1`、`cnepg/bundle/v1`），
//! 不抓源、不含规则。模块：config（环境变量）→ ingest（校验与入库）→ store（SQLite）→ api（REST/OpenAPI）+ cache（LRU/ETag）。
pub mod api;
pub mod cache;
pub mod config;
pub mod cursor;
pub mod error;
pub mod ingest;
/// MCP（POST /mcp）：仅 `mcp` feature（默认开启）编译；嵌入方 `default-features = false` 时不需要 rmcp。
#[cfg(feature = "mcp")]
pub mod mcp;
pub mod model;
pub mod remote;
pub mod search;
pub mod store;
pub mod timeutil;
pub mod xmltv;

use std::sync::{Arc, OnceLock};

use axum::Router;
use chrono::{DateTime, FixedOffset};

/// 可注入的时钟：生产用系统时间（Asia/Shanghai），测试可固定时刻。
#[derive(Clone, Default)]
pub struct Clock(Arc<OnceLock<DateTime<FixedOffset>>>);

impl Clock {
    /// 固定时刻的时钟（测试用）。
    pub fn fixed(at: DateTime<FixedOffset>) -> Self {
        let slot = OnceLock::new();
        let _ = slot.set(at);
        Clock(Arc::new(slot))
    }

    /// 当前时刻（Asia/Shanghai）。
    pub fn now(&self) -> DateTime<FixedOffset> {
        self.0.get().copied().unwrap_or_else(timeutil::now)
    }
}

/// 共享应用状态。
#[derive(Clone)]
pub struct AppCtx {
    pub cfg: Arc<config::Config>,
    pub store: Arc<store::Store>,
    pub cache: Arc<cache::HttpCache>,
    pub started_at: DateTime<FixedOffset>,
    pub clock: Clock,
}

/// 打开数据库并构建应用状态（不触发 ingest）。
pub async fn build_context(cfg: config::Config, clock: Clock) -> anyhow::Result<AppCtx> {
    std::fs::create_dir_all(&cfg.data_dir)?;
    let db_path = cfg.data_dir.join("cnepg.db");
    let store = store::Store::open(&db_path).await?;
    let cache = cache::HttpCache::new(&cfg);
    Ok(AppCtx {
        cfg: Arc::new(cfg),
        store: Arc::new(store),
        cache: Arc::new(cache),
        started_at: timeutil::now(),
        clock,
    })
}

/// 构建完整路由（含缓存中间件与 OpenAPI）。
pub fn build_router(ctx: AppCtx) -> Router {
    api::router(ctx)
}

/// OpenAPI 3.1 文档（utoipa 生成，版本号取自 Cargo.toml）。
pub fn openapi_doc() -> utoipa::openapi::OpenApi {
    api::openapi::document()
}
