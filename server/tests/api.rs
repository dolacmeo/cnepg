//! 端到端集成测试：覆盖每个端点、参数校验失败路径、checksum 失败、增量/全量、缓存失效、OpenAPI。
mod common;

use std::collections::HashSet;

use common::*;
use serde_json::{Value, json};

fn arr(v: &Value) -> &Vec<Value> {
    v.as_array().unwrap_or_else(|| panic!("expected array, got {v}"))
}

fn str<'a>(v: &'a Value, key: &str) -> &'a str {
    v[key].as_str().unwrap_or_else(|| panic!("expected string at {key}: {v}"))
}

#[tokio::test]
async fn health_reports_data_version() {
    let s = start().await;
    let (status, headers, body) = get_json(&s.url("/v1/health")).await;
    assert_eq!(status, 200);
    assert_eq!(headers.get("content-type").unwrap(), "application/json");
    assert_eq!(body["status"], "ok");
    assert_eq!(body["schema"], "cnepg/health/v1");
    assert_eq!(body["timezone"], "Asia/Shanghai");
    assert!(str(&body, "time").ends_with("+08:00"));
    let d = &body["data"];
    assert_eq!(d["latestD"], "2026-12-05");
    assert_eq!(d["generatedAt"], "2026-12-05T02:17:03+08:00");
    assert_eq!(d["bundles"], 1);
    assert_eq!(d["channels"], 4, "3 个有数据的频道 + all.json 登记的 cctv3");
    assert_eq!(d["channelsWithProgrammes"], 3);
    assert_eq!(d["programmes"], 15, "7 + 5 + 1 + 2");
    assert_eq!(d["channelDays"], 4);
    assert!(d["ingestedAt"].as_str().unwrap().ends_with("+08:00"));
}

#[tokio::test]
async fn channels_filters_and_cursor_pagination() {
    let s = start().await;
    let (status, headers, all) = get_json(&s.url("/v1/channels?limit=2")).await;
    assert_eq!(status, 200);
    assert_eq!(headers.get("cache-control").unwrap(), "public, max-age=300");
    assert!(headers.get("etag").is_some());
    assert_eq!(all["schema"], "cnepg/channel-list/v1");
    assert_eq!(all["timezone"], "Asia/Shanghai");
    assert_eq!(all["generatedAt"], "2026-12-05T02:17:03+08:00");
    assert_eq!(all["total"], 4);
    let items = arr(&all["items"]);
    assert_eq!(items.len(), 2);
    assert_eq!(str(&items[0], "id"), "cctv1.cn");
    assert_eq!(str(&items[1], "id"), "cctv2.cn");
    let cursor = str(&all, "nextCursor").to_string();
    let (_, _, p2) = get_json(&s.url(&format!("/v1/channels?limit=2&cursor={cursor}"))).await;
    let items2 = arr(&p2["items"]);
    assert_eq!(items2.len(), 2);
    assert_eq!(str(&items2[0], "id"), "cctv3.cn");
    assert_eq!(str(&items2[1], "id"), "rthkradio1.cn");
    assert!(p2["nextCursor"].is_null());
    for key in ["id", "number", "name", "mediaType", "level", "province", "gb", "logo", "logoCdn", "hasProgrammes"] {
        assert!(items[0].get(key).is_some(), "missing {key}");
    }

    let (_, _, radio) = get_json(&s.url("/v1/channels?mediaType=radio")).await;
    assert_eq!(radio["total"], 1);
    assert_eq!(str(&arr(&radio["items"])[0], "id"), "rthkradio1.cn");
    let (_, _, hk) = get_json(&s.url("/v1/channels?gb=810000")).await;
    assert_eq!(hk["total"], 1);
    let (_, _, prov) = get_json(&s.url("/v1/channels?level=province")).await;
    assert_eq!(prov["total"], 1);
    let (_, _, none) = get_json(&s.url("/v1/channels?hasProgrammes=false")).await;
    assert_eq!(none["total"], 1);
    assert_eq!(str(&arr(&none["items"])[0], "id"), "cctv3.cn");
    assert_eq!(arr(&none["items"])[0]["hasProgrammes"], false);
    let (_, _, comb) = get_json(&s.url("/v1/channels?mediaType=tv&gb=000000&hasProgrammes=true")).await;
    assert_eq!(comb["total"], 2);
    let (status, _, _) = get_json(&s.url("/v1/channels?limit=99999")).await;
    assert_eq!(status, 200, "limit 被钳制到上限");

    for q in ["mediaType=x", "level=x", "gb=12", "limit=abc", "hasProgrammes=maybe", "cursor=zzz"] {
        let (status, headers, body) = get_json(&s.url(&format!("/v1/channels?{q}"))).await;
        assert_eq!(status, 400, "{q}");
        assert_eq!(headers.get("content-type").unwrap(), "application/problem+json");
        assert_eq!(body["status"], 400);
        assert_eq!(body["title"], "Bad Request");
        assert!(body["type"].as_str().unwrap().starts_with("https://cnepg.dev/problems/"));
    }
}

