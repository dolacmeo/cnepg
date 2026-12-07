//! REST 处理函数。参数一律手工校验，错误统一走 ApiError（problem+json）。
use std::{collections::HashMap, io::Write};

use axum::{
    extract::{Path, Query, State},
    http::{header, HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    Json,
};
use serde_json::json;

use crate::{
    AppCtx,
    api::dto::*,
    cursor,
    error::ApiError,
    model,
    search,
    store::{BundleRow, ChannelFilter, ChannelRow, ProgrammeRow, SourceRow},
    timeutil::{self, TIMEZONE},
};

type Q = HashMap<String, String>;

const MEDIA_TYPES: &[&str] = &["tv", "radio"];
const LEVELS: &[&str] = &["central", "province", "city", "county", "overseas"];

fn parse_limit(q: &Q, default: u32, max: u32) -> Result<u32, ApiError> {
    match q.get("limit").filter(|s| !s.is_empty()) {
        None => Ok(default),
        Some(s) => s
            .parse::<u32>()
            .map(|v| v.clamp(1, max))
            .map_err(|_| ApiError::BadRequest("limit 应为正整数".into())),
    }
}

fn parse_bool(q: &Q, key: &str) -> Result<Option<bool>, ApiError> {
    match q.get(key).filter(|s| !s.is_empty()) {
        None => Ok(None),
        Some(s) => match s.to_ascii_lowercase().as_str() {
            "true" | "1" | "yes" => Ok(Some(true)),
            "false" | "0" | "no" => Ok(Some(false)),
            _ => Err(ApiError::BadRequest(format!("{key} 应为 true/false"))),
        },
    }
}

fn enum_param(q: &Q, key: &str, allowed: &'static [&'static str]) -> Result<Option<String>, ApiError> {
    match q.get(key).filter(|s| !s.is_empty()) {
        None => Ok(None),
        Some(s) => {
            if allowed.contains(&s.as_str()) {
                Ok(Some(s.clone()))
            } else {
                Err(ApiError::BadRequest(format!("{key} 应为 {}", allowed.join(" | "))))
            }
        }
    }
}

fn gb_param(q: &Q) -> Result<Option<String>, ApiError> {
    match q.get("gb").filter(|s| !s.is_empty()) {
        None => Ok(None),
        Some(s) => {
            if s.len() == 6 && s.bytes().all(|b| b.is_ascii_digit()) {
                Ok(Some(s.clone()))
            } else {
                Err(ApiError::BadRequest("gb 应为 6 位数字行政区划码".into()))
            }
        }
    }
}

fn cursor_param(q: &Q) -> Result<Option<(String, String)>, ApiError> {
    match q.get("cursor").filter(|s| !s.is_empty()) {
        None => Ok(None),
        Some(c) => cursor::decode(c).map(Some).ok_or_else(|| ApiError::BadRequest("cursor 无效".into())),
    }
}

fn channel_filter(q: &Q) -> Result<ChannelFilter, ApiError> {
    Ok(ChannelFilter {
        media_type: enum_param(q, "mediaType", MEDIA_TYPES)?,
        level: enum_param(q, "level", LEVELS)?,
        gb: gb_param(q)?,
        has_programmes: parse_bool(q, "hasProgrammes")?,
    })
}

fn date_param(q: &Q, ctx: &AppCtx) -> Result<String, ApiError> {
    match q.get("date").filter(|s| !s.is_empty()) {
        None => Ok(ctx.clock.now().date_naive().to_string()),
        Some(s) => timeutil::parse_date(s)
            .map(|d| d.to_string())
            .ok_or_else(|| ApiError::BadRequest("date 应为 YYYY-MM-DD".into())),
    }
}

async fn generated_at(ctx: &AppCtx) -> Result<Option<String>, ApiError> {
    Ok(ctx.store.latest_generated_at().await?)
}

fn summary(c: &ChannelRow) -> ChannelSummary {
    ChannelSummary {
        id: c.id.clone(),
        number: c.number.clone(),
        name: c.name.clone(),
        media_type: c.media_type.clone(),
        level: c.level.clone(),
        province: c.province.clone(),
        gb: c.gb.clone(),
        logo: c.logo.clone(),
        logo_cdn: c.logo_cdn.clone(),
        has_programmes: c.has_programmes,
    }
}

