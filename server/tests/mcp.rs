//! MCP（Streamable HTTP）集成测试：initialize / tools/list / 每个工具的 tools/call / 错误路径。
//! 默认编译（`mcp` feature 开启）；`--no-default-features` 时整份测试跳过。
#![cfg(feature = "mcp")]
mod common;

use common::*;
use serde_json::{Value, json};

const PROTOCOL: &str = "2025-06-18";

/// 发一条 JSON-RPC 请求到 /mcp（带规范的 Accept 头），返回 (状态码, 头, 响应 JSON)。
async fn rpc_with(s: &TestServer, body: &Value, accept: Option<&str>) -> (u16, reqwest::header::HeaderMap, String) {
    let client = reqwest::Client::new();
    let mut req = client.post(s.url("/mcp")).header("content-type", "application/json");
    if let Some(a) = accept {
        req = req.header("accept", a);
    }
    let resp = req.body(serde_json::to_string(body).unwrap()).send().await.expect("send");
    let status = resp.status().as_u16();
    let headers = resp.headers().clone();
    let text = resp.text().await.expect("body");
    (status, headers, text)
}

async fn rpc(s: &TestServer, method: &str, params: Value) -> (u16, reqwest::header::HeaderMap, Value) {
    let (status, headers, text) = rpc_with(s, &json!({ "jsonrpc": "2.0", "id": 1, "method": method, "params": params }), Some("application/json, text/event-stream")).await;
    let body: Value = serde_json::from_str(&text).unwrap_or_else(|e| panic!("not json ({e}): {text}"));
    (status, headers, body)
}

/// tools/call 并断言成功；返回 result。
async fn call(s: &TestServer, name: &str, args: Value) -> Value {
    let (status, _, body) = rpc(s, "tools/call", json!({ "name": name, "arguments": args })).await;
    assert_eq!(status, 200, "{body}");
    let result = &body["result"];
    assert_ne!(result["isError"], true, "{body}");
    assert_eq!(result["content"][0]["type"], "text", "{body}");
    result.clone()
}

/// tools/call 并断言返回 JSON-RPC 错误；返回错误对象。
async fn call_err(s: &TestServer, name: &str, args: Value) -> Value {
    let (status, _, body) = rpc(s, "tools/call", json!({ "name": name, "arguments": args })).await;
    assert_eq!(status, 200, "{body}");
    assert!(body["error"].is_object(), "expected error, got {body}");
    body["error"].clone()
}

#[tokio::test]
async fn initialize_negotiates_protocol_and_advertises_tools_statelessly() {
    let s = start().await;
    let (status, headers, body) = rpc(&s, "initialize", json!({
        "protocolVersion": PROTOCOL,
        "capabilities": {},
        "clientInfo": { "name": "cnepg-test", "version": "0.0.0" }
    })).await;
    assert_eq!(status, 200, "{body}");
    assert!(headers.get("content-type").unwrap().to_str().unwrap().starts_with("application/json"), "json_response 模式");
    assert!(headers.get("mcp-session-id").is_none(), "无状态模式不分配会话");
    assert_eq!(body["jsonrpc"], "2.0");
    assert_eq!(body["id"], 1);
    let r = &body["result"];
    assert_eq!(r["protocolVersion"], PROTOCOL);
    assert!(r["capabilities"]["tools"].is_object(), "{body}");
    assert_eq!(r["serverInfo"]["name"], "cnepg-server");
    assert_eq!(r["serverInfo"]["version"], env!("CARGO_PKG_VERSION"));

    // 无状态：通知不需要会话，返回 202 空体
    let (status, _, text) = rpc_with(&s, &json!({ "jsonrpc": "2.0", "method": "notifications/initialized" }), Some("application/json, text/event-stream")).await;
    assert_eq!(status, 202);
    assert!(text.is_empty(), "{text}");

    let (status, _, body) = rpc(&s, "ping", json!({})).await;
    assert_eq!(status, 200);
    assert_eq!(body["result"], json!({}));
}

