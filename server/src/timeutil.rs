//! 时间工具。Asia/Shanghai 无夏令时，固定 UTC+8；对外一律 ISO 8601 带 `+08:00`。
use chrono::{DateTime, FixedOffset, NaiveDate, TimeZone, Utc};

pub const TIMEZONE: &str = "Asia/Shanghai";

/// +08:00 偏移。
pub fn cst() -> FixedOffset {
    FixedOffset::east_opt(8 * 3600).expect("+08:00 is a valid offset")
}

/// 当前时刻（Asia/Shanghai）。
pub fn now() -> DateTime<FixedOffset> {
    Utc::now().with_timezone(&cst())
}

/// 当前日期 YYYY-MM-DD（Asia/Shanghai）。
pub fn today() -> String {
    now().date_naive().to_string()
}

/// ISO 8601 +08:00（秒精度）。
pub fn fmt_iso(dt: &DateTime<FixedOffset>) -> String {
    dt.format("%Y-%m-%dT%H:%M:%S+08:00").to_string()
}

/// 解析契约里的时间字符串（RFC 3339），统一转成 +08:00。
pub fn parse_iso(s: &str) -> Option<DateTime<FixedOffset>> {
    DateTime::parse_from_rfc3339(s).ok().map(|dt| dt.with_timezone(&cst()))
}

/// 契约时间字符串 → UTC epoch 秒。
pub fn epoch_of(iso: &str) -> Option<i64> {
    parse_iso(iso).map(|dt| dt.timestamp())
}

/// UTC epoch 秒 → ISO 8601 +08:00。
pub fn fmt_epoch(secs: i64) -> String {
    fmt_iso(&epoch_dt(secs))
}

/// UTC epoch 秒 → +08:00 日期。
pub fn fmt_epoch_date(secs: i64) -> String {
    epoch_dt(secs).date_naive().to_string()
}

fn epoch_dt(secs: i64) -> DateTime<FixedOffset> {
    cst().timestamp_opt(secs, 0).single().unwrap_or_else(|| cst().timestamp_opt(0, 0).single().expect("epoch 0"))
}

/// 解析 YYYY-MM-DD。
pub fn parse_date(s: &str) -> Option<NaiveDate> {
    NaiveDate::parse_from_str(s, "%Y-%m-%d").ok()
}

/// XMLTV 时间格式：`YYYYMMDDHHMMSS +0800`。
pub fn xmltv_time(secs: i64) -> String {
    epoch_dt(secs).format("%Y%m%d%H%M%S +0800").to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn iso_roundtrip() {
        let t = "2026-12-04T19:00:00+08:00";
        let e = epoch_of(t).expect("parse");
        assert_eq!(fmt_epoch(e), t);
        assert_eq!(fmt_epoch_date(e), "2026-12-04");
        assert_eq!(xmltv_time(e), "20261204190000 +0800");
    }

    #[test]
    fn accepts_utc_offset_input() {
        // 同一时刻的 UTC 写法应归一成 +08:00
        let e = epoch_of("2026-12-04T11:00:00Z").expect("parse");
        assert_eq!(fmt_epoch(e), "2026-12-04T19:00:00+08:00");
    }

    #[test]
    fn rejects_garbage() {
        assert!(parse_iso("12/01/2026 00:51:00").is_none());
        assert!(parse_date("20261204").is_none());
        assert!(parse_date("2026-12-04").is_some());
    }
}
