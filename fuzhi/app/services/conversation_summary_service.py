"""对话总结 Agent

输入：历史对话（及可选的旧总结）
输出：大模型生成的新总结文本

由 RAG Agent 在 before_model 中调用：当用户轮次超过阈值时，
把旧总结 + 需压缩的历史合并成新总结，并保留最近若干轮原始对话。
"""

from textwrap import dedent
from typing import Sequence

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_qwq import ChatQwen
from loguru import logger
from pydantic import SecretStr

from app.config import config

# 写入 checkpoint 的摘要消息前缀 / 标记，便于识别与合并
SUMMARY_PREFIX = "【对话摘要】"
SUMMARY_SOURCE = "conversation_summary"

# 超过该用户轮次时触发总结；总结后保留最近该轮次的原始对话
SUMMARY_TRIGGER_TURNS = 5
SUMMARY_KEEP_TURNS = 4


class ConversationSummaryService:
    """总结对话 Agent：只负责把历史压成摘要文本。"""

    def __init__(self) -> None:
        self.model = ChatQwen(
            model=config.rag_model,
            api_key=SecretStr(config.dashscope_api_key),
            temperature=0.2,
            streaming=False,
        )
        self.system_prompt = dedent("""
            你是一个对话摘要助手。请将给定的历史对话压缩成简洁、完整的中文摘要，
            供后续多轮对话继续使用。

            要求：
            1. 保留用户目标、已确认的事实、关键约束与未解决问题
            2. 保留已调用工具得出的重要结论（不要逐条复述工具原始输出）
            3. 若提供了「已有摘要」，请与新对话合并成一份连贯的新摘要，不要简单拼接
            4. 不要编造对话中未出现的信息
            5. 直接输出摘要正文，不要加开场白或标题装饰
        """).strip()
        logger.info("ConversationSummaryService 初始化完成")

    @staticmethod
    def is_summary_message(message: BaseMessage) -> bool:
        """判断是否为总结 Agent 写入的摘要消息。"""
        if message.additional_kwargs.get("lc_source") == SUMMARY_SOURCE:
            return True
        content = message.content
        if isinstance(content, str):
            return content.startswith(SUMMARY_PREFIX)
        return False

    @staticmethod
    def extract_summary_text(message: BaseMessage) -> str:
        """从摘要消息中取出纯文本（去掉前缀）。"""
        content = message.content
        text = content if isinstance(content, str) else str(content)
        if text.startswith(SUMMARY_PREFIX):
            return text[len(SUMMARY_PREFIX) :].lstrip("\n")
        return text

    @staticmethod
    def build_summary_message(summary: str) -> HumanMessage:
        """把摘要文本包装成可写入 checkpoint 的消息。"""
        body = summary.strip()
        return HumanMessage(
            content=f"{SUMMARY_PREFIX}\n{body}",
            additional_kwargs={"lc_source": SUMMARY_SOURCE},
        )

    @staticmethod
    def _format_message_line(message: BaseMessage) -> str:
        if isinstance(message, HumanMessage):
            role = "用户"
        elif isinstance(message, AIMessage):
            role = "助手"
        elif isinstance(message, ToolMessage):
            role = f"工具({getattr(message, 'name', '') or 'unknown'})"
        elif isinstance(message, SystemMessage):
            role = "系统"
        else:
            role = type(message).__name__

        content = message.content
        if not isinstance(content, str):
            content = str(content)

        if isinstance(message, AIMessage) and getattr(message, "tool_calls", None):
            tool_names = [
                tc.get("name", "unknown") for tc in message.tool_calls if isinstance(tc, dict)
            ]
            if tool_names:
                content = (content or "").strip()
                suffix = f"[调用工具: {', '.join(tool_names)}]"
                content = f"{content} {suffix}".strip() if content else suffix

        content = content.strip()
        if len(content) > 2000:
            content = content[:2000] + "…(截断)"
        return f"{role}: {content}"

    def format_history(self, messages: Sequence[BaseMessage]) -> str:
        """把消息列表格式化为总结模型可读的纯文本。"""
        lines = [self._format_message_line(m) for m in messages]
        return "\n".join(lines)

    async def summarize(
        self,
        messages_to_compress: Sequence[BaseMessage],
        previous_summary: str | None = None,
    ) -> str:
        """
        调用大模型生成新总结。

        Args:
            messages_to_compress: 需要压缩的历史对话（不含将保留的最近轮次）
            previous_summary: 已有摘要文本（可为空）

        Returns:
            新的摘要正文
        """
        if not messages_to_compress and not previous_summary:
            return ""

        history_text = self.format_history(messages_to_compress)
        if previous_summary:
            user_content = dedent(f"""
                ## 已有摘要
                {previous_summary}

                ## 需要合并进摘要的新对话
                {history_text or "(无额外对话)"}

                请输出合并后的完整新摘要。
            """).strip()
        else:
            user_content = dedent(f"""
                ## 需要压缩的历史对话
                {history_text}

                请输出摘要。
            """).strip()

        logger.info(
            "总结 Agent 开始生成摘要: 待压缩消息 {} 条, 是否有旧摘要={}",
            len(messages_to_compress),
            bool(previous_summary),
        )

        result = await self.model.ainvoke(
            [
                SystemMessage(content=self.system_prompt),
                HumanMessage(content=user_content),
            ]
        )
        summary = result.content if hasattr(result, "content") else str(result)
        if not isinstance(summary, str):
            summary = str(summary)

        summary = summary.strip()
        logger.info("总结 Agent 完成，摘要长度={} 字符", len(summary))
        return summary