fn accepts_gzip(q: &Q, headers: &HeaderMap) -> bool {
    let forced = q.get("gzip").is_some_and(|v| v == "1" || v.eq_ignore_ascii_case("true"));
    let header = headers
        .get(header::ACCEPT_ENCODING)
        .and_then(|v| v.to_str().ok())
        .is_some_and(|v| v.to_ascii_lowercase().split(',').any(|t| t.trim() == "gzip"));
    forced || header
}

#[utoipa::path(
    get,
    path = "/v1/health",
    tag = "meta",
    responses((status = 200, description = "健康检查与数据版本", body = HealthResponse))
)]
/// GET /v1/health
pub async fn health(State(ctx): State<AppCtx>) -> Result<Json<HealthResponse>, ApiError> {
    let data = ctx.store.health_data().await?;
    Ok(Json(HealthResponse {
        status: "ok".into(),
        schema: "cnepg/health/v1".into(),
        version: env!("CARGO_PKG_VERSION").into(),
        timezone: TIMEZONE.into(),
        time: timeutil::fmt_iso(&ctx.clock.now()),
        uptime_secs: (ctx.clock.now() - ctx.started_at).num_seconds().max(0) as u64,
        data: HealthData {
            bundles: data.bundles,
            latest_d: data.latest_d,
            generated_at: data.generated_at,
            ingested_at: data.ingested_at,
            channels: data.channels,
            channels_with_programmes: data.channels_with_programmes,
            programmes: data.programmes,
            channel_days: data.channel_days,
            cache_entries: ctx.cache.entry_count().await,
        },
    }))
}

#[utoipa::path(
    get,
    path = "/v1/channels",
    tag = "channels",
    params(
        ("mediaType" = Option<String>, Query, description = "tv | radio"),
        ("level" = Option<String>, Query, description = "central | province | city | county | overseas"),
        ("gb" = Option<String>, Query, description = "6 位行政区划码（精确匹配）"),
        ("hasProgrammes" = Option<bool>, Query, description = "true / false"),
        ("limit" = Option<u32>, Query, description = "页大小，默认 100，最大 1000"),
        ("cursor" = Option<String>, Query, description = "上一页返回的 nextCursor")
    ),
    responses(
        (status = 200, description = "频道列表（按 number、id 升序）", body = ChannelListResponse),
        (status = 400, description = "参数错误", body = Problem)
    )
)]
/// GET /v1/channels
pub async fn list_channels(State(ctx): State<AppCtx>, Query(q): Query<Q>) -> Result<Json<ChannelListResponse>, ApiError> {
    let filter = channel_filter(&q)?;
    let limit = parse_limit(&q, 100, 1000)?;
    let after = cursor_param(&q)?;
    let page = ctx.store.list_channels(filter, after, limit).await?;
    Ok(Json(ChannelListResponse {
        schema: "cnepg/channel-list/v1".into(),
        timezone: TIMEZONE.into(),
        generated_at: generated_at(&ctx).await?,
        total: page.total,
        items: page.items.iter().map(summary).collect(),
        next_cursor: page.next_cursor,
    }))
}

#[utoipa::path(
    get,
    path = "/v1/channels/{id}",
    tag = "channels",
    params(("id" = String, Path, description = "频道 id，如 cctv1.cn")),
    responses(
        (status = 200, description = "频道详情（cnepg/channel/v1：别名、频率、有数据的日期与来源）", body = model::Channel),
        (status = 404, description = "频道不存在", body = Problem)
    )
)]
/// GET /v1/channels/{id}
pub async fn get_channel(State(ctx): State<AppCtx>, Path(id): Path<String>) -> Result<Json<model::Channel>, ApiError> {
    let Some(d) = ctx.store.channel_detail(id.clone()).await? else {
        return Err(ApiError::NotFound(format!("channel {id} not found")));
    };
    Ok(Json(model::Channel {
        schema: Some("cnepg/channel/v1".into()),
        id: d.id,
        number: d.number,
        name: d.name,
        aliases: d.aliases,
        media_type: d.media_type,
        level: d.level,
        status: d.status,
        province: d.province,
        gb: d.gb,
        logo: d.logo,
        logo_cdn: d.logo_cdn,
        frequencies: d.frequencies,
        days: d.days,
    }))
}