#[tokio::test]
async fn channel_detail_matches_contract_and_404() {
    let s = start().await;
    let (status, _, ch) = get_json(&s.url("/v1/channels/cctv1.cn")).await;
    assert_eq!(status, 200);
    assert_eq!(ch["schema"], "cnepg/channel/v1");
    assert_eq!(ch["id"], "cctv1.cn");
    assert_eq!(ch["number"], "0000000001");
    assert_eq!(ch["name"], "CCTV-1 综合");
    assert_eq!(ch["mediaType"], "tv");
    assert_eq!(ch["level"], "central");
    assert_eq!(ch["status"], "active");
    assert_eq!(ch["province"], "中央");
    assert_eq!(ch["gb"], "000000");
    assert!(ch["logo"].is_null());
    assert!(ch["logoCdn"].is_null(), "fixture 没有 logoCdn 字段时为 null");
    assert_eq!(ch["aliases"], json!(["CCTV1", "央视一套", "中央电视台综合频道"]));
    assert_eq!(ch["frequencies"], json!([{ "band": "satellite", "value": "3808 H 27500", "city": null }]));
    assert_eq!(ch["days"], json!([{ "date": "2026-12-04", "count": 7, "source": "cntv-zh" }, { "date": "2026-12-05", "count": 5, "source": "cntv-zh" }]));

    let (status, headers, body) = get_json(&s.url("/v1/channels/nope.cn")).await;
    assert_eq!(status, 404);
    assert_eq!(headers.get("content-type").unwrap(), "application/problem+json");
    assert_eq!(body["title"], "Not Found");
    assert!(body["detail"].as_str().unwrap().contains("nope.cn"));
}

#[tokio::test]
async fn programs_by_date_default_and_errors() {
    let s = start_at("2026-12-04T19:10:00+08:00").await;
    let (status, _, p) = get_json(&s.url("/v1/channels/cctv1.cn/programs?date=2026-12-04")).await;
    assert_eq!(status, 200);
    assert_eq!(p["schema"], "cnepg/programmes/v1");
    assert_eq!(p["id"], "cctv1.cn");
    assert_eq!(p["date"], "2026-12-04");
    assert_eq!(p["timezone"], "Asia/Shanghai");
    assert_eq!(p["source"], "cntv-zh");
    let progs = arr(&p["programmes"]);
    assert_eq!(progs.len(), 7);
    assert_eq!(progs[3]["s"], "2026-12-04T19:00:00+08:00");
    assert_eq!(progs[3]["e"], "2026-12-04T19:30:00+08:00");
    assert_eq!(progs[3]["title"], "新闻联播");
    assert_eq!(progs[6]["e"], "2026-12-05T00:15:00+08:00", "允许跨零点");
    assert!(progs[3].get("desc").is_none(), "可选字段无则省略");

    // 默认 date = 服务端当前 Asia/Shanghai 日期（固定时钟 → 2026-12-04）
    let (status, _, p) = get_json(&s.url("/v1/channels/cctv1.cn/programs")).await;
    assert_eq!(status, 200);
    assert_eq!(p["date"], "2026-12-04");

    // 可选字段有则带上
    let (_, _, r) = get_json(&s.url("/v1/channels/rthkradio1.cn/programs?date=2026-12-05")).await;
    assert_eq!(arr(&r["programmes"])[0]["desc"], "港台早晨新聞報道");
    assert_eq!(arr(&r["programmes"])[0]["category"], "新聞");

    let (status, _, body) = get_json(&s.url("/v1/channels/cctv2.cn/programs?date=2026-12-04")).await;
    assert_eq!(status, 404, "该日无分片 → 404");
    assert_eq!(body["title"], "Not Found");
    let (status, _, _) = get_json(&s.url("/v1/channels/ghost.cn/programs")).await;
    assert_eq!(status, 404);
    let (status, _, body) = get_json(&s.url("/v1/channels/cctv1.cn/programs?date=20261204")).await;
    assert_eq!(status, 400);
    assert_eq!(body["title"], "Bad Request");
}

