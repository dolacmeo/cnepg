//! MCP（T1-07）：Streamable HTTP 传输（JSON-RPC 2.0），挂在 `/mcp`，基于官方 Rust SDK rmcp。
//!
//! 模式：**无状态**——`legacy_session_mode = false`，每个 POST 独立处理、不分配 `Mcp-Session-Id`（多实例部署无需会话粘滞）；
//! `json_response = true`，普通请求/响应直接返回 `application/json`（客户端按规范仍应发送
//! `Accept: application/json, text/event-stream`）。工具与 REST 一一对应，直接复用 REST 处理函数；
//! 错误映射：参数错误 → INVALID_PARAMS(-32602)，资源不存在 → RESOURCE_NOT_FOUND(-32002)，其余 → INTERNAL_ERROR(-32603)。
use std::{collections::HashMap, sync::Arc};

use axum::{body::Body, extract::State, http::Request, response::Response, Json as AxumJson};
use rmcp::{
    ErrorData as McpError, Json, ServerHandler, tool, tool_handler, tool_router,
    handler::server::wrapper::Parameters,
    schemars::JsonSchema,
    transport::streamable_http_server::{
        StreamableHttpServerConfig, StreamableHttpService,
        session::local::LocalSessionManager,
    },
};
use serde::Deserialize;

use crate::{
    AppCtx,
    api::{
        dto::{CoverageResponse, NowNextResponse, SearchResponse, SourcesResponse},
        handlers,
    },
    error::ApiError,
    model::{Channel, DayProgrammes},
};

/// MCP 服务句柄（通过 axum Extension 注入）。
pub type McpService = StreamableHttpService<CnepgMcp, LocalSessionManager>;

/// 构建无状态 Streamable HTTP 服务。
pub fn service(ctx: &AppCtx) -> Arc<McpService> {
    let mut config = StreamableHttpServerConfig::default()
        .with_legacy_session_mode(false)
        .with_json_response(true);
    if !ctx.cfg.mcp_allowed_hosts.is_empty() {
        config = config.with_allowed_hosts(ctx.cfg.mcp_allowed_hosts.iter().map(String::as_str));
    }
    let ctx = ctx.clone();
    Arc::new(StreamableHttpService::new(
        move || Ok(CnepgMcp { ctx: ctx.clone() }),
        Arc::new(LocalSessionManager::default()),
        config,
    ))
}

/// axum handler：把请求原样交给 rmcp。
pub async fn handler(axum::Extension(svc): axum::Extension<Arc<McpService>>, req: Request<Body>) -> Response {
    let (parts, body) = svc.handle(req).await.into_parts();
    Response::from_parts(parts, Body::new(body))
}

/// 工具处理器：持有应用状态。
#[derive(Clone)]
pub struct CnepgMcp {
    ctx: AppCtx,
}

/// search_channels 参数。
#[derive(Debug, Deserialize, JsonSchema)]
pub struct SearchChannelsParams {
    /// 关键词：名称 / 别名 / 台号 / id / 拼音首字母
    pub q: String,
    /// 只看 tv 或 radio
    #[serde(default, rename = "mediaType")]
    pub media_type: Option<String>,
    /// 最多返回条数（默认 50，最大 200）
    #[serde(default)]
    pub limit: Option<u32>,
}

/// get_channel 参数。
#[derive(Debug, Deserialize, JsonSchema)]
pub struct GetChannelParams {
    /// 频道 id，如 cctv1.cn
    pub id: String,
}

/// get_programmes 参数。
#[derive(Debug, Deserialize, JsonSchema)]
pub struct GetProgrammesParams {
    /// 频道 id
    pub id: String,
    /// YYYY-MM-DD（Asia/Shanghai），默认今天
    #[serde(default)]
    pub date: Option<String>,
}

/// get_now_next 参数。
#[derive(Debug, Deserialize, JsonSchema)]
pub struct GetNowNextParams {
    /// 6 位行政区划码
    #[serde(default)]
    pub gb: Option<String>,
    /// tv | radio
    #[serde(default, rename = "mediaType")]
    pub media_type: Option<String>,
}

fn ok<T: serde::Serialize + JsonSchema + 'static>(r: Result<AxumJson<T>, ApiError>) -> Result<Json<T>, McpError> {
    r.map(|AxumJson(v)| Json(v)).map_err(to_mcp_error)
}

