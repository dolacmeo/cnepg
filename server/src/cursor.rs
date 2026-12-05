//! 不透明游标：base64url(number + US + id)，排序键与契约一致（number 再 id）。
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine as _};

const SEP: char = '\u{1f}';

/// 编码游标。
pub fn encode(number: &str, id: &str) -> String {
    URL_SAFE_NO_PAD.encode(format!("{number}{SEP}{id}"))
}

/// 解码游标；格式不对返回 None。
pub fn decode(cursor: &str) -> Option<(String, String)> {
    let raw = URL_SAFE_NO_PAD.decode(cursor).ok()?;
    let text = String::from_utf8(raw).ok()?;
    let (number, id) = text.split_once(SEP)?;
    if number.is_empty() && id.is_empty() {
        return None;
    }
    Some((number.to_string(), id.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_and_reject_garbage() {
        let c = encode("0000000001", "cctv1.cn");
        assert_eq!(decode(&c), Some(("0000000001".into(), "cctv1.cn".into())));
        assert!(decode("not-a-cursor").is_none());
        assert!(decode(&URL_SAFE_NO_PAD.encode("no-separator")).is_none());
    }
}