#[tokio::test]
async fn now_next_is_computed_server_side_in_asia_shanghai() {
    let s = start_at("2026-12-04T19:10:00+08:00").await;
    let (status, headers, body) = get_json(&s.url("/v1/now-next")).await;
    assert_eq!(status, 200);
    assert_eq!(headers.get("cache-control").unwrap(), "public, max-age=15");
    assert_eq!(body["schema"], "cnepg/now-next/v1");
    assert_eq!(body["time"], "2026-12-04T19:10:00+08:00");
    assert_eq!(body["total"], 3, "默认只含有节目单的频道");
    let items: Vec<&Value> = arr(&body["items"]).iter().collect();
    let cctv1 = items.iter().find(|c| c["id"] == "cctv1.cn").unwrap();
    assert_eq!(cctv1["now"]["title"], "新闻联播", "now 满足 s <= t < e");
    assert_eq!(cctv1["now"]["s"], "2026-12-04T19:00:00+08:00");
    assert_eq!(cctv1["next"]["title"], "天气预报");
    let cctv2 = items.iter().find(|c| c["id"] == "cctv2.cn").unwrap();
    assert!(cctv2["now"].is_null(), "空档时 now 为 null");
    assert_eq!(cctv2["next"]["title"], "经济半小时");
    assert_eq!(cctv2["next"]["s"], "2026-12-05T19:00:00+08:00");

    // 跨零点：12-04 23:30 → 12-05 00:15 的档在 00:05 仍是 now
    let s2 = start_at("2026-12-05T00:05:00+08:00").await;
    let (_, _, body) = get_json(&s2.url("/v1/now-next?mediaType=tv&gb=000000")).await;
    assert_eq!(body["total"], 2);
    let cctv1 = arr(&body["items"]).iter().find(|c| c["id"] == "cctv1.cn").unwrap();
    assert_eq!(cctv1["now"]["title"], "晚间新闻");
    assert_eq!(cctv1["next"]["title"], "记录片：自然");

    // 过滤
    let (_, _, radio) = get_json(&s.url("/v1/now-next?mediaType=radio")).await;
    assert_eq!(radio["total"], 1);
    assert_eq!(arr(&radio["items"])[0]["id"], "rthkradio1.cn");
    assert!(arr(&radio["items"])[0]["now"].is_null());
    assert_eq!(arr(&radio["items"])[0]["next"]["title"], "早晨新聞");
    let (_, _, all) = get_json(&s.url("/v1/now-next?hasProgrammes=false")).await;
    assert_eq!(all["total"], 1);
    assert_eq!(arr(&all["items"])[0]["id"], "cctv3.cn");
    assert!(arr(&all["items"])[0]["next"].is_null());
    let (status, _, _) = get_json(&s.url("/v1/now-next?mediaType=x")).await;
    assert_eq!(status, 400);
    // 分页
    let (_, _, page) = get_json(&s.url("/v1/now-next?limit=2")).await;
    assert_eq!(arr(&page["items"]).len(), 2);
    assert!(page["nextCursor"].is_string());
}