#[tokio::test]
async fn tools_list_matches_rest_surface() {
    let s = start().await;
    let (_, _, body) = rpc(&s, "tools/list", json!({})).await;
    let tools = body["result"]["tools"].as_array().expect("tools");
    let mut names: Vec<&str> = tools.iter().map(|t| t["name"].as_str().unwrap()).collect();
    names.sort();
    assert_eq!(names, vec!["get_channel", "get_coverage", "get_now_next", "get_programmes", "list_sources", "search_channels"]);
    let by = |n: &str| tools.iter().find(|t| t["name"] == n).unwrap_or_else(|| panic!("missing {n}"));
    assert!(by("search_channels")["description"].as_str().unwrap().contains("/v1/search"));
    let sc = &by("search_channels")["inputSchema"];
    assert_eq!(sc["required"], json!(["q"]));
    assert_eq!(sc["properties"]["q"]["type"], "string");
    assert!(sc["properties"]["mediaType"].is_object(), "参数名与 REST 一致（camelCase）");
    assert!(sc["properties"]["limit"].is_object());
    assert_eq!(by("get_programmes")["inputSchema"]["required"], json!(["id"]));
    assert_eq!(by("get_now_next")["inputSchema"]["required"], Value::Null);
    assert!(by("get_now_next")["outputSchema"].is_object(), "结构化输出带 outputSchema");
    assert!(by("list_sources")["description"].as_str().unwrap().contains("/v1/sources"));
}

#[tokio::test]
async fn search_channels_returns_text_and_structured_content() {
    let s = start().await;
    let r = call(&s, "search_channels", json!({ "q": "cctv1" })).await;
    let sc = &r["structuredContent"];
    assert_eq!(sc["schema"], "cnepg/search/v1");
    assert_eq!(sc["count"], 1);
    assert_eq!(sc["items"][0][0], "cctv1.cn");
    assert_eq!(sc["items"][0].as_array().unwrap().len(), 6);
    assert_eq!(r["content"][0]["text"].as_str().unwrap(), serde_json::to_string(sc).unwrap(), "content.text 是结构化内容的 JSON 文本");

    let r = call(&s, "search_channels", json!({ "q": "港台", "mediaType": "radio", "limit": 5 })).await;
    assert_eq!(r["structuredContent"]["items"][0][0], "rthkradio1.cn");
    let r = call(&s, "search_channels", json!({ "q": "cctv" })).await;
    assert_eq!(r["structuredContent"]["count"], 3, "bundle 内的 site/all.json 已入库：cctv1/cctv2/cctv3");
    let r = call(&s, "search_channels", json!({ "q": "台", "mediaType": "radio" })).await;
    let ids: Vec<&str> = r["structuredContent"]["items"].as_array().unwrap().iter().map(|i| i[0].as_str().unwrap()).collect();
    assert_eq!(ids, vec!["rthkradio1.cn"], "mediaType 过滤只留电台");
}

#[tokio::test]
async fn get_channel_tool_and_not_found() {
    let s = start().await;
    let r = call(&s, "get_channel", json!({ "id": "cctv1.cn" })).await;
    let ch = &r["structuredContent"];
    assert_eq!(ch["schema"], "cnepg/channel/v1");
    assert_eq!(ch["id"], "cctv1.cn");
    assert_eq!(ch["aliases"], json!(["CCTV1", "央视一套", "中央电视台综合频道"]));
    assert_eq!(ch["days"][0]["date"], "2026-12-04");

    let e = call_err(&s, "get_channel", json!({ "id": "ghost.cn" })).await;
    assert_eq!(e["code"], -32002, "资源不存在 → RESOURCE_NOT_FOUND");
    assert!(e["message"].as_str().unwrap().contains("ghost.cn"));
}

#[tokio::test]
async fn get_programmes_tool_default_date_and_errors() {
    let s = start_at("2026-12-04T19:10:00+08:00").await;
    let r = call(&s, "get_programmes", json!({ "id": "cctv1.cn" })).await;
    assert_eq!(r["structuredContent"]["date"], "2026-12-04", "date 缺省为服务端当前日期");
    assert_eq!(r["structuredContent"]["programmes"].as_array().unwrap().len(), 7);
    let r = call(&s, "get_programmes", json!({ "id": "rthkradio1.cn", "date": "2026-12-05" })).await;
    assert_eq!(r["structuredContent"]["programmes"][0]["desc"], "港台早晨新聞報道");

    let e = call_err(&s, "get_programmes", json!({ "id": "cctv2.cn", "date": "2026-12-04" })).await;
    assert_eq!(e["code"], -32002, "该日无节目单 → RESOURCE_NOT_FOUND");
    let e = call_err(&s, "get_programmes", json!({ "id": "cctv1.cn", "date": "20261204" })).await;
    assert_eq!(e["code"], -32602, "date 格式错误 → INVALID_PARAMS");
    // 缺少必填字段：由 rmcp 按 MCP 规范以 isError 结果报告（执行错误），不是 JSON-RPC 错误
    let (status, _, body) = rpc(&s, "tools/call", json!({ "name": "get_programmes", "arguments": { "date": "2026-12-04" } })).await;
    assert_eq!(status, 200);
    assert_eq!(body["result"]["isError"], true, "{body}");
    assert!(body["result"]["content"][0]["text"].as_str().unwrap().contains("missing field"));
}