#[utoipa::path(
    get,
    path = "/v1/channels/{id}/programs",
    tag = "programmes",
    params(
        ("id" = String, Path, description = "频道 id"),
        ("date" = Option<String>, Query, description = "YYYY-MM-DD（Asia/Shanghai），默认今天")
    ),
    responses(
        (status = 200, description = "单频道单日节目单（cnepg/programmes/v1）", body = model::DayProgrammes),
        (status = 400, description = "date 格式错误", body = Problem),
        (status = 404, description = "频道不存在，或该日无节目单（契约：不写空分片）", body = Problem)
    )
)]
/// GET /v1/channels/{id}/programs?date=
pub async fn get_programs(
    State(ctx): State<AppCtx>,
    Path(id): Path<String>,
    Query(q): Query<Q>,
) -> Result<Json<model::DayProgrammes>, ApiError> {
    let date = date_param(&q, &ctx)?;
    let Some((name, rows)) = ctx.store.programmes(id.clone(), date.clone()).await? else {
        return Err(ApiError::NotFound(format!("channel {id} not found")));
    };
    if rows.is_empty() {
        return Err(ApiError::NotFound(format!("no programmes for {name} ({id}) on {date}")));
    }
    let source = ctx
        .store
        .channel_detail(id.clone())
        .await?
        .and_then(|d| d.days.into_iter().find(|x| x.date == date))
        .and_then(|x| x.source)
        .unwrap_or_default();
    let _ = name;
    Ok(Json(model::DayProgrammes {
        schema: "cnepg/programmes/v1".into(),
        id,
        date,
        timezone: TIMEZONE.into(),
        source,
        programmes: rows.iter().map(ProgrammeRow::to_programme).collect(),
    }))
}

#[utoipa::path(
    get,
    path = "/v1/now-next",
    tag = "programmes",
    params(
        ("gb" = Option<String>, Query, description = "按行政区划码过滤"),
        ("mediaType" = Option<String>, Query, description = "tv | radio"),
        ("level" = Option<String>, Query, description = "层级"),
        ("hasProgrammes" = Option<bool>, Query, description = "默认 true（只列有节目单的频道）"),
        ("limit" = Option<u32>, Query, description = "页大小，默认 500，最大 2000"),
        ("cursor" = Option<String>, Query, description = "分页游标")
    ),
    responses((status = 200, description = "全库正在播出 / 下一档，按服务端当前 Asia/Shanghai 时间计算：now 满足 s <= t < e", body = NowNextResponse), (status = 400, description = "参数错误", body = Problem))
)]
/// GET /v1/now-next
pub async fn now_next(State(ctx): State<AppCtx>, Query(q): Query<Q>) -> Result<Json<NowNextResponse>, ApiError> {
    let mut filter = channel_filter(&q)?;
    if filter.has_programmes.is_none() {
        filter.has_programmes = Some(true);
    }
    let limit = parse_limit(&q, 500, 2000)?;
    let after = cursor_param(&q)?;
    let now = ctx.clock.now();
    let raw = ctx.store.now_next_raw(now.timestamp()).await?;
    let page = ctx.store.list_channels(filter, after, limit).await?;
    Ok(Json(NowNextResponse {
        schema: "cnepg/now-next/v1".into(),
        timezone: TIMEZONE.into(),
        time: timeutil::fmt_iso(&now),
        generated_at: generated_at(&ctx).await?,
        total: page.total,
        items: page
            .items
            .iter()
            .map(|c| NowNextItem {
                id: c.id.clone(),
                number: c.number.clone(),
                name: c.name.clone(),
                media_type: c.media_type.clone(),
                level: c.level.clone(),
                province: c.province.clone(),
                gb: c.gb.clone(),
                logo: c.logo.clone(),
                logo_cdn: c.logo_cdn.clone(),
                now: raw.now.get(&c.id).map(ProgrammeRow::to_programme),
                next: raw.next.get(&c.id).map(ProgrammeRow::to_programme),
            })
            .collect(),
        next_cursor: page.next_cursor,
    }))
}

#[utoipa::path(
    get,
    path = "/v1/search",
    tag = "search",
    params(
        ("q" = String, Query, description = "关键词：名称 / 别名 / 台号 / id / 拼音首字母"),
        ("limit" = Option<u32>, Query, description = "默认 50，最大 200"),
        ("hasProgrammes" = Option<bool>, Query, description = "只返回有 / 无节目单的频道")
    ),
    responses(
        (status = 200, description = "命中列表；items 为 all.json 的位置数组 [id, number, name, facets, aliases, pinyin]", body = SearchResponse),
        (status = 400, description = "缺少 q", body = Problem)
    )
)]
/// GET /v1/search?q=
pub async fn search(State(ctx): State<AppCtx>, Query(q): Query<Q>) -> Result<Json<SearchResponse>, ApiError> {
    let query = q
        .get("q")
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .ok_or_else(|| ApiError::BadRequest("缺少查询参数 q".into()))?;
    let limit = parse_limit(&q, 50, 200)?;
    let has = parse_bool(&q, "hasProgrammes")?;
    let mut records = ctx.store.search_rows().await?;
    if let Some(has) = has {
        records.retain(|r| r.has_programmes == has);
    }
    let hits = search::search(&records, &query, limit as usize);
    Ok(Json(SearchResponse {
        schema: "cnepg/search/v1".into(),
        count: hits.len() as i64,
        query,
        items: hits.iter().map(|r| search::to_item(r)).collect(),
    }))
}

