# SuperBizAgent：面向大模型应用 / Agent 岗位的学习路线

梳理日期：2026-10-13。针对你的基础：会 Python，了解 LangGraph 框架，理论知识较多。

学习目标是形成三种能力：跟踪真实请求、解释设计取舍、用实验验证改进。建议按下面的 10 次学习安排推进，每次约 1.5–2 小时；时间安排是建议，不代表你已经给出了面试日期。

## 1. 先给项目准确定位

这是一个基于 FastAPI 的大模型应用原型，有知识库问答和智能运维诊断两条主线。

- 知识库问答：模型通过工具调用选择检索知识、获取时间、查询告警或使用 MCP 工具。
- 运维诊断：LangGraph 编排 Planner → Executor → Replanner，依据工具结果生成 Markdown 报告。
- 文档入库：上传 Markdown / TXT，分块、Embedding、写入 Milvus。
- 交互：普通 HTTP 返回和 SSE 流式返回，浏览器使用原生 JavaScript。

适合展示：RAG 数据链路、Tool Calling、状态图编排、会话记忆、摘要压缩、MCP 接入、异步接口和异常处理。

当前代码没有展示模型训练、微调、真实生产规模、自动修复闭环或经过评测的效果提升。简历与面试介绍应以实际完成的工作为准。

## 2. 学习范围和真实技术栈

| 模块 | 真实职责 | 学习优先级 |
| --- | --- | --- |
| `app/main.py`、`app/config.py` | 入口、路由、生命周期、配置 | 高：先读懂启动 |
| `app/api/` | 请求模型、HTTP/SSE 返回 | 高 |
| `app/services/rag_agent_service.py` | `create_agent`、会话与流式输出 | 最高 |
| `app/tools/knowledge_tool.py` | 检索工具与证据格式化 | 最高 |
| 分块 / Embedding / 索引 / 存储服务 | RAG 入库链路 | 最高 |
| `app/services/aiops_service.py`、`app/agent/aiops/` | 显式状态图与三个节点 | 最高 |
| `app/services/conversation_summary_service.py` | 历史压缩与消息分组 | 高：很适合深入讲 |
| `app/agent/mcp_client.py`、`mcp_servers/` | 工具发现、协议适配、重试 | 高 |
| `app/tools/query_metrics_alerts.py` | 真实 Prometheus HTTP API 接入 | 中高 |
| `static/app.js` | SSE 消费、上传、浏览器历史 | 中：读交互协议即可 |
| `app/core/llm_factory.py` | ChatOpenAI 工厂，未见主链路引用 | 低 |
| `app/services/vector_search_service.py` | 直接 PyMilvus 检索，未见主链路引用 | 低 |
| `fuzhi/` | 平行副本，未见主应用引用 | 暂时跳过 |
| `logs/`、`uploads/`、`volumes/`、缓存与 egg-info | 运行数据和生成文件 | 按调试需要查看 |

主链路使用 `langchain_qwq.ChatQwen`，Embedding 使用 OpenAI SDK 的兼容接口。不要因为有 `llm_factory.py` 就认为对话主链路使用 `ChatOpenAI`。

锁文件中的主要版本：LangChain 1.2.10、LangGraph 1.0.8、langchain-milvus 0.3.3、PyMilvus 2.6.9、langchain-qwq 0.3.4、langchain-mcp-adapters 0.2.1、FastMCP 2.14.5。它们是锁定版本，本次没有确认虚拟环境中实际安装的版本。

`pyproject.toml` 指定 Python `>=3.11,<3.14`；README 的 Python 3.10+ 描述不准确。学习时以代码和锁文件为准。最新文档可能使用更高版本新增的 API，不应直接复制到本项目。

## 3. 三条链路必须能画出来

### 3.1 文档入库

```text
POST /api/upload
  → 校验文件名、扩展名、大小；保存到 uploads
  → VectorIndexService.index_single_file
  → 读取 UTF-8 文本；把来源路径规范化为绝对 POSIX 路径
  → 按 metadata["_source"] 删除旧文档
  → DocumentSplitterService.split_document
  → VectorStoreManager.add_documents
  → DashScopeEmbeddings.embed_documents
  → Milvus biz collection
```

