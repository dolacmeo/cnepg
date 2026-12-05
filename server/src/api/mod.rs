//! 路由装配：/v1 REST + OpenAPI + MCP 预留挂载点 + 缓存中间件。
use axum::{
    routing::{any, get},
    Router,
};

use crate::{AppCtx, cache, error};

pub mod dto;
pub mod handlers;
pub mod openapi;

/// 构建完整路由。
pub fn router(ctx: AppCtx) -> Router {
    Router::new()
        .route("/", get(handlers::index))
        .route("/openapi.json", get(handlers::openapi_json))
        .route("/openapi.yaml", get(handlers::openapi_yaml))
        .route("/v1/health", get(handlers::health))
        .route("/v1/channels", get(handlers::list_channels))
        .route("/v1/channels/{id}", get(handlers::get_channel))
        .route("/v1/channels/{id}/programs", get(handlers::get_programs))
        .route("/v1/now-next", get(handlers::now_next))
        .route("/v1/search", get(handlers::search))
        .route("/v1/sources", get(handlers::sources))
        .route("/v1/coverage", get(handlers::coverage))
        .route("/v1/xmltv", get(handlers::xmltv))
        .route("/v1/bundles", get(handlers::bundles))
        // --- MCP（T1-07）：Streamable HTTP，JSON-RPC 2.0，无状态；实现见 src/mcp.rs ---
        .route("/mcp", any(crate::mcp::handler))
        .fallback(error::not_found)
        .method_not_allowed_fallback(error::method_not_allowed)
        .layer(axum::Extension(crate::mcp::service(&ctx)))
        .layer(axum::middleware::from_fn_with_state(ctx.clone(), cache::middleware))
        .with_state(ctx)
}
