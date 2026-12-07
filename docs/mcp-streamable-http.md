# 对话 MCP Streamable HTTP

网页通过同源 `/mcp/` 入口使用 MCP，协议版本为 `2025-11-25`。后端使用
FastMCP 的标准 Streamable HTTP 实现，支持 `initialize`、
`notifications/initialized`、`tools/list` 和 `tools/call`。

每条 JSON-RPC 消息独立发送 HTTP POST。工具调用可以在该 POST 的响应中
先发送 `notifications/progress`，再返回最终 `CallToolResult`。
响应可以是 `application/json` 或 `text/event-stream`，前端两种均支持。
Streamable HTTP 中使用 SSE 编码流式响应属于该协议的正常行为。

本入口采用无状态传输，不分配 `Mcp-Session-Id`，不需要额外建立 GET 长连接。
业务会话仍使用 `session_id`，同一 ID 的多轮对话继续共享已有 MemorySaver 历史。

## 工具

| 工具 | 参数 | 最终结构化结果 |
|------|------|----------------|
| `chat` | `question`, `session_id` | `{"answer":"完整答案"}` |
| `diagnose` | `session_id` | 原有 `complete` 诊断事件，包含 `diagnosis.report` |
| `get_session_history` | `session_id` | `session_id`, `message_count`, `history` |
| `clear_session` | `session_id` | `{"status":"success","message":"会话已清空"}` |

需要实时输出时，调用方在 `tools/call.params._meta.progressToken` 中提供
进度标识。每个进度通知的 `params.message` 是 JSON 字符串，解析后即原有的
业务事件，如 `{"type":"content","data":"答案片段"}`、`plan`、`step_complete`
或 `report`。`params.progress` 单调递增。

最终 `CallToolResult.structuredContent` 包含上表中的对象，同时提供文本内容供
标准 MCP 客户端使用。业务异常和不完整的业务流返回 `isError: true`，浏览器将
其显示为请求失败；缺失最终 JSON-RPC 结果的网络断流也会报错。

快速模式与流式模式均调用 `chat`，区别仅在于网页是等待最终答案还是实时渲染
进度通知。AIOps 的最终报告只显示一次。

## HTTP 调用示例

先初始化：

```bash
curl -N http://localhost:9900/mcp/ \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"example","version":"1.0"}}}'

curl http://localhost:9900/mcp/ \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -H 'MCP-Protocol-Version: 2025-11-25' \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'
```

调用对话工具，持续读取进度通知和最终响应：

```bash
curl -N http://localhost:9900/mcp/ \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -H 'MCP-Protocol-Version: 2025-11-25' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"chat","arguments":{"question":"你好","session_id":"session-123"},"_meta":{"progressToken":"chat-2"}}}'
```

## 部署

启动方法不变。更新代码后重启 FastAPI 并刷新网页。前端使用同源地址，因此访问
非 9900 端口或通过代理访问时也不再向浏览器本机的 localhost 发请求。

默认允许 `localhost`、`127.0.0.1` 和 `[::1]` 主机，并检查浏览器 Origin。
通过域名或局域网地址部署时，在 `.env` 中设置允许的主机名（不带端口）：

```dotenv
MCP_ALLOWED_HOSTS=["localhost","127.0.0.1","[::1]","oncall.example.com"]
```

同源页面无需额外配置。若有受信任的跨域客户端，可显式设置：

```dotenv
MCP_ALLOWED_ORIGINS=["https://console.example.com"]
```

反向代理需要透传 Host、MCP 请求头，关闭 `/mcp/` 的响应缓冲，并为模型请求设置
足够的读取超时。TLS 在代理终止时，应正确配置 Uvicorn 的可信代理及转发头，
使应用获取的请求协议与浏览器 Origin 一致。

旧 `/api/chat`、`/api/chat_stream`、`/api/aiops` 和会话管理 REST 端点保留兼容，
已在 OpenAPI 中标为 deprecated。网页已不再使用它们。内部 CLS、Monitor MCP
服务继续使用原有的 Streamable HTTP 配置。

## 验证

测试使用模拟业务服务和真实本地 HTTP 连接，不调用外部模型或 Milvus。
需要项目依赖和 Node.js：

```powershell
.venv/Scripts/python.exe -m unittest discover -s tests -p test_mcp_transport.py -v
```

该命令同时运行官方 Python MCP 客户端互通测试及 JavaScript 客户端的真实 HTTP
测试，覆盖进度通知、最终结果、中文与 emoji 分片、会话隔离和清空、诊断、
业务错误、不完整的业务流、异常 Origin、非法 JSON 和 HTTP 错误。

前端解析器也可以单独测试（真实 HTTP 用例在未指定测试服务时跳过）：

```powershell
node --test tests/test_mcp_client.cjs
```
