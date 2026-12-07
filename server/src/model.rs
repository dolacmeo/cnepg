//! 数据契约类型（docs/data-contract.md v1.1）。字段名与 JSON 一一对应，未知字段忽略。
use std::collections::HashMap;

use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use utoipa::ToSchema;

/// 节目（`cnepg/programmes/v1` 元素；可选字段有则带上、无则省略）。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Programme {
    /// 开始，ISO 8601 +08:00
    pub s: String,
    /// 结束，ISO 8601 +08:00（可跨零点落到次日）
    pub e: String,
    /// 原始节目名
    pub title: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub desc: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub category: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rating: Option<String>,
}

/// 单频道单日节目单（`d/<date>/<id>.json`，`cnepg/programmes/v1`）。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
pub struct DayProgrammes {
    pub schema: String,
    pub id: String,
    /// YYYY-MM-DD（Asia/Shanghai）
    pub date: String,
    pub timezone: String,
    /// 该日主源 id
    #[serde(default)]
    pub source: String,
    /// 按 s 升序
    pub programmes: Vec<Programme>,
}

/// 频道有数据的日期。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
pub struct ChannelDay {
    pub date: String,
    pub count: i64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source: Option<String>,
}

/// 频道详情（`ch/<id>.json`，`cnepg/channel/v1`）。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Channel {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub schema: Option<String>,
    pub id: String,
    #[serde(default)]
    pub number: String,
    pub name: String,
    #[serde(default)]
    pub aliases: Vec<String>,
    /// tv | radio
    pub media_type: String,
    /// central | province | city | county | overseas
    pub level: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub status: Option<String>,
    #[serde(default)]
    pub province: String,
    /// 6 位行政区划码
    #[serde(default)]
    pub gb: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub logo: Option<String>,
    /// 台标绝对地址（cnrtinfos 公开产物，按标签锁定）；无台标时省略
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub logo_cdn: Option<String>,
    #[serde(default)]
    pub frequencies: Vec<Value>,
    #[serde(default)]
    pub days: Vec<ChannelDay>,
}

/// `index.json` 里的频道条目（含生成端按 generatedAt 算好的 now/next）。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct IndexChannel {
    pub id: String,
    #[serde(default)]
    pub number: String,
    pub name: String,
    pub media_type: String,
    pub level: String,
    #[serde(default)]
    pub province: String,
    #[serde(default)]
    pub gb: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub logo: Option<String>,
    /// 台标绝对地址（cnrtinfos 公开产物，按标签锁定）；无台标时省略
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub logo_cdn: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub now: Option<Programme>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub next: Option<Programme>,
}

/// `window`：本 bundle 锚定的 D 与窗口。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
pub struct Window {
    #[serde(rename = "D")]
    pub d: String,
    #[serde(default)]
    pub days: Vec<String>,
}

/// `index.json` 的 coverage（registryChannels 与 channelsWithProgrammes 必须分开呈现）。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct IndexCoverage {
    pub registry_channels: Option<i64>,
    pub channels_with_programmes: Option<i64>,
}

/// `site/index.json`（`cnepg/site/v1`）。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct SiteIndex {
    #[serde(default)]
    pub schema: Option<String>,
    #[serde(default)]
    pub generated_at: String,
    #[serde(default)]
    pub timezone: String,
    #[serde(default)]
    pub days: Vec<String>,
    #[serde(default)]
    pub window: Option<Window>,
    #[serde(default)]
    pub coverage: Option<IndexCoverage>,
    #[serde(default)]
    pub channels: Vec<IndexChannel>,
}

/// manifest 里的 coverage 摘要。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct ManifestCoverage {
    pub attempted: Option<i64>,
    pub publishable: Option<i64>,
    pub with_data_any_face: Option<i64>,
}

/// manifest 里的 files 汇总。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
pub struct ManifestFiles {
    pub count: Option<i64>,
    pub bytes: Option<i64>,
}

/// bundle 清单（`manifest.json`，`cnepg/bundle/v1`）。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct BundleManifest {
    #[serde(default)]
    pub schema: Option<String>,
    /// 锚定日期 YYYY-MM-DD
    #[serde(rename = "D")]
    pub d: String,
    pub generated_at: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub upstream_generated_at: Option<String>,
    #[serde(default)]
    pub timezone: String,
    #[serde(default)]
    pub window: Vec<String>,
    #[serde(default)]
    pub sources: Vec<String>,
    #[serde(default)]
    pub publishable_sources: Vec<String>,
    #[serde(default)]
    pub coverage: Option<ManifestCoverage>,
    #[serde(default)]
    pub files: Option<ManifestFiles>,
}

/// `checksums.json` 里的单文件条目。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
pub struct ChecksumEntry {
    pub sha256: String,
    pub bytes: u64,
    /// 为 true 时 sha256 是对归一化内容（去掉 generatedAt 与 now/next，键排序紧凑输出）计算的
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub normalized: bool,
}

/// `checksums.json`（`cnepg/checksums/v1`）。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
pub struct Checksums {
    #[serde(default)]
    pub schema: Option<String>,
    #[serde(rename = "D")]
    pub d: String,
    pub files: HashMap<String, ChecksumEntry>,
}

/// `coverage.json`（已知字段的子集；原文另存）。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct CoverageFaces {
    #[serde(default)]
    pub publishable_tiers: Vec<String>,
    #[serde(default)]
    pub source_tier: HashMap<String, String>,
    /// 各源自行声明的许可文本（`rules/sources.tsv` 的 license 列，源侧原文）；缺失时为空
    #[serde(default)]
    pub source_license: HashMap<String, String>,
}

/// `coverage.json`。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct CoverageFile {
    #[serde(rename = "D")]
    pub d: String,
    #[serde(default)]
    pub window: Vec<String>,
    pub attempted: Option<i64>,
    #[serde(default)]
    pub publishable: Option<i64>,
    #[serde(default)]
    pub with_data_any_face: Option<i64>,
    #[serde(default)]
    pub stripped_padded: Option<i64>,
    #[serde(default)]
    pub by_source_channels: HashMap<String, i64>,
    #[serde(default)]
    pub by_source_programmes: HashMap<String, i64>,
    #[serde(default)]
    pub faces: Option<CoverageFaces>,
    #[serde(default)]
    pub collection_only: Vec<String>,
    #[serde(default)]
    pub uncovered: Vec<String>,
}

/// `all.json`（`cnepg/search/v1`）：items 为位置数组 [id, number, name, facets, aliases, pinyin]。
#[derive(Debug, Clone, Serialize, Deserialize, ToSchema, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct SearchIndex {
    #[serde(default)]
    pub schema: Option<String>,
    #[serde(default)]
    pub count: Option<i64>,
    #[serde(default)]
    pub with_programmes: Option<i64>,
    #[serde(default)]
    pub items: Vec<Vec<String>>,
}
