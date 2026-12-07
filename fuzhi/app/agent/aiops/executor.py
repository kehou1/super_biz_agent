"""
Executor 节点：执行单个步骤
"""
#根据 LLM 的决策，执行工具调用，返回执行结果。失败则返回错误信息
#单次调用 = 一步

from textwrap import dedent
from typing import Dict, Any
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_qwq import ChatQwen
from langgraph.prebuilt import ToolNode
from loguru import logger
from pydantic import SecretStr

from app.config import config
from app.tools import DEFAULT_LOCAL_AGENT_TOOLS
from app.agent.mcp_client import get_mcp_client_with_retry
from .state import PlanExecuteState


async def executor(state: PlanExecuteState) -> Dict[str, Any]:
    """
    执行节点：执行计划中的下一个步骤
    
    使用 LangGraph 的 ToolNode 自动处理工具调用
    """
    plan = state.get("plan", [])

    # 如果计划为空，不执行
    if not plan:
        return {}
    # 取出第一个步骤
    task = plan[0]

    try:
        # 获取本地工具
        local_tools = list(DEFAULT_LOCAL_AGENT_TOOLS)
        # 获取 MCP 工具
        mcp_client = await get_mcp_client_with_retry()
        #客户端实行get tools方法，获取所有工具包含名称、说明和可调用逻辑
        mcp_tools = await mcp_client.get_tools()
        
        # 合并所有工具
        all_tools = local_tools + mcp_tools
        # 创建 LLM（绑定工具）
        llm = ChatQwen(
            model=config.rag_model,
            api_key=SecretStr(config.dashscope_api_key),
            temperature=0
        )
         #把每个工具转成模型能理解的 工具 schema.
         # 模型在回复时可以输出结构化的 tool_calls
        llm_with_tools = llm.bind_tools(all_tools)
       

        # 创建工具节点（自动执行工具调用）
        tool_node = ToolNode(all_tools)

        # 构建消息（只包含当前步骤，避免原始任务干扰）
        messages = [
            SystemMessage(content=dedent("""
                你是一个能力强大的助手，负责执行具体的任务步骤。

                你可以使用各种工具来完成任务。对于每个步骤：
                1. 理解步骤的目标
                2. 选择合适的工具，如果已经指定了工具，则使用指定的工具
                3. 调用工具获取信息
                4. 返回执行结果

                注意：
                - 如果工具调用失败，请说明失败原因
                - 不要编造数据，只返回实际获取的信息
                - 执行结果要清晰、准确
                - 专注于当前步骤，不要考虑其他任务
            """)),
            HumanMessage(content=f"请执行以下任务: {task}")
        ]

        # 第一步：LLM 决定是否调用工具
        llm_response = await llm_with_tools.ainvoke(messages)

        # 第二步：如果有工具调用，执行工具
        if hasattr(llm_response, "tool_calls") and llm_response.tool_calls:
            
            # 使用 ToolNode 自动执行工具
            messages.append(llm_response)
            #生成tool message ,真正执行工具。
            tool_messages = await tool_node.ainvoke({"messages": messages})
            
            # 第三步：将工具结果返回给 LLM 生成最终答案
            # 合并 tool message 和 LLM 的原始回复
            messages.extend(tool_messages["messages"])
            final_response = await llm_with_tools.ainvoke(messages)
            result = final_response.content if hasattr(final_response, 'content') else str(final_response)
        else:
            # 没有工具调用，直接使用 LLM 的输出
            result = llm_response.content if hasattr(llm_response, 'content') else str(llm_response)


        # 返回更新：移除已执行的步骤，添加执行历史
        return {
            "plan": plan[1:],  # 移除第一个步骤
            "past_steps": [(task, result)],  # 使用 operator.add 追加
        }

    except Exception as e:
        return {
            "plan": plan[1:],
            "past_steps": [(task, f"执行失败: {str(e)}")],
        }
