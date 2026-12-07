//! REST 响应模型。字段名与 docs/data-contract.md 一致（camelCase），并由 utoipa 生成 OpenAPI schema。
use std::collections::HashMap;

use schemars::JsonSchema;
use serde::Serialize;
use utoipa::ToSchema;

use crate::model::ManifestCoverage;

/// RFC 9457 problem+json。
#[derive(Serialize, ToSchema, JsonSchema)]
pub struct Problem {
    /// 问题类型 URI
    #[serde(rename = "type")]
    pub problem_type: String,
    /// 简短标题
    pub title: String,
    /// HTTP 状态码
    pub status: u16,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub detail: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub instance: Option<String>,
}

/// GET /v1/health
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct HealthResponse {
    pub status: String,
    pub schema: String,
    pub version: String,
    pub timezone: String,
    /// 当前时刻（ISO 8601 +08:00）
    pub time: String,
    pub uptime_secs: u64,
    pub data: HealthData,
}

/// 数据版本与规模。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct HealthData {
    /// 已登记的 bundle 数（含校验失败的）
    pub bundles: i64,
    /// 最新成功入库的 D
    pub latest_d: Option<String>,
    /// 最新 bundle 的 generatedAt
    pub generated_at: Option<String>,
    /// 最近一次入库时间
    pub ingested_at: Option<String>,
    pub channels: i64,
    pub channels_with_programmes: i64,
    pub programmes: i64,
    pub channel_days: i64,
    pub cache_entries: u64,
}

/// GET /v1/channels 的条目（与 index.json 的频道字段一致，另加 hasProgrammes）。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct ChannelSummary {
    pub id: String,
    pub number: String,
    pub name: String,
    /// tv | radio
    pub media_type: String,
    /// central | province | city | county | overseas
    pub level: String,
    pub province: String,
    /// 6 位行政区划码
    pub gb: String,
    /// 站点内相对路径；无台标为 null
    pub logo: Option<String>,
    /// 台标绝对地址（cnrtinfos 公开产物，按标签锁定）；无台标为 null
    pub logo_cdn: Option<String>,
    pub has_programmes: bool,
}

/// GET /v1/channels 响应。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct ChannelListResponse {
    pub schema: String,
    pub timezone: String,
    /// 数据版本（最新 bundle 的 generatedAt）；距当前 >6h 时客户端应提示「数据可能已过期」
    pub generated_at: Option<String>,
    /// 符合筛选条件的总数（不含游标影响）
    pub total: i64,
    pub items: Vec<ChannelSummary>,
    /// 下一页游标；null 表示已到末尾
    pub next_cursor: Option<String>,
}

/// GET /v1/now-next 条目（与 index.json 的频道条目同形）。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct NowNextItem {
    pub id: String,
    pub number: String,
    pub name: String,
    pub media_type: String,
    pub level: String,
    pub province: String,
    pub gb: String,
    pub logo: Option<String>,
    /// 台标绝对地址（cnrtinfos 公开产物，按标签锁定）；无台标为 null
    pub logo_cdn: Option<String>,
    /// 正在播出：s <= t < e；无节目单或空档为 null
    pub now: Option<crate::model::Programme>,
    /// 下一档：s > t 的第一档；无则 null
    pub next: Option<crate::model::Programme>,
}

/// GET /v1/now-next 响应。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct NowNextResponse {
    pub schema: String,
    pub timezone: String,
    /// 计算 now/next 所用的时刻（ISO 8601 +08:00）
    pub time: String,
    pub generated_at: Option<String>,
    pub total: i64,
    pub items: Vec<NowNextItem>,
    pub next_cursor: Option<String>,
}

/// GET /v1/search 响应；items 与 all.json 的位置数组一致：[id, number, name, facets, aliases, pinyin]。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct SearchResponse {
    pub schema: String,
    pub query: String,
    pub count: i64,
    /// [id, number, name, "mediaType|level|gb", "别名1 别名2", "拼音首字母"]
    pub items: Vec<Vec<String>>,
}

/// GET /v1/sources 条目。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct SourceItem {
    pub id: String,
    /// 来源层级（coverage.faces.sourceTier）
    pub tier: Option<String>,
    /// 该源的许可声明（coverage.faces.sourceLicense，源侧原文）；未登记时为 null
    pub license: Option<String>,
    /// 是否进入公开面（manifest.publishableSources）
    pub publishable: bool,
    pub channels: Option<i64>,
    pub programmes: Option<i64>,
    /// ok | no-data | unknown
    pub last_status: String,
    pub last_d: Option<String>,
}

/// GET /v1/sources 响应。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct SourcesResponse {
    pub schema: String,
    pub d: Option<String>,
    pub items: Vec<SourceItem>,
}

/// coverage.faces。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Faces {
    pub publishable_tiers: Vec<String>,
    pub source_tier: HashMap<String, String>,
    /// 各源许可（coverage.faces.sourceLicense）；未登记为空对象
    pub source_license: HashMap<String, String>,
}

/// 覆盖率（相对 attempted 的比例，0–1）。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct CoverageRates {
    pub publishable: Option<f64>,
    pub with_data_any_face: Option<f64>,
    pub channels_with_programmes: Option<f64>,
}

/// GET /v1/coverage 响应：coverage.json 的字段 + rates。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct CoverageResponse {
    pub schema: String,
    pub timezone: String,
    /// 锚定日期
    #[serde(rename = "D")]
    pub d: String,
    pub window: Vec<String>,
    /// 全库频道数
    pub attempted: Option<i64>,
    /// 公开面频道数
    pub publishable: Option<i64>,
    /// 任意面有数据的频道数
    pub with_data_any_face: Option<i64>,
    pub stripped_padded: Option<i64>,
    pub by_source_channels: HashMap<String, i64>,
    pub by_source_programmes: HashMap<String, i64>,
    pub faces: Option<Faces>,
    pub collection_only: Vec<String>,
    pub uncovered: Vec<String>,
    pub rates: CoverageRates,
}

/// GET /v1/bundles 条目。
#[derive(Serialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct BundleItem {
    #[serde(rename = "D")]
    pub d: String,
    pub path: String,
    pub generated_at: String,
    pub upstream_generated_at: Option<String>,
    /// ok | checksum-mismatch | invalid
    pub status: String,
    pub verified_files: i64,
    pub total_files: i64,
    pub failed_files: Vec<String>,
    pub file_count: Option<i64>,
    pub file_bytes: Option<i64>,
    pub window: Vec<String>,
    pub sources: Vec<String>,
    pub publishable_sources: Vec<String>,
    pub coverage: Option<ManifestCoverage>,
    pub registry_channels: Option<i64>,
    pub channels_with_programmes: Option<i64>,
    pub channels: i64,
    pub programmes: i64,
    pub ingested_at: String,
    pub latest: bool,
    /// disabled | copied | exists | conflict | failed
    pub backup_status: String,
    /// 备份目录中存在已复核的完整副本
    pub backed_up: bool,
    /// 备份目录（<data_dir>/bundles/<D>）
    pub backup_path: Option<String>,
    /// 最近一次逐文件复核时间（ISO 8601 +08:00）
    pub backup_verified_at: Option<String>,
    /// 冲突 / 失败原因
    pub backup_detail: Option<String>,
}

/// GET /v1/bundles 响应。
#[derive(Serialize, ToSchema, JsonSchema)]
pub struct BundlesResponse {
    pub schema: String,
    pub items: Vec<BundleItem>,
}