/// REST 错误 → MCP 错误码。
fn to_mcp_error(e: ApiError) -> McpError {
    match e {
        ApiError::BadRequest(d) => McpError::invalid_params(d, None),
        ApiError::NotFound(d) => McpError::resource_not_found(d, None),
        ApiError::Internal(err) => McpError::internal_error(format!("{err:#}"), None),
    }
}

#[tool_router]
impl CnepgMcp {
    /// 按名称 / 别名 / 台号 / 拼音首字母搜索频道（对应 GET /v1/search）。返回 items 为位置数组 [id, number, name, facets, aliases, pinyin]。
    #[tool(description = "按名称 / 别名 / 台号 / 拼音首字母搜索频道（对应 GET /v1/search）；items 为 [id, number, name, facets, aliases, pinyin]")]
    async fn search_channels(&self, Parameters(p): Parameters<SearchChannelsParams>) -> Result<Json<SearchResponse>, McpError> {
        if let Some(m) = &p.media_type {
            if m != "tv" && m != "radio" {
                return Err(McpError::invalid_params("mediaType 应为 tv | radio", None));
            }
        }
        let mut q = HashMap::new();
        q.insert("q".to_string(), p.q);
        if let Some(l) = p.limit {
            q.insert("limit".to_string(), l.to_string());
        }
        let Json(mut resp) = ok(handlers::search(State(self.ctx.clone()), axum::extract::Query(q)).await)?;
        if let Some(m) = &p.media_type {
            // REST /v1/search 不按媒体类型过滤（OpenAPI 保持不变），在工具层按 facets 过滤
            resp.items.retain(|item| item.get(3).and_then(|f| f.split('|').next()) == Some(m.as_str()));
            resp.count = resp.items.len() as i64;
        }
        Ok(Json(resp))
    }

    /// 频道详情：别名、频率、有数据的日期与来源（对应 GET /v1/channels/{id}）。
    #[tool(description = "频道详情（对应 GET /v1/channels/{id}）：别名、频率、有数据的日期与来源")]
    async fn get_channel(&self, Parameters(p): Parameters<GetChannelParams>) -> Result<Json<Channel>, McpError> {
        ok(handlers::get_channel(State(self.ctx.clone()), axum::extract::Path(p.id)).await)
    }

    /// 单频道单日节目单（对应 GET /v1/channels/{id}/programs?date=）。
    #[tool(description = "单频道单日节目单（对应 GET /v1/channels/{id}/programs?date=），date 默认今天（Asia/Shanghai）")]
    async fn get_programmes(&self, Parameters(p): Parameters<GetProgrammesParams>) -> Result<Json<DayProgrammes>, McpError> {
        let mut q = HashMap::new();
        if let Some(d) = p.date {
            q.insert("date".to_string(), d);
        }
        ok(handlers::get_programs(State(self.ctx.clone()), axum::extract::Path(p.id), axum::extract::Query(q)).await)
    }

    /// 全库正在播出 / 下一档，按服务端当前 Asia/Shanghai 时间计算（对应 GET /v1/now-next）。
    #[tool(description = "全库正在播出 / 下一档（对应 GET /v1/now-next），按服务端当前 Asia/Shanghai 时间计算：now 满足 s <= t < e")]
    async fn get_now_next(&self, Parameters(p): Parameters<GetNowNextParams>) -> Result<Json<NowNextResponse>, McpError> {
        let mut q = HashMap::new();
        if let Some(g) = p.gb {
            q.insert("gb".to_string(), g);
        }
        if let Some(m) = p.media_type {
            q.insert("mediaType".to_string(), m);
        }
        ok(handlers::now_next(State(self.ctx.clone()), axum::extract::Query(q)).await)
    }

    /// 源登记与各源覆盖、最近成败（对应 GET /v1/sources）。
    #[tool(description = "源登记与各源覆盖、最近成败（对应 GET /v1/sources）")]
    async fn list_sources(&self) -> Result<Json<SourcesResponse>, McpError> {
        ok(handlers::sources(State(self.ctx.clone())).await)
    }

    /// 覆盖率：全库 / 有节目 / 分来源（对应 GET /v1/coverage）。
    #[tool(description = "覆盖率（对应 GET /v1/coverage）：全库 / 有节目 / 分来源，含 rates")]
    async fn get_coverage(&self) -> Result<Json<CoverageResponse>, McpError> {
        ok(handlers::coverage(State(self.ctx.clone())).await)
    }
}

#[tool_handler(name = "cnepg-server")]
impl ServerHandler for CnepgMcp {}