#[tokio::test]
async fn search_by_name_alias_number_and_pinyin() {
    let s = start().await;
    let ids = |body: &Value| arr(&body["items"]).iter().map(|i| i[0].as_str().unwrap().to_string()).collect::<Vec<_>>();
    let (status, _, body) = get_json(&s.url("/v1/search?q=cctv1")).await;
    assert_eq!(status, 200);
    assert_eq!(body["schema"], "cnepg/search/v1");
    assert_eq!(body["query"], "cctv1");
    assert_eq!(body["count"], 1, "id 前缀 cctv1 + 别名 CCTV1 都指向 cctv1.cn");
    assert_eq!(ids(&body)[0], "cctv1.cn");
    let item = &arr(&body["items"])[0];
    assert_eq!(item.as_array().unwrap().len(), 6, "位置数组与 all.json 一致");
    assert_eq!(item[1], "0000000001");
    assert_eq!(item[2], "CCTV-1 综合");
    assert_eq!(item[3], "tv|central|000000");
    assert_eq!(item[4], "CCTV1 央视一套 中央电视台综合频道");
    assert_eq!(item[5], "cctvzh");

    let (_, _, alias) = get_json(&s.url("/v1/search?q=央视一套")).await;
    assert_eq!(ids(&alias), vec!["cctv1.cn"]);
    let (_, _, num) = get_json(&s.url("/v1/search?q=8100001001")).await;
    assert_eq!(ids(&num), vec!["rthkradio1.cn"]);
    let (_, _, py) = get_json(&s.url("/v1/search?q=xgdtdyt")).await;
    assert_eq!(ids(&py), vec!["rthkradio1.cn"]);
    let (_, _, idq) = get_json(&s.url("/v1/search?q=cctv3.cn")).await;
    assert_eq!(ids(&idq), vec!["cctv3.cn"], "all.json 登记但无节目单的频道也能搜到");
    let (_, _, only) = get_json(&s.url("/v1/search?q=cctv&hasProgrammes=true")).await;
    assert!(!ids(&only).contains(&"cctv3.cn".to_string()));
    let (_, _, none) = get_json(&s.url("/v1/search?q=zzzz")).await;
    assert_eq!(none["count"], 0);
    let (status, _, body) = get_json(&s.url("/v1/search")).await;
    assert_eq!(status, 400, "缺少 q");
    assert_eq!(body["title"], "Bad Request");
    let (status, _, _) = get_json(&s.url("/v1/search?q=%20%20")).await;
    assert_eq!(status, 400, "空白 q");
}

#[tokio::test]
async fn sources_and_coverage() {
    let s = start().await;
    let (status, _, body) = get_json(&s.url("/v1/sources")).await;
    assert_eq!(status, 200);
    assert_eq!(body["schema"], "cnepg/sources/v1");
    assert_eq!(body["d"], "2026-12-05");
    let items: Vec<&Value> = arr(&body["items"]).iter().collect();
    let cntv = items.iter().find(|i| i["id"] == "cntv-zh").unwrap();
    assert_eq!(cntv["channels"], 2);
    assert_eq!(cntv["programmes"], 13);
    assert_eq!(cntv["publishable"], true);
    assert_eq!(cntv["tier"], "official");
    assert_eq!(cntv["lastStatus"], "ok");
    let tvmao = items.iter().find(|i| i["id"] == "tvmao-zh");
    assert!(tvmao.is_none(), "只在 faces 里出现的源不算已登记来源");
    assert_eq!(items.len(), 2);

    let (status, _, cov) = get_json(&s.url("/v1/coverage")).await;
    assert_eq!(status, 200);
    assert_eq!(cov["schema"], "cnepg/coverage/v1");
    assert_eq!(cov["D"], "2026-12-05");
    assert_eq!(cov["window"], json!(["2026-12-04", "2026-12-05"]));
    assert_eq!(cov["attempted"], 4);
    assert_eq!(cov["publishable"], 3);
    assert_eq!(cov["withDataAnyFace"], 3);
    assert_eq!(cov["bySourceChannels"]["rthk-hk"], 1);
    assert_eq!(cov["bySourceProgrammes"]["cntv-zh"], 13);
    assert_eq!(cov["faces"]["sourceTier"]["cntv-zh"], "official");
    assert_eq!(cov["uncovered"], json!(["cctv3.cn"]));
    assert_eq!(cov["rates"]["publishable"], 0.75);
}

