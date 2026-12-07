# SuperBizAgent

**面向企业知识库问答和故障排查的 AI Agent。**

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Web%20API-009688)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-Agent%20Workflow-1C3C3C)](https://www.langchain.com/langgraph)
[![License MIT](https://img.shields.io/badge/License-MIT-blue)](#许可证)

SuperBizAgent 在同一个 Web 界面提供两类能力。日常问答时，从 Milvus 检索运维知识库，为多轮对话提供上下文。排查故障时，通过 MCP 查询日志和监控数据，根据查询结果动态调整排查步骤，并生成诊断报告。

## 核心功能

| 功能 | 实现 |
| --- | --- |
| 知识库问答 | 上传文档后自动分块、生成向量并写入 Milvus。回答问题时检索相关文档片段，支持多轮对话。 |
| AIOps 故障诊断 | 使用 LangGraph 编排 Plan–Execute–Replan 流程，查询日志和监控数据，流式展示排查过程并生成包含根因分析和处理建议的报告。 |
| Web 对话 | 支持快速问答、流式对话和智能诊断。可按会话查看历史或清空记录。 |
| MCP 集成 | Web 端通过 Streamable HTTP 调用应用工具。诊断 Agent 通过 MCP 客户端调用日志查询和监控数据服务。 |

## 快速开始

在 GitHub 克隆本仓库后，进入包含 `pyproject.toml` 和 `vector-database.yml` 的项目根目录。

运行需要 **Python 3.10+**、**Docker 和 Docker Compose**，以及一个 [阿里云百炼 DashScope API Key](https://bailian.console.aliyun.com/)。

### 1. 配置环境变量

在项目根目录创建 `.env`，填入 API Key。以下示例使用中国内地 DashScope 接口，使用其他区域时请填写与 API Key 匹配的地址。

```dotenv
DASHSCOPE_API_KEY=your-api-key
DASHSCOPE_API_BASE=https://dashscope.aliyuncs.com/compatible-mode/v1
DASHSCOPE_MODEL=qwen-max

MILVUS_HOST=localhost
MILVUS_PORT=19530

RAG_TOP_K=3
CHUNK_MAX_SIZE=1600
CHUNK_OVERLAP=100
```

### 2. 启动服务

**Windows（PowerShell）**

启动 Docker Desktop 后，在项目根目录运行启动脚本。

```powershell
.\start-windows.bat
```

**Linux / macOS**

启动 Docker 后，在项目根目录初始化服务。初始化会启动依赖和应用服务，并导入示例文档。

```bash
make init
```

### 3. 打开页面

| 入口 | 地址 |
| --- | --- |
| Web 界面 | [http://localhost:9900](http://localhost:9900) |
| FastAPI 接口文档 | [http://localhost:9900/docs](http://localhost:9900/docs) |
| 健康检查 | [http://localhost:9900/api/health](http://localhost:9900/api/health) |

要体验知识库问答，可从 `aiops-docs/` 选择一篇 Markdown 文档，使用 `/api/upload` 上传，再在网页中询问文档里的内容。

```bash
curl -f -F "file=@/path/to/document.md" http://localhost:9900/api/upload
```

在 Windows PowerShell 中可使用 `curl.exe` 执行同一命令。要体验故障诊断，在网页中选择「智能运维与诊断工具」。

停止服务时，Windows 执行 `.\stop-windows.bat`，Linux / macOS 执行 `make stop`。

## AIOps 诊断流程

```mermaid
flowchart TD
    P["Planner 制定诊断计划"] --> E["Executor 调用日志和监控工具"]
    E --> R["Replanner 评估当前结果"]
    R -->|继续或调整计划| E
    R -->|结束排查| S["生成诊断报告"]
```

Planner 将问题拆成可执行的排查步骤。Executor 查询日志或监控指标，Replanner 根据返回结果决定继续执行、调整后续步骤，或结束排查。Web 页面以流式方式展示过程，最终返回根因分析和运维建议。

## API 与 MCP

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `POST` | `/mcp/` | Web 端主入口，支持快速问答、流式对话、故障诊断、历史查询和清空会话 |
| `POST` | `/api/upload` | 上传文档并建立向量索引 |
| `GET` | `/api/health` | 检查服务状态 |
| `POST` | `/api/chat` | 兼容接口，一次性返回对话结果 |
| `POST` | `/api/chat_stream` | 兼容接口，通过 SSE 返回对话内容 |
| `POST` | `/api/aiops` | 兼容接口，通过 SSE 返回诊断过程 |

`/mcp/` 使用 **MCP Streamable HTTP**，项目协议版本为 `2025-11-25`。网页通过 `tools/call` 发起调用，通过 `notifications/progress` 接收增量内容，并从 `tools/call` 的响应读取最终结果。业务 `session_id` 用于关联多轮对话，独立于 MCP 传输会话。

Streamable HTTP 的单次 POST 响应可以使用 SSE 编码。调用示例、部署配置与测试方法见 [MCP Streamable HTTP 接入文档](docs/mcp-streamable-http.md)。

## 技术栈与代码结构

| 路径 | 职责 |
| --- | --- |
| `app/api/` | FastAPI 路由，包括对话、故障诊断、文件上传和健康检查 |
| `app/services/` | LangChain / LangGraph 对话与诊断服务，以及文档分块、向量化、索引和检索 |
| `app/agent/` | MCP 客户端和 Planner、Executor、Replanner 实现 |
| `app/core/` | DashScope 模型工厂和 Milvus 客户端 |
| `app/tools/` | 知识库检索和时间工具 |
| `static/` | Web 页面、样式及对话逻辑 |
| `mcp_servers/` | CLS 日志查询和 Monitor 监控数据服务 |
| `aiops-docs/` | 示例运维知识库文档 |

## 本地开发

### 手动启动（Windows）

在项目根目录执行以下命令，创建虚拟环境、安装项目依赖并启动 Milvus。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
docker compose -f vector-database.yml up -d
```

Milvus 启动后，在三个 PowerShell 窗口中分别进入项目根目录，各执行一条命令。

```powershell
.\.venv\Scripts\python.exe mcp_servers/cls_server.py
.\.venv\Scripts\python.exe mcp_servers/monitor_server.py
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 9900
```

### 常用命令（Linux / macOS）

| 命令 | 用途 |
| --- | --- |
| `make start` / `make stop` / `make restart` | 启动、停止或重启服务 |
| `make install-dev` / `make sync` | 安装开发依赖或同步依赖 |
| `make up` / `make down` | 启动或停止 Docker Compose 服务 |
| `make format` / `make lint` | 格式化代码或执行代码检查 |

### 常见问题

- **DashScope 鉴权失败**。检查 `.env` 中的 `DASHSCOPE_API_KEY`，确认 `DASHSCOPE_API_BASE` 与密钥区域匹配。
- **Milvus 连接失败**。运行 `docker compose -f vector-database.yml ps` 检查容器状态，再确认 `MILVUS_HOST` 和 `MILVUS_PORT`。
- **服务无法启动**。检查主服务日志 `logs/app_YYYY-MM-DD.log`。如果端口被占用，检查 FastAPI 的 `9900`、CLS 的 `8003` 和 Monitor 的 `8004`。Windows 可用 `netstat -ano | findstr :9900` 查看占用进程。

## 许可证

MIT License。作者 chief。
