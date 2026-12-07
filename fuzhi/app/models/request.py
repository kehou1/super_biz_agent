"""请求数据模型
定义 API 请求的 Pydantic 模型
"""
# 规定客户端请求 FastAPI 接口时，需要提交什么数据，以什么格式提交。
from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    """对话请求"""

    id: str = Field(..., description="会话 ID", alias="Id")
    question: str = Field(..., description="用户问题", alias="Question")

    class Config:#Pydantic自动读取配置
        populate_by_name = True#启用别名功能
        json_schema_extra = {
            "example": {
                "Id": "session-123",
                "Question": "什么是向量数据库？"
            }
        }


class ClearRequest(BaseModel):
    """清空会话请求"""

    session_id: str = Field(..., description="会话 ID", alias="sessionId")

    class Config:
        populate_by_name = True
