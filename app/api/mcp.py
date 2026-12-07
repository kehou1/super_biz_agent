"""通过 MCP Streamable HTTP 提供对话和运维诊断。

增量事件编码在 notifications/progress 的 message 中，最终结果通过
tools/call 返回。业务 session_id 独立于 MCP 传输会话。
"""

import json
from contextlib import aclosing

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from starlette.datastructures import Headers
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response

from app.config import config

mcp_server = FastMCP("SuperBizAgent")


class MCPOriginMiddleware:
    """按 MCP 规范检查 Origin，允许同源网页及显式配置的来源。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            same_origin = f"{scope['scheme']}://{headers.get('host', '')}"
            if origin and origin != same_origin and origin not in config.mcp_allowed_origins:
                await Response("Forbidden Origin", status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


@mcp_server.tool
async def chat(question: str, session_id: str, ctx: Context) -> dict:
    """基于知识库回答问题，通过进度通知实时返回答案片段。"""
    from app.services.rag_agent_service import rag_agent_service

    answer = ""
    async with aclosing(
        rag_agent_service.query_stream(question, session_id=session_id)
    ) as events:
        progress = 0
        async for event in events:
            event_type = event.get("type")
            if event_type == "error":
                raise ToolError(str(event.get("data") or "对话失败"))
            if event_type == "complete":
                return {"answer": answer}
            if event_type == "content":
                answer += event.get("data") or ""
            progress += 1
            await ctx.report_progress(
                progress=progress, message=json.dumps(event, ensure_ascii=False)
            )
    raise ToolError("对话流提前结束，未收到完成事件")


@mcp_server.tool
async def diagnose(session_id: str, ctx: Context) -> dict:
    """诊断当前系统告警，通过进度通知实时返回计划和诊断过程。"""
    from app.services.aiops_service import aiops_service

    async with aclosing(aiops_service.diagnose(session_id=session_id)) as events:
        progress = 0
        async for event in events:
            event_type = event.get("type")
            if event_type == "error":
                raise ToolError(str(event.get("message") or event.get("data") or "诊断失败"))
            if event_type == "complete":
                return event
            progress += 1
            await ctx.report_progress(
                progress=progress, message=json.dumps(event, ensure_ascii=False)
            )
    raise ToolError("诊断流提前结束，未收到完成事件")


@mcp_server.tool
async def get_session_history(session_id: str) -> dict:
    """读取指定业务会话的对话历史。"""
    from app.services.rag_agent_service import rag_agent_service

    history = rag_agent_service.get_session_history(session_id)
    return {"session_id": session_id, "message_count": len(history), "history": history}


@mcp_server.tool
async def clear_session(session_id: str) -> dict:
    """清空指定业务会话的对话历史。"""
    from app.services.rag_agent_service import rag_agent_service

    if not rag_agent_service.clear_session(session_id):
        raise ToolError("清空会话失败")
    return {"status": "success", "message": "会话已清空"}


# 采用无状态传输，各请求共享业务会话 ID，不依赖长驻的 GET/SSE 连接。
# FastMCP 负责 JSON-RPC、协议协商和每次 POST 的流式响应。
def create_mcp_app():
    """每个应用实例使用独立的 Streamable HTTP 会话管理器。"""
    return mcp_server.http_app(
        path="/", transport="streamable-http", stateless_http=True, json_response=False,
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=config.mcp_allowed_hosts),
            Middleware(MCPOriginMiddleware),
        ],
    )


mcp_app = create_mcp_app()
