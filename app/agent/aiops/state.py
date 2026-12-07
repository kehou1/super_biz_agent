"""
通用 Plan-Execute-Replan 状态定义
基于 LangGraph 官方教程实现
"""
#State的类型约束/结构定义
#大语言模型输出之后，根据planner，replanner、executor这三个写入plan past-steps和response
#Input是默认用户输入
from typing import List, TypedDict, Annotated
import operator


class PlanExecuteState(TypedDict):
    """Plan-Execute-Replan 类型约束/结构定义"""
    
    # 用户输入（任务描述）
    input: str
    
    # 剩余执行计划（步骤列表）
    #planner 首次生成；replanner 可改；executor 每步后去掉已做的 plan[0]
    plan: List[str]
    
    # 已执行的步骤历史
    # 使用 operator.add 实现追加式更新（而非覆盖）
    #executor 追加 (步骤, 结果)
    past_steps: Annotated[List[tuple], operator.add]
    
    # 最终响应/报告
    #replanner 认为可以结束时写入最终回复
    response: str
