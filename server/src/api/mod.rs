//! 路由装配：/v1 REST + OpenAPI + MCP（可选 feature）+ 缓存中间件。
#[cfg(feature = "mcp")]
use axum::routing::any;
use axum::{routing::get, Router};

use crate::{AppCtx, cache, error};

pub mod dto;
pub mod handlers;
pub mod openapi;

/// 构建完整路由（`mcp` feature 关闭时不挂 /mcp）。
pub fn router(ctx: AppCtx) -> Router {
    let router = Router::new()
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
        .route("/v1/bundles", get(handlers::bundles));
    // --- MCP：Streamable HTTP，JSON-RPC 2.0，无状态；实现见 src/mcp.rs（feature = "mcp"） ---
    #[cfg(feature = "mcp")]
    let router = router
        .route("/mcp", any(crate::mcp::handler))
        .layer(axum::Extension(crate::mcp::service(&ctx)));
    router
        .fallback(error::not_found)
        .method_not_allowed_fallback(error::method_not_allowed)
        .layer(axum::middleware::from_fn_with_state(ctx.clone(), cache::middleware))
        .with_state(ctx)
}