Markdown 分块：一级/二级标题切分 → 递归字符切分 → 合并小块。默认大小 1600、重叠 100，长度用 `len` 计算，是字符数，不是 token 数。

元数据包含标题、`_source`、`_extension`、`_file_name`。向量固定 1024 维，collection 字段为 `id / vector / content / metadata`，索引为 `IVF_FLAT + L2`，创建参数 `nlist=128`。

必须能回答：为什么保留标题？为什么有 overlap？Embedding 模型或维度变更需要怎样迁移？文件重复上传怎样保持幂等？

注意：`vector_search_service.py` 中的 `nprobe=10` 属于另一条检索实现。活跃知识检索使用 `vector_store.as_retriever`，这里只显式设置了 `k=rag_top_k`；不能把另一文件的参数说成主链路已配置的参数。

### 3.2 知识库问答

```text
POST /api/chat 或 /api/chat_stream
  → ChatRequest：Id / Question
  → RagAgentService：延迟加载 MCP 工具并创建 Agent
  → session_id 映射为 configurable.thread_id
  → before_model：必要时压缩历史
  → 模型决定直接回答或调用工具
  → retrieve_knowledge：Retriever → 查询向量化 → Milvus 检索
  → 将标题、来源、片段格式化为工具内容
  → 模型根据工具结果继续生成答案
  → 普通返回 / SSE 内容片段
```

这属于模型自主选择检索的工具驱动问答；并非每个问题都固定先检索。问答 Agent 还注册了告警、时间和 MCP 工具。

`retrieve_knowledge` 使用 `content_and_artifact`：格式化文本给模型使用，原始 `Document` 列表作为 artifact。Planner 直接用普通参数调用该工具时，代码按返回 content 字符串处理。

当前没有看到检索相关度阈值、重排序、混合检索或稳定的引用校验。提示词要求“不要编造”不能替代这些机制与评测。

### 3.3 运维诊断

```mermaid
flowchart LR
    A[固定诊断任务] --> P[Planner：检索经验并生成计划]
    P --> E[Executor：执行 plan 的第一步]
    E --> R[Replanner：评估执行结果]
    R -->|continue 或 replan| E
    R -->|response 已生成| F[结束并返回报告]
```

`POST /api/aiops` 接收会话 ID，当前任务描述由 `diagnose()` 固定构造；它没有开放任意任务正文。底层 `execute()` 支持任务字符串。

Planner：检索经验文档，读取可用工具描述，利用 `with_structured_output(Plan)` 生成步骤。失败时退回三步通用计划。

Executor：取 `plan[0]`，绑定工具，调用模型；如果有 `tool_calls`，调用一次 `ToolNode`，再调用模型汇总。之后删除第一步，把 `(任务, 结果)` 追加到历史。异常也会消耗当前步骤，并写入失败记录。

Replanner：用 `Act` 决定 continue / replan / respond。重规划不能增加剩余步骤数；已执行至少 5 步时禁止 replan；总执行步数到 8 时硬性生成报告。提示词的“5 步结束”与代码的“8 步硬上限”要分开解释。

## 4. LangGraph 学习重点：把概念对应到这份代码

| 概念 | 代码中的体现 | 必须讲清楚 |
| --- | --- | --- |
| State | `PlanExecuteState` | `input / plan / past_steps / response` 各自是谁写的 |
| Reducer | `past_steps: Annotated[List[tuple], operator.add]` | 节点返回一个新记录，框架追加到旧列表 |
| 默认更新 | `plan`、`response` | 未定义 reducer 的字段按新的更新值覆盖 |
| 部分更新 | 节点返回 `{}` 或部分字段 | `{}` 保持原状态，不是清空状态 |
| 条件边 | `should_continue` | 有 response 则结束，有 plan 则继续 Executor |
| Checkpointer | 两条主线分别创建 MemorySaver | 保存执行状态，按 thread_id 区分线程 |
| 消息流 | 问答 `stream_mode="messages"` | 消费模型消息片段 |
| 更新流 | 诊断 `stream_mode="updates"` | 消费节点输出的部分更新，不是完整 state |
| 结构化输出 | `Plan / Act / Response` | 格式约束与语义正确性是两个问题 |

