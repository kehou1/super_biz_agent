"""使用官方 MCP 客户端和真实 HTTP 连接验证传输，不调用外部模型。"""

import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import uvicorn

with patch.dict(os.environ, {"DEBUG": "false"}):
    from app.api.mcp import create_mcp_app


class FakeRagService:
    def __init__(self):
        self.history = {}
        self.closed = []

    async def query_stream(self, question, session_id):
        try:
            if question == "error":
                yield {"type": "error", "data": "模型调用失败"}
                return
            if question == "exception":
                raise RuntimeError("upstream unavailable")
            yield {"type": "content", "data": "你好，"}
            await asyncio.sleep(0.05)
            if question == "truncated":
                return
            yield {"type": "content", "data": '世界🌍\n{"ok": true}'}
            self.history.setdefault(session_id, []).extend([
                {"role": "user", "content": question},
                {"role": "assistant", "content": '你好，世界🌍\n{"ok": true}'},
            ])
            yield {"type": "complete"}
        finally:
            self.closed.append(session_id)

    def get_session_history(self, session_id):
        return self.history.get(session_id, [])

    def clear_session(self, session_id):
        self.history.pop(session_id, None)
        return True


class FakeAIOpsService:
    async def diagnose(self, session_id):
        if session_id == "error":
            yield {"type": "error", "message": "告警查询失败"}
            return
        if session_id == "truncated":
            return
        yield {"type": "plan", "message": "查询告警", "plan": ["查询告警"]}
        yield {"type": "report", "report": "# 系统正常"}
        yield {"type": "complete", "diagnosis": {"report": "# 系统正常"}}


class MCPTransportTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.rag = FakeRagService()
        rag_module = ModuleType("app.services.rag_agent_service")
        rag_module.rag_agent_service = cls.rag
        aiops_module = ModuleType("app.services.aiops_service")
        aiops_module.aiops_service = FakeAIOpsService()
        cls.service_patch = patch.dict(sys.modules, {
            rag_module.__name__: rag_module,
            aiops_module.__name__: aiops_module,
        })
        cls.service_patch.start()

        # 使用与主应用相同的挂载路径及 FastMCP 生命周期。
        from contextlib import asynccontextmanager

        mcp_app = create_mcp_app()

        @asynccontextmanager
        async def lifespan(app):
            async with mcp_app.lifespan(mcp_app):
                yield

        app = FastAPI(lifespan=lifespan)
        app.mount("/mcp", mcp_app)
        cls.socket = socket.socket()
        cls.socket.bind(("127.0.0.1", 0))
        cls.url = f"http://127.0.0.1:{cls.socket.getsockname()[1]}/mcp/"
        cls.server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        cls.thread = threading.Thread(
            target=cls.server.run, kwargs={"sockets": [cls.socket]}, daemon=True
        )
        cls.thread.start()
        deadline = time.monotonic() + 10
        while not cls.server.started and cls.thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        if not cls.server.started:
            cls.tearDownClass()
            raise RuntimeError("测试 HTTP 服务未启动")

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=10)
        cls.socket.close()
        cls.service_patch.stop()

    async def test_official_client_stream_history_and_clear(self):
        async with streamable_http_client(self.url) as (read, write, get_session_id):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                self.assertEqual(initialized.protocolVersion, "2025-11-25")
                self.assertIsNone(get_session_id())
                tools = await session.list_tools()
                self.assertEqual({tool.name for tool in tools.tools}, {
                    "chat", "diagnose", "get_session_history", "clear_session",
                })
                chat_tool = next(tool for tool in tools.tools if tool.name == "chat")
                self.assertNotIn("ctx", chat_tool.inputSchema["properties"])
                progress = []

                async def on_progress(value, total, message):
                    progress.append((value, json.loads(message)))

                result = await session.call_tool("chat", {
                    "question": "你好", "session_id": "sdk-chat",
                }, progress_callback=on_progress)
                self.assertFalse(result.isError)
                self.assertEqual(result.structuredContent["answer"], '你好，世界🌍\n{"ok": true}')
                self.assertEqual([value for value, _ in progress], [1, 2])
                self.assertEqual("".join(event["data"] for _, event in progress), result.structuredContent["answer"])
                history = await session.call_tool("get_session_history", {"session_id": "sdk-chat"})
                self.assertEqual(history.structuredContent["message_count"], 2)
                other = await session.call_tool("get_session_history", {"session_id": "other"})
                self.assertEqual(other.structuredContent["message_count"], 0)
                await session.call_tool("clear_session", {"session_id": "sdk-chat"})
                cleared = await session.call_tool("get_session_history", {"session_id": "sdk-chat"})
                self.assertEqual(cleared.structuredContent["message_count"], 0)
                self.assertIn("sdk-chat", self.rag.closed)

    async def test_errors_truncation_and_diagnosis(self):
        async with streamable_http_client(self.url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                for question in ("error", "exception", "truncated"):
                    result = await session.call_tool("chat", {"question": question, "session_id": question})
                    self.assertTrue(result.isError, question)
                    self.assertIn(question, self.rag.closed)
                for session_id in ("error", "truncated"):
                    result = await session.call_tool("diagnose", {"session_id": session_id})
                    self.assertTrue(result.isError)
                result = await session.call_tool("diagnose", {"session_id": "healthy"})
                self.assertEqual(result.structuredContent["diagnosis"]["report"], "# 系统正常")
                invalid = await session.call_tool("chat", {"question": "missing session"})
                self.assertTrue(invalid.isError)

    async def test_browser_client_over_real_http(self):
        root = Path(__file__).resolve().parents[1]
        result = await asyncio.to_thread(subprocess.run,
            ["node", "--test", "tests/test_mcp_client.cjs"],
            cwd=root, env={**os.environ, "MCP_TEST_URL": self.url},
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    async def test_invalid_origin_is_rejected(self):
        async with httpx.AsyncClient() as client:
            response = await client.post(self.url, headers={
                "Origin": "https://untrusted.example",
                "Accept": "application/json, text/event-stream",
            }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(response.status_code, 403)


class MainAppTests(unittest.TestCase):
    def test_main_mount_lifespan_static_and_legacy_routes(self):
        # 只替换外部业务依赖，实际导入主应用和 API 路由验证挂载与生命周期。
        modules = {}
        dependencies = {
            "app.services.rag_agent_service": {"rag_agent_service": FakeRagService()},
            "app.services.aiops_service": {"aiops_service": FakeAIOpsService()},
            "app.services.vector_index_service": {"vector_index_service": Mock()},
            "app.agent.mcp_client": {"format_exception_chain": str},
            "app.core.milvus_client": {"milvus_manager": Mock()},
        }
        for name, attrs in dependencies.items():
            module = ModuleType(name)
            module.__dict__.update(attrs)
            modules[name] = module
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {"DEBUG": "false"}):
            from app.main import app

            with patch("app.main.logger"), TestClient(app, base_url="http://localhost:9900") as client:
                headers = {
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-11-25",
                    "Origin": "http://localhost:9900",
                }
                response = client.post("/mcp/", headers=headers, json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/list",
                })
                self.assertEqual(response.status_code, 200)
                self.assertIn('"name":"chat"', response.text.replace(" ", ""))
                index = client.get("/")
                self.assertEqual(index.status_code, 200)
                self.assertLess(index.text.index("/static/mcp-client.js"), index.text.index("/static/app.js"))
                self.assertEqual(client.get("/static/mcp-client.js").status_code, 200)
                schema = client.get("/openapi.json").json()
                self.assertTrue(schema["paths"]["/api/chat_stream"]["post"]["deprecated"])
        manager = dependencies["app.core.milvus_client"]["milvus_manager"]
        manager.connect.assert_called_once()
        manager.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
