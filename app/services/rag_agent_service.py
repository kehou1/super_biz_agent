"""RAG Agent 服务 - 基于 LangGraph 的智能代理

使用 langchain_qwq 的 ChatQwen 原生集成，
支持真正的流式输出和更好的模型适配。
"""
# 异步初始化 MCP 工具和本地工具，构建系统提示词
# 支持流式输出、直接输出、获取/清空会话历史
# 历史超过阈值时调用 conversation_summary_service 压缩旧对话
# 全局单例 rag_agent_service

from datetime import datetime
from textwrap import dedent
from typing import Any, AsyncGenerator, Dict

from langchain.agents import create_agent
from langchain.agents.middleware import AgentState, InputAgentState, before_model
from langchain_core.messages import (
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.runtime import Runtime
from loguru import logger
from langchain_qwq import ChatQwen
from pydantic import SecretStr

from app.config import config
from app.tools import DEFAULT_LOCAL_AGENT_TOOLS
from app.agent.mcp_client import (
    get_mcp_client_with_retry,
    load_mcp_tools_safe,
    format_exception_chain,
    suggest_mcp_transport,
)
from app.services.conversation_summary_service import (
    SUMMARY_KEEP_TURNS,
    SUMMARY_TRIGGER_TURNS,
    conversation_summary_service,
    partition_messages_for_summary,
)


@before_model
async def summarize_messages_middleware(
    state: AgentState,
    runtime: Runtime,
) -> dict[str, Any] | None:
    """超过触发轮次时调用总结 Agent，用新摘要 + 最近若干轮原始对话替换历史。"""
    del runtime
    messages = list(state.get("messages") or [])
    partitioned = partition_messages_for_summary(
        messages,
        trigger_turns=SUMMARY_TRIGGER_TURNS,
        keep_turns=SUMMARY_KEEP_TURNS,
    )
    if partitioned is None:
        return None

    to_compress, to_keep, previous_summary = partitioned
    try:
        summary_text = await conversation_summary_service.summarize(
            messages_to_compress=to_compress,
            previous_summary=previous_summary,
        )
    except Exception as e:
        logger.error("总结 Agent 失败，本次跳过压缩: {}", e)
        return None

    if not summary_text.strip():
        logger.warning("总结 Agent 返回空摘要，跳过压缩")
        return None

    summary_message = conversation_summary_service.build_summary_message(summary_text)
    new_messages = [summary_message, *to_keep]

    logger.info(
        "对话已压缩: 原 {} 条 -> 摘要 + 最近 {} 轮原始对话（共 {} 条）",
        len(messages),
        SUMMARY_KEEP_TURNS,
        len(new_messages),
    )
    return {
        "messages": [
            RemoveMessage(id=REMOVE_ALL_MESSAGES),
            *new_messages,
        ]
    }


class RagAgentService:
    """RAG Agent 服务 - 使用 LangGraph + ChatQwen 原生集成"""

    def __init__(self, streaming: bool = True):
        """初始化 RAG Agent 服务

        Args:
            streaming: 是否启用流式输出，默认为 True
        """
        self.model_name = config.rag_model
        self.streaming = streaming
        self.system_prompt = self._build_system_prompt()

        self.model = ChatQwen(
            model=self.model_name,
            api_key=SecretStr(config.dashscope_api_key),
            temperature=0.7,
            streaming=streaming,
        )

        # 定义基础工具（与 AIOps Planner/Executor 使用同一套默认本地工具）
        self.tools = list(DEFAULT_LOCAL_AGENT_TOOLS)

        # MCP 客户端（延迟初始化，使用全局管理）
        self.mcp_tools: list = []

        # 创建内存检查点（用于会话管理）
        self.checkpointer = MemorySaver()

        # Agent 初始化（会在异步方法中完成）
        self.agent = None
        self._agent_initialized = False

        logger.info(
            f"RAG Agent 服务初始化完成 (ChatQwen), "
            f"model={self.model_name}, streaming={streaming}, "
            f"summary_trigger={SUMMARY_TRIGGER_TURNS}, keep={SUMMARY_KEEP_TURNS}"
        )

    async def _initialize_agent(self):
        """异步初始化 Agent（包括 MCP 工具）"""
        if self._agent_initialized:
            return

        for name, server in config.mcp_servers.items():
            hint = suggest_mcp_transport(
                str(server.get("url", "")),
                str(server.get("transport", "")),
            )
            if hint:
                logger.warning(f"MCP 配置 [{name}]: {hint}")

        mcp_client = await get_mcp_client_with_retry()
        mcp_tools, mcp_err = await load_mcp_tools_safe(mcp_client)
        if mcp_err:
            logger.warning(
                f"MCP 工具加载失败，将仅使用本地工具继续运行:\n{mcp_err}"
            )
            self.mcp_tools = []
        else:
            self.mcp_tools = mcp_tools
            logger.info(f"成功加载 {len(mcp_tools)} 个 MCP 工具")

        all_tools = self.tools + self.mcp_tools

        self.agent = create_agent(
            self.model,
            tools=all_tools,
            system_prompt=self.system_prompt,
            middleware=[summarize_messages_middleware],
            checkpointer=self.checkpointer,
        )

        self._agent_initialized = True

        if all_tools:
            tool_names = [
                tool.name if hasattr(tool, "name") else str(tool)
                for tool in all_tools
            ]
            logger.info(f"可用工具列表: {', '.join(tool_names)}")

    def _build_system_prompt(self) -> str:
        """
        构建系统提示词

        注意：LangChain 框架会自动将工具信息传递给 LLM，
        因此系统提示词中无需列举具体的工具列表。

        Returns:
            str: 系统提示词
        """
        return dedent("""
            你是一个专业的AI助手，能够使用多种工具来帮助用户解决问题。

            工作原则:
            1. 理解用户需求，选择合适的工具来完成任务
            2. 当需要获取实时信息或专业知识时，主动使用相关工具
            3. 基于工具返回的结果提供准确、专业的回答
            4. 如果工具无法提供足够信息，请诚实地告知用户
            5. 若消息中出现「【对话摘要】」，请将其视为更早对话的压缩上下文继续作答

            回答要求:
            - 保持友好、专业的语气
            - 回答简洁明了，重点突出
            - 基于事实，不编造信息
            - 如有不确定的地方，明确说明

            请根据用户的问题，灵活使用可用工具，提供高质量的帮助。
        """).strip()

    async def query(
        self,
        question: str,
        session_id: str,
    ) -> str:
        """
        非流式处理用户问题（一次性返回完整答案）

        Args:
            question: 用户问题
            session_id: 会话ID（作为 thread_id）

        Returns:
            str: 完整答案
        """
        try:
            await self._initialize_agent()

            logger.info(f"[会话 {session_id}] RAG Agent 收到查询（非流式）: {question}")

            # 系统提示由 create_agent(system_prompt=...) 注入，这里只追加用户消息
            agent_input: InputAgentState = {
                "messages": [HumanMessage(content=question)]
            }

            config_dict: RunnableConfig = {
                "configurable": {
                    "thread_id": session_id
                }
            }

            result = await self.agent.ainvoke(
                input=agent_input,
                config=config_dict,
            )

            messages_result = result.get("messages", [])
            if messages_result:
                last_message = messages_result[-1]
                answer = (
                    last_message.content
                    if hasattr(last_message, "content")
                    else str(last_message)
                )

                if hasattr(last_message, "tool_calls") and last_message.tool_calls:
                    tool_names = [
                        tc.get("name", "unknown") for tc in last_message.tool_calls
                    ]
                    logger.info(f"[会话 {session_id}] Agent 调用了工具: {tool_names}")

                logger.info(f"[会话 {session_id}] RAG Agent 查询完成（非流式）")
                return answer

            logger.warning(f"[会话 {session_id}] RAG Agent 返回结果为空")
            return ""

        except Exception as e:
            logger.error(
                f"[会话 {session_id}] RAG Agent 查询失败（非流式）: "
                f"{format_exception_chain(e)}"
            )
            raise

    async def query_stream(
        self,
        question: str,
        session_id: str,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        流式处理用户问题（逐步返回答案片段）

        Args:
            question: 用户问题
            session_id: 会话ID（作为 thread_id）

        Yields:
            Dict[str, Any]: 包含流式数据的字典
                - type: "content" | "tool_call" | "complete" | "error"
                - data: 具体内容
        """
        try:
            await self._initialize_agent()

            logger.info(f"[会话 {session_id}] RAG Agent 收到查询（流式）: {question}")

            agent_input: InputAgentState = {
                "messages": [HumanMessage(content=question)]
            }

            config_dict: RunnableConfig = {
                "configurable": {
                    "thread_id": session_id
                }
            }

            async for token, metadata in self.agent.astream(
                input=agent_input,
                config=config_dict,
                stream_mode="messages",
            ):
                node_name = (
                    metadata.get("langgraph_node", "unknown")
                    if isinstance(metadata, dict)
                    else "unknown"
                )
                message_type = type(token).__name__

                if message_type in ("AIMessage", "AIMessageChunk"):
                    content_blocks = getattr(token, "content_blocks", None)

                    if content_blocks and isinstance(content_blocks, list):
                        for block in content_blocks:
                            if isinstance(block, dict) and block.get("type") == "text":
                                text_content = block.get("text", "")
                                if text_content:
                                    yield {
                                        "type": "content",
                                        "data": text_content,
                                        "node": node_name,
                                    }

            logger.info(f"[会话 {session_id}] RAG Agent 查询完成（流式）")
            yield {"type": "complete"}

        except Exception as e:
            detail = format_exception_chain(e)
            logger.error(
                f"[会话 {session_id}] RAG Agent 查询失败（流式）: {detail}"
            )
            yield {"type": "error", "data": detail}

    def get_session_history(self, session_id: str) -> list:
        """
        获取会话历史（从 MemorySaver checkpointer 中读取）

        Args:
            session_id: 会话ID（即 thread_id）

        Returns:
            list: 消息历史列表 [{"role": "user|assistant", "content": "...", "timestamp": "..."}]
        """
        try:
            run_config: RunnableConfig = {
                "configurable": {"thread_id": session_id}
            }

            # MemorySaver.get() 已返回 Checkpoint dict（内部是 get_tuple().checkpoint）
            checkpoint_data = self.checkpointer.get(run_config)

            if not checkpoint_data:
                logger.info(f"获取会话历史: {session_id}, 消息数量: 0")
                return []

            messages = checkpoint_data.get("channel_values", {}).get("messages", [])

            history = []
            for msg in messages:
                if isinstance(msg, SystemMessage):
                    continue
                if isinstance(msg, ToolMessage):
                    continue
                if conversation_summary_service.is_summary_message(msg):
                    # 内部压缩上下文，不作为普通用户气泡返回给前端
                    continue

                role = "user" if isinstance(msg, HumanMessage) else "assistant"
                content = msg.content if hasattr(msg, "content") else str(msg)

                history.append({
                    "role": role,
                    "content": content,
                    "timestamp": datetime.now().isoformat(),
                })

            logger.info(f"获取会话历史: {session_id}, 消息数量: {len(history)}")
            return history

        except Exception as e:
            logger.error(f"获取会话历史失败: {session_id}, 错误: {e}")
            return []

    def clear_session(self, session_id: str) -> bool:
        """
        清空会话历史（从 MemorySaver checkpointer 中删除）

        Args:
            session_id: 会话ID（即 thread_id）

        Returns:
            bool: 是否成功
        """
        try:
            self.checkpointer.delete_thread(session_id)
            logger.info(f"已清除会话历史: {session_id}")
            return True
        except Exception as e:
            logger.error(f"清空会话历史失败: {session_id}, 错误: {e}")
            return False


# 全局单例 - 启用流式输出
rag_agent_service = RagAgentService(streaming=True)