#[utoipa::path(
    get,
    path = "/v1/sources",
    tag = "sources",
    responses((status = 200, description = "源登记与各源覆盖、最近成败", body = SourcesResponse), (status = 404, description = "尚未入库任何 coverage", body = Problem))
)]
/// GET /v1/sources
pub async fn sources(State(ctx): State<AppCtx>) -> Result<Json<SourcesResponse>, ApiError> {
    let rows: Vec<SourceRow> = ctx.store.sources().await?;
    if rows.is_empty() {
        return Err(ApiError::NotFound("no sources ingested".into()));
    }
    let d = rows.iter().filter_map(|r| r.last_d.clone()).max();
    Ok(Json(SourcesResponse {
        schema: "cnepg/sources/v1".into(),
        d,
        items: rows
            .iter()
            .map(|r| SourceItem {
                id: r.id.clone(),
                tier: r.tier.clone(),
                license: r.license.clone(),
                publishable: r.publishable,
                channels: r.channels,
                programmes: r.programmes,
                last_status: r.last_status.clone(),
                last_d: r.last_d.clone(),
            })
            .collect(),
    }))
}

#[utoipa::path(
    get,
    path = "/v1/coverage",
    tag = "coverage",
    responses((status = 200, description = "覆盖率（全库 / 有节目 / 分来源）", body = CoverageResponse), (status = 404, description = "尚未入库任何 coverage", body = Problem))
)]
/// GET /v1/coverage
pub async fn coverage(State(ctx): State<AppCtx>) -> Result<Json<CoverageResponse>, ApiError> {
    let Some(cov) = ctx.store.coverage_latest().await? else {
        return Err(ApiError::NotFound("no coverage ingested".into()));
    };
    let attempted = cov.attempted.unwrap_or(0).max(0) as f64;
    let rate = |n: Option<i64>| -> Option<f64> {
        if attempted <= 0.0 {
            return None;
        }
        Some(((n.unwrap_or(0) as f64) / attempted * 10000.0).round() / 10000.0)
    };
    Ok(Json(CoverageResponse {
        schema: "cnepg/coverage/v1".into(),
        timezone: TIMEZONE.into(),
        d: cov.d,
        window: cov.window,
        rates: CoverageRates {
            publishable: rate(cov.publishable),
            with_data_any_face: rate(cov.with_data_any_face),
            channels_with_programmes: None,
        },
        attempted: cov.attempted,
        publishable: cov.publishable,
        with_data_any_face: cov.with_data_any_face,
        stripped_padded: cov.stripped_padded,
        by_source_channels: cov.by_source_channels,
        by_source_programmes: cov.by_source_programmes,
        faces: cov.faces.map(|f| Faces {
            publishable_tiers: f.publishable_tiers,
            source_tier: f.source_tier,
            source_license: f.source_license,
        }),
        collection_only: cov.collection_only,
        uncovered: cov.uncovered,
    }))
}

