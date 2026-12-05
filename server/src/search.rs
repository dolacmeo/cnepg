//! 搜索：名称 / 别名 / 台号 / id / 拼音首字母，打分排序；结果位置数组与 all.json 的 items 一致。
use crate::store::SearchRow;

/// 把频道行转成 all.json 的位置数组 [id, number, name, facets, aliases, pinyin]。
pub fn to_item(r: &SearchRow) -> Vec<String> {
    vec![
        r.id.clone(),
        r.number.clone(),
        r.name.clone(),
        format!("{}|{}|{}", r.media_type, r.level, r.gb),
        r.aliases.join(" "),
        r.pinyin.clone(),
    ]
}

fn loose(s: &str) -> String {
    s.chars()
        .filter(|c| !matches!(c, '-' | ' ' | '_' | '·' | '・'))
        .collect::<String>()
        .to_lowercase()
}

/// 单条记录对查询词的得分；不匹配返回 None。
pub fn score(r: &SearchRow, q: &str, q_loose: &str) -> Option<u32> {
    let name = r.name.to_lowercase();
    let pinyin = r.pinyin.to_lowercase();
    let aliases: Vec<String> = r.aliases.iter().map(|a| a.to_lowercase()).collect();
    let id = r.id.to_lowercase();
    let s = if id == q {
        100
    } else if r.number == q {
        95
    } else if name == q {
        90
    } else if !pinyin.is_empty() && pinyin == q {
        85
    } else if name.starts_with(q) {
        80
    } else if aliases.iter().any(|a| a == q) {
        75
    } else if aliases.iter().any(|a| a.starts_with(q)) {
        70
    } else if !pinyin.is_empty() && pinyin.starts_with(q) {
        65
    } else if id.starts_with(q) {
        60
    } else if r.number.starts_with(q) {
        55
    } else if !q_loose.is_empty() && loose(&r.name).contains(q_loose) {
        50
    } else if aliases.iter().any(|a| a.contains(q)) {
        45
    } else if pinyin.contains(q) {
        40
    } else if id.contains(q) {
        30
    } else {
        return None;
    };
    Some(s)
}

/// 搜索并排序：分数降序，再按 number、id 升序。
pub fn search<'a>(records: &'a [SearchRow], q: &str, limit: usize) -> Vec<&'a SearchRow> {
    let q = q.trim().to_lowercase();
    let q_loose = loose(&q);
    if q.is_empty() {
        return Vec::new();
    }
    let mut hits: Vec<(u32, &'a SearchRow)> =
        records.iter().filter_map(|r| score(r, &q, &q_loose).map(|s| (s, r))).collect();
    hits.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.number.cmp(&b.1.number)).then_with(|| a.1.id.cmp(&b.1.id)));
    hits.into_iter().take(limit).map(|(_, r)| r).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rec(id: &str, number: &str, name: &str, aliases: &[&str], pinyin: &str) -> SearchRow {
        SearchRow {
            id: id.into(),
            number: number.into(),
            name: name.into(),
            aliases: aliases.iter().map(|s| s.to_string()).collect(),
            pinyin: pinyin.into(),
            media_type: "tv".into(),
            level: "central".into(),
            gb: "000000".into(),
            has_programmes: true,
        }
    }

    fn records() -> Vec<SearchRow> {
        vec![
            rec("cctv1.cn", "0000000001", "CCTV-1 综合", &["CCTV1", "央视一套"], "cctvzh"),
            rec("cctv10.cn", "0000000010", "CCTV-10 科教", &["CCTV10"], "cctvkj"),
            rec("hunantv.cn", "4300000001", "湖南卫视", &["芒果台"], "hnws"),
        ]
    }

    #[test]
    fn ranks_exact_then_prefix_then_contains() {
        let r = records();
        let ids = |q: &str| search(&r, q, 10).iter().map(|x| x.id.as_str()).collect::<Vec<_>>();
        assert_eq!(ids("cctv1"), vec!["cctv1.cn", "cctv10.cn"]);
        assert_eq!(ids("CCTV-1 综合"), vec!["cctv1.cn"]);
        assert_eq!(ids("芒果台"), vec!["hunantv.cn"]);
        assert_eq!(ids("hnws"), vec!["hunantv.cn"]);
        assert_eq!(ids("0000000001"), vec!["cctv1.cn"]);
        assert_eq!(ids("hunantv.cn"), vec!["hunantv.cn"]);
        assert!(ids("zzz").is_empty());
    }

    #[test]
    fn item_matches_all_json_positions() {
        let r = records();
        assert_eq!(
            to_item(&r[0]),
            vec!["cctv1.cn", "0000000001", "CCTV-1 综合", "tv|central|000000", "CCTV1 央视一套", "cctvzh"]
        );
    }
}