#[tokio::test]
async fn xmltv_plain_filtered_and_gzip() {
    let s = start().await;
    let (status, headers, xml) = get_text(&s.url("/v1/xmltv?date=2026-12-04")).await;
    assert_eq!(status, 200);
    assert!(headers.get("content-type").unwrap().to_str().unwrap().starts_with("application/xml"));
    assert!(xml.starts_with("<?xml version=\"1.0\" encoding=\"UTF-8\"?>"));
    assert!(xml.contains("<channel id=\"cctv1.cn\">"));
    assert!(xml.contains("<display-name>CCTV-1 综合</display-name>"));
    assert!(xml.contains("<programme start=\"20261204190000 +0800\" stop=\"20261204193000 +0800\" channel=\"cctv1.cn\">"));
    assert!(xml.contains("<title>新闻联播</title>"));
    assert!(xml.contains("stop=\"20261205001500 +0800\""), "跨零点档按开始日归入");
    assert!(!xml.contains("rthkradio1.cn"), "12-04 只有 cctv1 有节目");

    let (_, _, hk) = get_text(&s.url("/v1/xmltv?date=2026-12-05&gb=810000")).await;
    assert!(hk.contains("<channel id=\"rthkradio1.cn\">"));
    assert!(!hk.contains("cctv1.cn"));
    assert!(hk.contains("<desc>港台早晨新聞報道</desc>"));
    assert!(hk.contains("<category>新聞</category>"));

    let (status, _, body) = get_json(&s.url("/v1/xmltv?date=bad")).await;
    assert_eq!(status, 400);
    assert_eq!(body["title"], "Bad Request");
    let (status, _, _) = get_json(&s.url("/v1/xmltv?gb=1")).await;
    assert_eq!(status, 400);

    // gzip：裸 HTTP 验证字节与响应头
    let (status, headers, gz) = raw_get(&s.addr, "/v1/xmltv?date=2026-12-04", &[("Accept-Encoding", "gzip")]).await;
    assert_eq!(status, 200);
    assert_eq!(headers.get("content-encoding").unwrap(), "gzip");
    assert_eq!(headers.get("vary").unwrap(), "Accept-Encoding");
    let mut decoder = flate2::read::GzDecoder::new(&gz[..]);
    let mut xml = String::new();
    std::io::Read::read_to_string(&mut decoder, &mut xml).expect("gunzip");
    assert!(xml.contains("<title>新闻联播</title>"));

    let (status, headers, gz2) = raw_get(&s.addr, "/v1/xmltv?date=2026-12-04&gzip=true", &[]).await;
    assert_eq!(status, 200);
    assert_eq!(headers.get("content-encoding").unwrap(), "gzip");
    assert_eq!(gz2, gz, "gzip 输出字节稳定（mtime=0）");

    let (status, headers, plain) = raw_get(&s.addr, "/v1/xmltv?date=2026-12-04", &[]).await;
    assert_eq!(status, 200);
    assert!(!headers.contains_key("content-encoding"));
    assert!(String::from_utf8_lossy(&plain).contains("<tv "));
}

#[tokio::test]
async fn checksum_failure_is_recorded_and_not_ingested() {
    let dirs = vec![fixture("bundle-2026-12-05"), fixture("bundle-bad")];
    let s = start_with(test_config(Default::default(), dirs, vec![]), None, false).await;
    let report = cnepg_server::ingest::ingest_all(&s.ctx, false).await;
    assert_eq!(report.ingested(), 1);
    assert_eq!(report.failed(), 1);

    let (_, _, bundles) = get_json(&s.url("/v1/bundles")).await;
    assert_eq!(bundles["schema"], "cnepg/bundle-list/v1");
    let items: Vec<&Value> = arr(&bundles["items"]).iter().collect();
    assert_eq!(items.len(), 2);
    let bad = items.iter().find(|b| str(b, "status") == "checksum-mismatch").expect("bad bundle recorded");
    assert!(str(bad, "path").contains("bundle-bad"));
    assert_eq!(bad["totalFiles"], 11);
    assert_eq!(bad["verifiedFiles"], 10);
    assert_eq!(bad["failedFiles"], json!(["site/d/2026-12-04/cctv1.cn.json: sha256 不符"]));
    assert_eq!(bad["latest"], false);
    let good = items.iter().find(|b| str(b, "status") == "ok").unwrap();
    assert_eq!(good["verifiedFiles"], 11);
    assert_eq!(good["latest"], true);
    assert_eq!(good["window"], json!(["2026-12-04", "2026-12-05"]));
    assert_eq!(good["publishableSources"], json!(["cntv-zh", "rthk-hk"]));
    assert_eq!(good["channels"], 3);
    assert_eq!(good["programmes"], 15);

    // 被篡改的分片没有入库
    let (_, _, p) = get_json(&s.url("/v1/channels/cctv1.cn/programs?date=2026-12-04")).await;
    assert_eq!(arr(&p["programmes"])[3]["title"], "新闻联播");
    let (_, _, health) = get_json(&s.url("/v1/health")).await;
    assert_eq!(health["data"]["bundles"], 2);
    assert_eq!(health["data"]["programmes"], 15);
}