#[utoipa::path(
    get,
    path = "/v1/xmltv",
    tag = "xmltv",
    params(
        ("date" = Option<String>, Query, description = "YYYY-MM-DD，默认今天；只含开始时间落在该日的节目"),
        ("gb" = Option<String>, Query, description = "按行政区划码（省或市）导出子集"),
        ("gzip" = Option<bool>, Query, description = "true 时返回 gzip（等价于 Accept-Encoding: gzip）")
    ),
    responses(
        (status = 200, description = "XMLTV 文档；Accept-Encoding: gzip 或 gzip=true 时 Content-Encoding: gzip", content_type = "application/xml"),
        (status = 400, description = "参数错误", body = Problem)
    )
)]
/// GET /v1/xmltv?date=&gb=
pub async fn xmltv(State(ctx): State<AppCtx>, Query(q): Query<Q>, headers: HeaderMap) -> Result<Response, ApiError> {
    let date = date_param(&q, &ctx)?;
    let gb = gb_param(&q)?;
    let data = ctx.store.xmltv(date.clone(), gb.clone()).await?;
    let body = xmltv_render(&data);
    let file = match &gb {
        Some(g) => format!("cnepg-{date}-{g}.xml"),
        None => format!("cnepg-{date}.xml"),
    };
    if accepts_gzip(&q, &headers) {
        let mut encoder = flate2::GzBuilder::new().mtime(0).write(Vec::new(), flate2::Compression::fast());
        encoder.write_all(body.as_bytes()).map_err(|e| ApiError::Internal(e.into()))?;
        let gz = encoder.finish().map_err(|e| ApiError::Internal(e.into()))?;
        return Ok((
            StatusCode::OK,
            [
                (header::CONTENT_TYPE, "application/xml; charset=utf-8"),
                (header::CONTENT_ENCODING, "gzip"),
                (header::VARY, "Accept-Encoding"),
                (header::CONTENT_DISPOSITION, &format!("attachment; filename=\"{file}.gz\"")),
            ],
            gz,
        )
            .into_response());
    }
    Ok((
        StatusCode::OK,
        [
            (header::CONTENT_TYPE, "application/xml; charset=utf-8"),
            (header::VARY, "Accept-Encoding"),
            (header::CONTENT_DISPOSITION, &format!("attachment; filename=\"{file}\"")),
        ],
        body,
    )
        .into_response())
}

fn xmltv_render(data: &crate::store::XmltvData) -> String {
    crate::xmltv::render(data)
}

#[utoipa::path(
    get,
    path = "/v1/bundles",
    tag = "bundles",
    responses((status = 200, description = "已入库的 bundle 列表与校验和校验结果", body = BundlesResponse))
)]
/// GET /v1/bundles
pub async fn bundles(State(ctx): State<AppCtx>) -> Result<Json<BundlesResponse>, ApiError> {
    let rows: Vec<BundleRow> = ctx.store.bundles().await?;
    Ok(Json(BundlesResponse {
        schema: "cnepg/bundle-list/v1".into(),
        items: rows
            .iter()
            .map(|b| BundleItem {
                d: b.d.clone(),
                path: b.path.clone(),
                generated_at: b.generated_at.clone(),
                upstream_generated_at: b.upstream_generated_at.clone(),
                status: b.status.clone(),
                verified_files: b.verified_files,
                total_files: b.total_files,
                failed_files: b.failed_files.clone(),
                file_count: b.file_count,
                file_bytes: b.file_bytes,
                window: b.window.clone(),
                sources: b.sources.clone(),
                publishable_sources: b.publishable_sources.clone(),
                coverage: b.coverage_summary.clone().and_then(|v| serde_json::from_value(v).ok()),
                registry_channels: b.registry_channels,
                channels_with_programmes: b.channels_with_programmes,
                channels: b.channels,
                programmes: b.programmes,
                ingested_at: b.ingested_at.clone(),
                latest: b.is_latest,
                backup_status: b.backup_status.clone(),
                backed_up: matches!(b.backup_status.as_str(), "copied" | "exists"),
                backup_path: b.backup_path.clone(),
                backup_verified_at: b.backup_verified_at.clone(),
                backup_detail: b.backup_detail.clone(),
            })
            .collect(),
    }))
}

/// GET /openapi.json
pub async fn openapi_json() -> Result<Json<utoipa::openapi::OpenApi>, ApiError> {
    Ok(Json(crate::openapi_doc()))
}

/// GET /openapi.yaml
pub async fn openapi_yaml() -> Result<Response, ApiError> {
    let yaml = crate::openapi_doc().to_yaml().map_err(|e| ApiError::Internal(e.into()))?;
    Ok((
        StatusCode::OK,
        [(header::CONTENT_TYPE, "application/yaml; charset=utf-8")],
        yaml,
    )
        .into_response())
}

/// GET /：入口索引（不在 OpenAPI 内）。
pub async fn index() -> Json<serde_json::Value> {
    Json(json!({
        "name": "cnepg-server",
        "version": env!("CARGO_PKG_VERSION"),
        "timezone": TIMEZONE,
        "health": "/v1/health",
        "openapi": "/openapi.json",
        "docs": "将 /openapi.json 导入 Swagger UI（见 server/README.md）",
        "mcp": "/mcp（MCP Streamable HTTP，见 docs/mcp.md）"
    }))
}