#[tokio::test]
async fn get_now_next_tool_uses_server_time() {
    let s = start_at("2026-12-04T19:10:00+08:00").await;
    let r = call(&s, "get_now_next", json!({})).await;
    let nn = &r["structuredContent"];
    assert_eq!(nn["schema"], "cnepg/now-next/v1");
    assert_eq!(nn["time"], "2026-12-04T19:10:00+08:00");
    let cctv1 = nn["items"].as_array().unwrap().iter().find(|c| c["id"] == "cctv1.cn").unwrap();
    assert_eq!(cctv1["now"]["title"], "新闻联播");
    assert_eq!(cctv1["next"]["title"], "天气预报");

    let r = call(&s, "get_now_next", json!({ "mediaType": "radio", "gb": "810000" })).await;
    let nn = &r["structuredContent"];
    assert_eq!(nn["total"], 1);
    assert_eq!(nn["items"][0]["id"], "rthkradio1.cn");

    let e = call_err(&s, "get_now_next", json!({ "mediaType": "x" })).await;
    assert_eq!(e["code"], -32602);
}

#[tokio::test]
async fn list_sources_and_get_coverage() {
    let s = start().await;
    let r = call(&s, "list_sources", json!({})).await;
    let items = r["structuredContent"]["items"].as_array().unwrap();
    assert_eq!(items.len(), 2);
    assert_eq!(items[0]["id"], "cntv-zh");
    assert_eq!(items[0]["lastStatus"], "ok");
    let r = call(&s, "get_coverage", json!({})).await;
    let cov = &r["structuredContent"];
    assert_eq!(cov["schema"], "cnepg/coverage/v1");
    assert_eq!(cov["D"], "2026-12-05");
    assert_eq!(cov["rates"]["publishable"], 0.75);
}

#[tokio::test]
async fn protocol_error_paths() {
    let s = start().await;
    // 未知工具：rmcp 以 JSON-RPC 错误报告
    let e = call_err(&s, "no_such_tool", json!({})).await;
    assert!(e["code"] == -32602 || e["code"] == -32601, "{e}");
    // 未知方法
    let (status, _, body) = rpc(&s, "no/such/method", json!({})).await;
    assert_eq!(status, 200);
    assert_eq!(body["error"]["code"], -32601, "METHOD_NOT_FOUND");
    // search_channels 缺少必填 q → isError 结果；媒体类型非法（业务校验）→ INVALID_PARAMS
    let (status, _, body) = rpc(&s, "tools/call", json!({ "name": "search_channels", "arguments": {} })).await;
    assert_eq!(status, 200);
    assert_eq!(body["result"]["isError"], true, "{body}");
    assert_eq!(call_err(&s, "search_channels", json!({ "q": "a", "mediaType": "x" })).await["code"], -32602);
    // Accept 不含 text/event-stream → 406
    let (status, _, _) = rpc_with(&s, &json!({ "jsonrpc": "2.0", "id": 1, "method": "ping" }), Some("application/json")).await;
    assert_eq!(status, 406);
    // 请求体不是合法 JSON-RPC
    let (status, _, text) = rpc_with(&s, &json!({ "hello": "world" }), Some("application/json, text/event-stream")).await;
    assert!(status == 400 || (status == 200 && text.contains("error")), "status={status} body={text}");
    // GET /mcp：无状态模式没有独立 SSE 流
    let (status, _, _) = get_text(&s.url("/mcp")).await;
    assert_eq!(status, 405);
}