#[tokio::test]
async fn incremental_skip_and_reingest() {
    let s = start().await;
    let again = cnepg_server::ingest::ingest_all(&s.ctx, false).await;
    assert_eq!(again.skipped(), 1, "{}", again.summary());
    assert_eq!(again.ingested(), 0);

    let full = cnepg_server::ingest::ingest_all(&s.ctx, true).await;
    assert_eq!(full.ingested(), 1, "{}", full.summary());
    let (_, _, health) = get_json(&s.url("/v1/health")).await;
    assert_eq!(health["data"]["programmes"], 15, "全量重做不产生重复");
    assert_eq!(health["data"]["channels"], 4);
}

#[tokio::test]
async fn etag_cache_hits_and_invalidates_after_ingest() {
    let s = start_with(test_config(Default::default(), vec![fixture("bundle-2026-12-05")], vec![]), None, false).await;
    let (status, headers, empty) = get_json(&s.url("/v1/channels")).await;
    assert_eq!(status, 200);
    assert_eq!(empty["total"], 0);
    let etag_empty = headers.get("etag").unwrap().to_str().unwrap().to_string();
    let etag = headers.get("etag").unwrap().clone();
    let client = reqwest::Client::new();
    let re = client.get(s.url("/v1/channels")).header("if-none-match", etag).send().await.expect("send");
    assert_eq!(re.status(), 304);
    assert_eq!(re.headers().get("etag").unwrap().to_str().unwrap(), etag_empty);
    assert_eq!(re.headers().get("cache-control").unwrap(), "public, max-age=300");

    let report = cnepg_server::ingest::ingest_all(&s.ctx, false).await;
    assert_eq!(report.ingested(), 1);
    let re = client.get(s.url("/v1/channels")).header("if-none-match", &etag_empty).send().await.expect("send");
    assert_eq!(re.status(), 200, "数据变化后旧 ETag 失效");
    let new_etag = re.headers().get("etag").unwrap().to_str().unwrap().to_string();
    assert_ne!(new_etag, etag_empty);
    let body: Value = re.json().await.expect("json");
    assert_eq!(body["total"], 4);

    // 第二次命中服务端缓存：正文与 ETag 相同
    let re2 = client.get(s.url("/v1/channels")).send().await.expect("send");
    assert_eq!(re2.headers().get("etag").unwrap().to_str().unwrap(), new_etag);
    let (_, _, health) = get_json(&s.url("/v1/health")).await;
    assert!(health["data"]["cacheEntries"].as_u64().unwrap() >= 1);
}

#[tokio::test]
async fn openapi_is_complete_and_refs_resolve() {
    let s = start().await;
    let (status, _, doc) = get_json(&s.url("/openapi.json")).await;
    assert_eq!(status, 200);
    assert_eq!(doc["openapi"], "3.1.0");
    assert_eq!(doc["info"]["title"], "cnepg server API");
    assert_eq!(doc["info"]["version"], env!("CARGO_PKG_VERSION"));
    let paths = doc["paths"].as_object().expect("paths");
    for p in ["/v1/health", "/v1/channels", "/v1/channels/{id}", "/v1/channels/{id}/programs", "/v1/now-next", "/v1/search", "/v1/sources", "/v1/coverage", "/v1/xmltv", "/v1/bundles"] {
        assert!(paths.contains_key(p), "missing path {p}");
        assert!(doc["paths"][p]["get"].is_object(), "GET {p}");
    }
    let schemas = doc["components"]["schemas"].as_object().expect("schemas");
    for name in ["Problem", "HealthResponse", "ChannelListResponse", "Channel", "ChannelDay", "DayProgrammes", "Programme", "NowNextResponse", "SearchResponse", "SourcesResponse", "CoverageResponse", "BundlesResponse"] {
        assert!(schemas.contains_key(name), "missing schema {name}");
    }
    assert_eq!(schemas["Channel"]["properties"]["mediaType"]["type"], "string", "字段名与 data-contract 一致");
    assert!(schemas["Programme"]["properties"]["s"]["description"].as_str().unwrap().contains("ISO 8601"));
    assert!(schemas["Programme"]["required"].as_array().unwrap().contains(&json!("s")));

    // 所有 $ref 都能解析
    let mut refs = HashSet::new();
    collect_refs(&doc, &mut refs);
    assert!(!refs.is_empty());
    for r in refs {
        assert!(resolve_ref(&doc, &r).is_some(), "unresolved {r}");
    }

    let (status, headers, _) = get_text(&s.url("/openapi.yaml")).await;
    assert_eq!(status, 200);
    assert!(headers.get("content-type").unwrap().to_str().unwrap().starts_with("application/yaml"));
}

