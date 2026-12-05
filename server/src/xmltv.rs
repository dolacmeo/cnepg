//! XMLTV 生成（与 scripts/build_bundle.py 的 build_xmltv 同构：频道、节目按 id / start 升序，字节稳定）。
use crate::store::XmltvData;
use crate::timeutil;

/// 渲染 XMLTV 文档。
pub fn render(data: &XmltvData) -> String {
    let mut out = String::new();
    out.push_str("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n");
    out.push_str("<tv generator-info-name=\"cnepg-server\" generator-info-url=\"https://github.com/dolacmeo/cnepg\">\n");
    for (id, number, name) in &data.channels {
        out.push_str(&format!("  <channel id=\"{}\">\n", attr(id)));
        if !name.is_empty() {
            out.push_str(&format!("    <display-name>{}</display-name>\n", text(name)));
        }
        if !number.is_empty() {
            out.push_str(&format!("    <display-name>{}</display-name>\n", text(number)));
        }
        out.push_str("  </channel>\n");
    }
    for (channel_id, p) in &data.programmes {
        out.push_str(&format!(
            "  <programme start=\"{}\" stop=\"{}\" channel=\"{}\">\n",
            timeutil::xmltv_time(p.s_epoch),
            timeutil::xmltv_time(p.e_epoch),
            attr(channel_id)
        ));
        out.push_str(&format!("    <title>{}</title>\n", text(&p.title)));
        if let Some(d) = &p.description {
            out.push_str(&format!("    <desc>{}</desc>\n", text(d)));
        }
        if let Some(c) = &p.category {
            out.push_str(&format!("    <category>{}</category>\n", text(c)));
        }
        out.push_str("  </programme>\n");
    }
    out.push_str("</tv>\n");
    out
}

fn text(s: &str) -> String {
    s.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

fn attr(s: &str) -> String {
    text(s).replace('"', "&quot;").replace('\'', "&apos;")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn renders_sorted_and_escaped() {
        let data = XmltvData {
            channels: vec![("a.cn".into(), "1".into(), "A & B".into())],
            programmes: vec![(
                "a.cn".into(),
                crate::store::ProgrammeRow {
                    s: String::new(),
                    e: String::new(),
                    s_epoch: 1793770800,
                    e_epoch: 1793772600,
                    title: "新闻 <联播>".into(),
                    description: Some("第一行\n第二行".into()),
                    category: None,
                    rating: None,
                },
            )],
        };
        let xml = render(&data);
        assert!(xml.starts_with("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<tv "));
        assert!(xml.contains("<display-name>A &amp; B</display-name>"));
        assert!(xml.contains("<title>新闻 &lt;联播&gt;</title>"));
        assert!(xml.contains("<desc>第一行\n第二行</desc>"));
        assert!(xml.contains(&format!(
            "start=\"{}\" stop=\"{}\" channel=\"a.cn\"",
            crate::timeutil::xmltv_time(1793770800),
            crate::timeutil::xmltv_time(1793772600)
        )));
    }
}
