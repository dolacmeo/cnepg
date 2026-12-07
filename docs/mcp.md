# cnepg MCP 接口

服务端（`server/`，Rust，rmcp）在同一进程内提供 MCP，与 REST 共用同一套处理逻辑。REST 说明见 [server/README.md](../server/README.md)。

MCP 由 Cargo feature `mcp` 提供（默认开启）：用 `--no-default-features` 构建时不会编译 rmcp，本节描述的 `/mcp` 端点也不存在（请求返回 404）。只做入库与查询的嵌入方可据此裁掉 MCP 的依赖面（见 [server/README.md](../server/README.md) §10）。

## 1. 端点与传输

| 项 | 取值 |
|---|---|
| 端点 | `POST /mcp`（与 REST 同端口，默认 `http://127.0.0.1:8080/mcp`） |
| 传输 | MCP **Streamable HTTP**（JSON-RPC 2.0 over HTTP） |
| 会话 | **无状态**：服务端不分配 `Mcp-Session-Id`，每个请求独立处理（多实例部署无需会话粘滞）；通知返回 `202 Accepted` 空体 |
| 响应格式 | `application/json`（简单请求 / 响应）；客户端必须发送 `Accept: application/json, text/event-stream`，否则 406 |
| 方法 | `POST`（`GET /mcp` 不开放独立 SSE 流 → 405；无会话可 `DELETE` → 405） |
| 协议版本 | 由 `initialize` 协商（如 `2025-06-18`） |
| Host 校验 | 防 DNS 重绑定：默认只接受 `localhost` / `127.0.0.1` / `::1`（任意端口）；对外部署用 `CNEPG_MCP_ALLOWED_HOSTS` 列出允许的 host 或 host:port（分号或逗号分隔），非空时**替换**默认值，例如 `cnepg.example.com,127.0.0.1` |
| 鉴权 | 无（本机 / 内网）；对外暴露请放在带鉴权的反向代理之后 |

## 2. 工具清单（与 REST 一一对应）

| 工具 | 参数 | 对应 REST | 返回（structuredContent） |
|---|---|---|---|
| `search_channels` | `q`（必填：名称 / 别名 / 台号 / id / 拼音首字母）、`mediaType?`（tv 或 radio，工具层过滤）、`limit?`（默认 50，最大 200） | `GET /v1/search` | `{ schema, query, count, items: [[id, number, name, facets, aliases, pinyin]] }`（与 `all.json` 位置数组一致） |
| `get_channel` | `id`（必填，如 `cctv1.cn`） | `GET /v1/channels/{id}` | `cnepg/channel/v1`：id、number、name、aliases、mediaType、level、status、province、gb、logo、frequencies、days[{date,count,source}] |
| `get_programmes` | `id`（必填）、`date?`（YYYY-MM-DD，默认服务端当天 Asia/Shanghai） | `GET /v1/channels/{id}/programs?date=` | `cnepg/programmes/v1`：id、date、timezone、source、programmes[{s,e,title,desc?,category?,rating?,padded?}] |
| `get_now_next` | `gb?`（6 位行政区划码）、`mediaType?` | `GET /v1/now-next` | `{ schema, timezone, time, generatedAt, total, items[{…, now, next}] }`；now 满足 s <= t < e，next 为 s > t 的第一档，t 为服务端当前时间 |
| `list_sources` | 无 | `GET /v1/sources` | `{ schema, d, items[{id, tier, license, publishable, channels, programmes, lastStatus, lastD}] }`；`license` 是源侧许可原文，未登记为 `null` |
| `get_coverage` | 无 | `GET /v1/coverage` | `coverage.json` 字段 + `rates`（相对 attempted 的比例）；`faces` 含 `publishableTiers` / `sourceTier` / `sourceLicense` |

每个 `tools/call` 的结果都同时带 `content[0]`（`type: "text"`，正文为结构化内容的 JSON 文本）与 `structuredContent`（对象）；`tools/list` 为每个工具给出 `inputSchema` 与 `outputSchema`。

## 3. 错误模型

| 情况 | 表现 |
|---|---|
| 资源不存在（频道不存在、该日无节目单、尚未入库 coverage） | JSON-RPC 错误 `-32002` RESOURCE_NOT_FOUND |
| 参数业务校验失败（mediaType 非 tv/radio、date 格式错误、gb 非 6 位） | JSON-RPC 错误 `-32602` INVALID_PARAMS |
| 未知方法 / 未知工具 | JSON-RPC 错误 `-32601` / `-32602` |
| 服务端内部错误 | JSON-RPC 错误 `-32603` INTERNAL_ERROR |
| 缺少必填字段、参数类型不符（inputSchema 校验） | 按 MCP 规范以工具执行错误报告：`result.isError = true`，`content[0].text` 说明缺失字段 |

## 4. 示例

```bash
# initialize
curl -s -X POST http://127.0.0.1:8080/mcp \
  -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'
# → {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-06-18","capabilities":{"tools":{...}},"serverInfo":{"name":"cnepg-server","version":"0.1.0"}}}

# tools/list
curl -s -X POST http://127.0.0.1:8080/mcp -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'

# tools/call：湖南卫视所属省份现在播什么
curl -s -X POST http://127.0.0.1:8080/mcp -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"get_now_next","arguments":{"gb":"430000"}}}'
# → result.structuredContent.items[0] = { id:"hunantv.cn", name:"湖南卫视", now:{s,e,title}, next:{s,e,title}, … }

# 错误：频道不存在
# → {"jsonrpc":"2.0","id":9,"error":{"code":-32002,"message":"channel ghost.cn not found"}}
```

### 客户端接入（Streamable HTTP）

- **MCP Inspector**：`npx @modelcontextprotocol/inspector`，Transport 选 Streamable HTTP，URL 填 `http://127.0.0.1:8080/mcp`。
- 支持 Streamable HTTP 的客户端（示意）：

```json
{ "mcpServers": { "cnepg": { "url": "http://127.0.0.1:8080/mcp" } } }
```

- 典型用法：「湖南卫视今晚播什么」→ `search_channels(q="湖南")` → `get_now_next(gb="430000")` 或 `get_programmes(id="hunantv.cn", date="<YYYY-MM-DD>")`；「哪些频道没有节目单」→ `get_coverage()` 看 `uncovered`。

## 5. 实现与测试

- 代码：`server/src/mcp.rs`（rmcp：`#[tool_router]` + `#[tool_handler]`，`StreamableHttpService` 以 `legacy_session_mode=false`、`json_response=true` 挂在 `/mcp`）；工具直接调用 REST 处理函数，参数名与 REST 查询参数一致（camelCase）。
- 测试：`server/tests/mcp.rs` 覆盖 initialize（协议协商、无会话）、notifications/initialized、ping、tools/list、六个工具的 tools/call（含默认 date、mediaType 过滤、固定时钟下的 now/next）、错误路径（未知工具、未知方法、缺必填字段、业务校验、406、非法请求体、GET 405）。
- OpenAPI 文档不包含 MCP（MCP 不在 REST 文档内）。