fn collect_refs(v: &Value, out: &mut HashSet<String>) {
    match v {
        Value::Object(m) => {
            if let Some(Value::String(r)) = m.get("$ref") {
                out.insert(r.clone());
            }
            for x in m.values() {
                collect_refs(x, out);
            }
        }
        Value::Array(a) => a.iter().for_each(|x| collect_refs(x, out)),
        _ => {}
    }
}

fn resolve_ref<'a>(doc: &'a Value, r: &str) -> Option<&'a Value> {
    let r = r.strip_prefix("#/")?;
    let mut cur = doc;
    for seg in r.split('/') {
        cur = cur.get(seg)?;
    }
    Some(cur)
}

#[tokio::test]
async fn problem_json_for_unknown_routes_methods_and_reserved_mcp() {
    let s = start().await;
    let (status, headers, body) = get_json(&s.url("/v1/nope")).await;
    assert_eq!(status, 404);
    assert_eq!(headers.get("content-type").unwrap(), "application/problem+json");
    assert_eq!(body["title"], "Not Found");
    assert_eq!(body["instance"], "/v1/nope");

    let client = reqwest::Client::new();
    let re = client.post(s.url("/v1/channels")).json(&json!({})).send().await.expect("send");
    assert_eq!(re.status(), 405);
    assert_eq!(re.headers().get("content-type").unwrap(), "application/problem+json");
    let body: Value = re.json().await.expect("json");
    assert_eq!(body["title"], "Method Not Allowed");

    // /mcp 现由 MCP Streamable HTTP 接管（见 tests/mcp.rs）；GET 不带会话 → 405 problem+json
    let (status, _, _) = get_text(&s.url("/mcp")).await;
    #[cfg(feature = "mcp")]
    assert_eq!(status, 405, "GET /mcp：无状态模式没有独立 SSE 流");
    #[cfg(not(feature = "mcp"))]
    assert_eq!(status, 404, "mcp feature 关闭时 /mcp 不存在");

    let (status, _, idx) = get_json(&s.url("/")).await;
    assert_eq!(status, 200);
    assert_eq!(idx["openapi"], "/openapi.json");
}

#[tokio::test]
async fn external_search_index_registers_registry_channels() {
    // bundle 之外的全库索引：用 CNEPG_SEARCH_INDEX 指向同一份 all.json 也能登记全库频道与拼音
    let mut cfg = test_config(Default::default(), vec![], vec![]);
    cfg.search_index = Some(fixture("bundle-2026-12-05").join("site").join("all.json"));
    let s = start_with(cfg, None, false).await;
    let report = cnepg_server::ingest::ingest_all(&s.ctx, false).await;
    assert_eq!(report.failed(), 0, "{}", report.summary());
    let (_, _, health) = get_json(&s.url("/v1/health")).await;
    assert_eq!(health["data"]["channels"], 4);
    assert_eq!(health["data"]["channelsWithProgrammes"], 0, "只有索引，没有节目单");
    let (_, _, body) = get_json(&s.url("/v1/search?q=xgdtdyt")).await;
    assert_eq!(arr(&body["items"])[0][0], "rthkradio1.cn");
    let (_, _, ch) = get_json(&s.url("/v1/channels/cctv1.cn")).await;
    assert_eq!(ch["aliases"], json!(["CCTV1", "央视一套", "中央电视台综合频道"]));
    assert_eq!(ch["days"], json!([]));
}

#[tokio::test]
async fn remote_bundle_tar_gz_is_pulled_and_ingested() {
    let bytes = tar_gz_dir(&fixture("bundle-2026-12-05"), "bundle-2026-12-05");
    let url = serve_bytes("/bundle-2026-12-05.tar.gz", "application/gzip", bytes).await;
    let s = start_with(test_config(Default::default(), vec![], vec![url]), None, false).await;
    let report = cnepg_server::ingest::ingest_all(&s.ctx, false).await;
    assert_eq!(report.ingested(), 1, "{}", report.summary());
    let (_, _, health) = get_json(&s.url("/v1/health")).await;
    assert_eq!(health["data"]["channels"], 4);
    assert_eq!(health["data"]["programmes"], 15);
    assert!(health["data"]["ingestedAt"].is_string());
    let again = cnepg_server::ingest::ingest_all(&s.ctx, false).await;
    assert_eq!(again.skipped(), 1, "同一归档再次拉取后按 generatedAt 判定未变化");
}