Reducer 与部分更新的语义参见 [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api)；两种流模式参见 [LangGraph Streaming](https://docs.langchain.com/oss/python/langgraph/streaming)。最新 Streaming 示例中的 `version="v2"` 等有版本要求，本项目锁定的是 1.0.8。

亲手用纸笔或日志走一个三步任务：

```text
Planner 后：plan=[A,B,C]，past_steps=[]
执行 A 后：plan=[B,C]，past_steps=[(A,结果A)]
Replanner continue：字段不变
执行 B 后：plan=[C]，past_steps=[(A,结果A),(B,结果B)]
Replanner respond：写入 response，图结束，C 可以不再执行
```

重点追问：为什么节点不能返回全部旧 `past_steps` 再附加新记录？因为 reducer 会再追加一次，导致历史重复。

## 5. 会话和摘要是很适合深入讲的部分

问答和诊断各有独立的 MemorySaver，同名 session_id 不会让这两套 checkpointer 自动共享历史。浏览器 localStorage 还保留一份 UI 历史；页面能显示历史，不代表后端模型仍有对应上下文。

MemorySaver 保存在进程 RAM 中，重启丢失；多 worker 也不自动共享同一份内存。持久化与 thread/store 区别参见 [LangGraph Persistence](https://docs.langchain.com/oss/python/langgraph/persistence)。

摘要流程：

1. 在 `before_model` 中统计 HumanMessage，排除已有摘要和系统消息。
2. 用户消息轮次超过 5 时触发，保留最近 4 轮原始消息；第 6 个用户输入进入模型前就可能触发。
3. 把更早消息与旧摘要交给独立的摘要模型，合并成新摘要。
4. 用 `RemoveMessage(REMOVE_ALL_MESSAGES)` 替换历史为“摘要 + 最近消息”。
5. 尝试避免把工具调用和对应 ToolMessage 切开；摘要失败或为空时跳过压缩。

面试需要解释：保留最近原文的原因、摘要损失如何评估、为什么按轮次不如按 token 预算精确、工具输出截断会丢什么信息。

压缩当前上下文并不等于清理所有历史 checkpoint；当前也没有 checkpoint 清理策略。

## 6. MCP 与真实数据的边界

MCP Client 是工具协议客户端，不是大模型。适配器发现外部工具，并转成 Agent 可调用的工具；模型选择工具与参数，应用通过适配器执行调用。

本地默认两个服务器：CLS 8003、Monitor 8004，使用 `streamable-http`，路径 `/mcp`。传输规范参见 [MCP Transports](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)。

外部 MCP 传输与前端 SSE 是不同层次：前者连接应用与工具服务，后者把应用输出发送给浏览器。

当前数据来源：

- `cls_server.py`：内存中的主题映射和生成的日志，没有真实腾讯云 CLS SDK 查询。
- `monitor_server.py`：只有 CPU、内存两项监控工具，数据按算法加随机数生成。文件头提到的磁盘、网络、工单等并未在当前文件中实现。
- `query_metrics_alerts.py`：通过 HTTP 请求配置中的 Prometheus `/api/v1/alerts`，属于真实外部查询实现；Docker Compose 并未部署 Prometheus。

告警工具按完整 labels 生成身份键，避免把不同实例的同名告警合并。这是可解释的工程细节：同名规则在不同实例上是不同告警。

MCP 工具执行遇到异常时最多尝试 3 次，失败间隔默认 1 秒、2 秒，最终返回 `isError=True`。这是 3 次总尝试，并非初次调用后再重试 3 次；当前也没有按错误类别或工具副作用划分重试策略。

问答 Agent 加载 MCP 工具失败时降级使用本地工具；但初始化成功后不会自动重新发现工具。Planner / Executor 则直接获取 MCP 工具，失败走各自异常分支，降级策略不一致。

## 7. 学习安排：10 次，每次有明确产出

| 次数 | 读哪些代码 | 动手任务 | 完成标准 |
| --- | --- | --- | --- |
| 1 | config → __init__ → main → api → models | 画启动和路由图，整理端口与依赖 | 能解释 import 时发生了什么、lifespan 做什么 |
| 2 | file → vector_index → splitter | 用一篇 Markdown 查看分块和 metadata | 能解释两阶段切分与合并逻辑 |
| 3 | embedding → store → Milvus → knowledge_tool | 跟踪一条文档和一次检索 | 能讲清文档向量与查询向量怎样衔接 |
| 4 | rag_agent_service → tools | 分别问闲聊问题与明确的知识库问题 | 能从日志确认是否检索，而不是凭答案猜 |
| 5 | query_stream → api/chat → 前端 sendStreamMessage | 记录 SSE 原始事件，比较普通与流式接口 | 分清内容片段、业务完成事件、连接关闭 |
| 6 | summary → history → clear_session | 同一 session 连续问至少 6 轮，再换 session | 验证摘要、隔离、清空和重启行为 |
| 7 | state → aiops_service → planner | 跟踪一个诊断计划并记录 state | 能解释 reducer、条件边和 checkpoint |
| 8 | executor → replanner → mcp_client | 设计工具失败、依赖调用、无告警场景 | 能指出失败怎样影响后续步骤 |
| 9 | 选一个下文的改进项目 | 先复现，再修改，保留前后对比 | 至少有一个可演示的个人贡献 |
| 10 | 补评测、整理讲述 | 再完成一个小改进；练 2 分钟介绍和追问 | 有图、实验记录、指标和可验证代码 |

每次记一页笔记：输入是什么 → 函数怎样调用 → 状态或数据怎样变 → 输出是什么 → 一个设计取舍 → 一个失败情况。

## 8. 优先做的两个改进项目

### 项目 A：让 Executor 正确处理依赖工具调用

源码确认的问题：Executor 只向模型提供当前步骤，没有已执行步骤结果；只执行一次 ToolNode。第一次工具执行后，第二次模型输出若仍有 tool_calls，当前代码不会继续执行。

用例：先查 service 对应的 topic_id，再拿 topic_id 查日志。当前 CLS 存在不同的查主题工具和日志工具，适合构造该用例。

建议实现：把必要的已执行证据放入 Executor 上下文；循环“模型 → 检查 tool_calls → ToolNode → 模型”，直到得到文本答案或达到工具轮数 / 时间预算；保留失败记录，避免把预算耗尽视作正常成功。

验证：用可控假模型和工具验证连续两轮调用、直接回答、工具异常、重复调用与上限退出。最后再跑真实模型检查集成行为。指标可以是任务成功率、工具轮数、总延迟；没有测量前不要写提升比例。

可讲述的取舍：一步内工具循环与整图重规划有什么区别？上下文给多少历史才够用？怎样避免重复调用？

### 项目 B：让文档上传结果准确表达索引状态

源码确认的问题：上传接口捕获索引异常后仍返回 success；重新索引会先删旧向量再生成新向量，失败时可能丢失旧知识；替换文件时甚至在验证新文件大小之前先删旧文件。

建议分两步：首先返回明确的上传 / 索引状态和错误，统一前后端大小与格式限制；然后设计文档版本或 staging 方案，先完成新版本写入并验证，再切换活跃版本、清理旧版本。不要把简单的“先新增再删旧”说成事务或原子切换。

验证：正常文件、空文件、超限文件、Embedding 失败、Milvus 写入失败、重复上传、同名并发上传。重点检查旧版本仍可用、响应真实、没有向量重复或部分版本混入检索。

可讲述的取舍：同步处理与后台任务有什么差别？文件和向量库怎样保持一致？任务重试怎样实现幂等？

## 9. 已发现的其他面试追问点

这些是源码分析与局部实验结论，除特别标注外，没有进行端到端验证。

| 现状 / 问题 | 证据与影响 | 可提出的改进 |
| --- | --- | --- |
| 分块合并没有检查合并后的总长度 | 用原方法隔离验证：1590 字符 + 200 字符 → 1792，超过 1600；保留第一个标题 metadata | 校验合并后大小与标题边界，检查 overlap 重复 |
| 诊断进度使用节点更新的长度 | `updates` 下 Executor 返回单条 past_steps；隔离实验得到 1/3、1/2、1/1，而非累计计数 | 明确记录累计计数；重规划后说明分母定义 |
| 同一诊断 thread 复用可能串入旧步骤 | 初始 `past_steps=[]` 与 add reducer 合并，不能清空旧值；局部验证 old + [] 仍是 old | 区分聊天 session 与单次 run_id，做同 ID 连续诊断回归 |
| 异步上传中直接做同步索引 | 文件写入、Embedding SDK、向量写入都是同步调用，直接在 async 路由执行 | 线程池或后台任务；用并发请求验证事件循环响应 |
| Replanner 决策只看每步结果前 300 字符 | 关键证据可能在后面，完整报告阶段才读取完整结果 | 将结果结构化，按证据字段选择摘要 |
| `Act.action` 是普通 str | 允许模型输出约定外的值，代码会进入继续分支 | 使用 Literal / Enum，并验证 action 与 new_steps 的一致性 |
| RAG 初次初始化没有异步锁 | 两个首次请求可能同时发现工具并创建 Agent | 用锁和第二次状态检查，做并发首次请求验证 |
| 维度不匹配自动删除 collection | Milvus connect 发现不同维度时 drop_collection | 显式迁移、版本化 collection，启动时报告不匹配 |
| 客户端与服务器上传约定不同 | 前端 50MB / 支持 .markdown，后端 10MB / 仅 md、txt | 共享约定并增加接口契约检查 |
| 文档中工具名称过时 | CPU 文档使用 `query_logs`，当前 CLS 暴露的是 `search_log` 等 | 更新知识文档，校验可用工具名，避免生成不可执行计划 |
| 流式接口文档比实际实现丰富 | 路由处理 tool_call、search_results，但当前问答服务只产生 content、complete、error；complete 未附带完整答案 | 明确事件契约并补工具事件或修正文档 |
| 没有真实效果评测与测试目录 | 配置了 pytest，但目录中没有 tests | 为核心状态行为建立测试，建立固定评测样本 |

其他工程边界：无鉴权与租户隔离、目录索引可接收服务器路径、health_check 只查看本地连接列表而不是远端探活、前端 API 基址固定 localhost、Markdown 渲染直接进入 innerHTML。这些可作为后续工程化话题，优先完成前述两项改进。

## 10. 效果评测怎么准备

建立一组小而固定的样本，例如 20–30 个知识库问题和 5–10 个诊断场景；这些是建议的样本规模，不是已有项目成果。

- 知识库：问题、预期证据片段、可接受答案、是否应该拒答。分别测检索命中与最终回答是否受证据支持。
- Agent：预期工具、依赖顺序、失败场景、停止条件。统计任务成功率、工具参数错误、超限或重复调用。
- 诊断：区分无告警、pending、firing、多个实例同名告警、工具不可用、证据不足。
- 性能：记录首个内容片段延迟、总耗时、模型调用次数、工具耗时、token 使用；区分步骤状态事件和首个答案内容。

对比实验一次只改变一个变量，如 chunk 大小、top_k、Executor 循环或上下文传递。先保留基线，再记录改动结果。L2 距离越小越近；IVF_FLAT 的 nlist / nprobe 权衡参见 [Milvus IVF_FLAT](https://milvus.io/docs/ivf-flat.md)，本项目的固定参数没有评测依据。

## 11. 必须准备的面试问题

1. 一次上传怎样变成模型可使用的知识？按入库、检索、生成三段回答。
2. 这个项目为什么叫 RAG Agent？模型可以选择是否调用检索工具，和固定 RAG pipeline 比较收益与风险。
3. 为什么用 LangGraph？结合状态更新、循环、条件边、checkpoint 和流程可观察性回答，避免只复述框架介绍。
4. plan 为什么覆盖而 past_steps 为什么追加？用一个两步示例说明 reducer。
5. Tool Calling 中模型与应用各自做什么？模型生成调用意图和参数，应用执行工具并把结果还给模型。
6. Executor 第二次输出工具调用怎么办？先准确说明当前局限，再讲自己的修复与测试。
7. 诊断怎样停止？区分剩余计划、生成 response、5 步禁止重规划与 8 步硬上限。
8. MCP 和直接调用 Python 函数有什么区别？结合外部工具发现、协议适配和传输边界解释。
9. 多轮会话如何保持上下文？thread_id、MemorySaver、摘要；说明重启和多 worker 的限制。
10. 摘要会丢失哪些信息？怎样验证目标、约束和工具证据保留？
11. SSE 和 LangGraph streaming 是什么关系？一个是 HTTP 传输，另一个是执行事件来源。
12. 上传显示成功，为什么知识库还是回答不了？从索引状态、分块、向量、检索、模型是否调用工具依次定位。
13. 如何判断 RAG 效果提升？先测证据检索，再测答案支持度与拒答，不凭几次演示下结论。
14. 工具失败如何降级？说明不同节点的当前策略与计划中的统一策略。
15. 你做了哪些改进？每项按“问题 → 复现 → 修改 → 验证 → 取舍”回答。

## 12. 介绍项目的模板

按自己的实际参与情况调整，不把阅读代码说成独立开发。

> 我学习并扩展了一个面向知识库问答和运维诊断的大模型应用。系统用 FastAPI 提供普通和流式接口，用 Milvus 存储文档向量；问答 Agent 通过工具调用检索知识、查询告警和访问 MCP 工具。运维部分用 LangGraph 实现规划、执行和重规划，根据工具证据生成报告。我的工作主要是【实际完成的修改】，针对【复现的问题】做了【实现】，通过【测试或评测】验证了【可测量的结果】。当前本地日志和监控服务主要是模拟数据，因此我把它定位为可验证的应用原型。

先能讲清以上链路和一个完整改进，再增加第二个改进与评测数据。不要用尚未实现的能力或没有测量的百分比填充简历。

## 13. 当前环境与本次验证范围

- 当前系统 Python 命令返回 3.12.7。
- 项目 `.venv/pyvenv.cfg` 指向 `D:\tools\python\python.exe`，调用该虚拟环境失败。开始运行学习前，需要在本机重建可用环境；本次未安装依赖、启动服务或修改该环境。
- 可以先使用另一个学习环境目录，例如 `python -m venv .venv-study`，再使用其 Python 安装项目；这是备选学习办法，安装并不会自动遵循 uv.lock。需要复现锁定依赖时应使用与 uv.lock 配套的同步方式，并确认解释器可用。
- 本次用系统 Python 对 app 和 mcp_servers 共 41 个 Python 文件做了 AST 语法解析，通过；这不代表依赖导入或服务集成通过。
- 本次隔离运行原文件中的分块合并与进度格式化方法，复现了大小超限和进度计数问题；不涉及外部 API。
- 没有运行 LLM、Milvus、MCP 或 Prometheus 的端到端请求，没有测性能或生成准确率。
- README 中健康检查写 `/api/health`，实际注册为 `/health`。README 的 `DASHSCOPE_API_BASE` 当前没有对应 Settings 字段，Embedding 基址写在代码中，不能假设该环境变量生效。

明天或下一次学习的第一步：画出 main → chat API → RagAgentService → retrieve_knowledge → Milvus 这条链，再用一个明确要求“依据知识库回答”的问题验证实际工具调用。
