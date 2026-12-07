//! OpenAPI 3.1 文档（utoipa 生成），随服务发布到 /openapi.json 与 /openapi.yaml。
use utoipa::OpenApi;

use crate::api::{dto, handlers};

#[derive(OpenApi)]
#[openapi(
    info(
        title = "cnepg server API",
        version = "0.2.0",
        description = "cnepg 可部署服务端的 REST 接口。只消费归一化 bundle（cnepg/programmes/v1、cnepg/channel/v1、cnepg/search/v1、cnepg/bundle/v1），字段名与 docs/data-contract.md v1.1 一致。频道另带 logoCdn（cnrtinfos 公开产物地址，按标签锁定）。时间一律 ISO 8601 带 +08:00；错误用 RFC 9457 problem+json；列表用 cursor 分页。MCP 工具见 docs/mcp.md。",
        license(name = "MIT")
    ),
    servers((url = "/", description = "当前实例")),
    tags(
        (name = "meta", description = "健康检查"),
        (name = "channels", description = "频道列表与详情"),
        (name = "programmes", description = "节目单与 now/next"),
        (name = "search", description = "频道检索"),
        (name = "sources", description = "来源登记"),
        (name = "coverage", description = "覆盖率"),
        (name = "xmltv", description = "XMLTV 导出"),
        (name = "bundles", description = "已入库 bundle")
    ),
    paths(
        handlers::health,
        handlers::list_channels,
        handlers::get_channel,
        handlers::get_programs,
        handlers::now_next,
        handlers::search,
        handlers::sources,
        handlers::coverage,
        handlers::xmltv,
        handlers::bundles
    ),
    components(schemas(
        dto::Problem,
        dto::HealthResponse,
        dto::HealthData,
        dto::ChannelListResponse,
        dto::ChannelSummary,
        crate::model::Channel,
        crate::model::ChannelDay,
        crate::model::DayProgrammes,
        crate::model::Programme,
        dto::NowNextResponse,
        dto::NowNextItem,
        dto::SearchResponse,
        dto::SourcesResponse,
        dto::SourceItem,
        dto::CoverageResponse,
        dto::Faces,
        dto::CoverageRates,
        dto::BundlesResponse,
        dto::BundleItem,
        crate::model::ManifestCoverage
    ))
)]
pub struct ApiDoc;

/// 带运行时版本号的文档。
pub fn document() -> utoipa::openapi::OpenApi {
    let mut doc = ApiDoc::openapi();
    doc.info.version = env!("CARGO_PKG_VERSION").to_string();
    doc
}
