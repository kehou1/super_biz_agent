"""SuperBizAgent Python 版本

基于 LangChain 的智能业务代理系统
"""

__version__ = "1.0.0"

from app.utils import logger  # noqa: F401


# 只要 import 路径经过 app，都会先执行 setup_logger()