def _find_safe_cutoff(messages: Sequence[BaseMessage], cutoff: int) -> int:
    """避免从 ToolMessage 中间切开，保证 tool_calls 与 ToolMessage 成对。"""
    if cutoff <= 0 or cutoff >= len(messages):
        return max(0, min(cutoff, len(messages)))
    if not isinstance(messages[cutoff], ToolMessage):
        return cutoff

    tool_call_ids: set[str] = set()
    idx = cutoff
    while idx < len(messages) and isinstance(messages[idx], ToolMessage):
        tool_id = getattr(messages[idx], "tool_call_id", None)
        if tool_id:
            tool_call_ids.add(tool_id)
        idx += 1

    for i in range(cutoff - 1, -1, -1):
        msg = messages[i]
        if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
            ai_ids = {tc.get("id") for tc in msg.tool_calls if tc.get("id")}
            if tool_call_ids & ai_ids:
                return i
    return idx


def partition_messages_for_summary(
    messages: Sequence[BaseMessage],
    trigger_turns: int = SUMMARY_TRIGGER_TURNS,
    keep_turns: int = SUMMARY_KEEP_TURNS,
) -> tuple[list[BaseMessage], list[BaseMessage], str | None] | None:
    """
    按轮次切分消息。

    Returns:
        None — 未超过触发阈值，无需总结
        (to_compress, to_keep, previous_summary) — 需要总结时的三段信息
    """
    previous_summary: str | None = None
    conversation: list[BaseMessage] = []

    for msg in messages:
        if ConversationSummaryService.is_summary_message(msg):
            previous_summary = ConversationSummaryService.extract_summary_text(msg)
            continue
        if isinstance(msg, SystemMessage):
            # Agent 系统提示由 create_agent(system_prompt=...) 注入，不参与轮次统计
            continue
        conversation.append(msg)

    human_indices = [
        i for i, m in enumerate(conversation) if isinstance(m, HumanMessage)
    ]

    if len(human_indices) <= trigger_turns:
        return None

    start = human_indices[-keep_turns]
    start = _find_safe_cutoff(conversation, start)
    to_compress = conversation[:start]
    to_keep = conversation[start:]

    if not to_compress and previous_summary is None:
        return None

    return to_compress, to_keep, previous_summary


# 全局单例
conversation_summary_service = ConversationSummaryService()
