# Agent 框架复用审计（2026-11-03）

> 后续修复：结构化输出、上下文管理和 LangMem 接入已实施；以下表格记录修复前审计状态。当前行为及验证见 [agent-runtime-integration.md](agent-runtime-integration.md)。

## 结论与证据范围

当前项目并非从零手写 Agent：已使用 LangGraph StateGraph/checkpointer/interrupt/stream、LangChain 工具与模型接口、DeepAgents 分析循环、Chroma 检索、SQLGlot 解析、Pydantic 数据模型、FastAPI/Vue、pandas/numpy/scipy。

主要问题是通用能力边界没有统一：主 Agent 自写工具分发循环，分析 Agent 用 DeepAgents；模型输出一部分手工 JSON 校验，一部分 Pydantic；会话截断用固定消息数，记忆另写关键词召回；预算、业务证据、运行恢复分散耦合。

本次静态审计核对 mini 全部模块职责、frontend/src、requirements、tests 与 CI 入口，重点阅读执行链。未修改业务代码，未运行真实模型/数据库/容器验收。官方文档可证明框架有对应能力，不能证明它直接满足项目业务语义或已兼容当前所有组合。

本地运行时检查：langchain 1.3.14、deepagents 0.6.7、langgraph 1.2.9；LangMem、langchain-community、SQLAlchemy 未安装。当前 LangChain 可导入 create_agent、SummarizationMiddleware、ModelCallLimitMiddleware、ToolCallLimitMiddleware、ModelRetryMiddleware、ToolRetryMiddleware、HumanInTheLoopMiddleware；ChatDeepSeek 有 with_structured_output。这里只验证接口存在，未发送模型请求。

## 按层核对

| 层 | 当前实现/源码 | 框架复用机会 | 判断 |
|---|---|---|---|
| 模型初始化 | runtime/resources.py 固定 ChatDeepSeek、手动配置校验 | init_chat_model；Pydantic Settings | 模型固定可以是产品约束；配置类型/来源校验应统一，不必为多模型提前扩展 |
| 主 Agent 循环 | agents/main_graph.py 手工 bind_tools、分发、构造 ToolMessage、记忆回环 | create_agent / ToolNode | 通用协议层可收敛；保留数据库与分析的受控路由和可信身份注入；不是整张图无价值 |
| 分析 Agent | analysis/agent.py 使用 create_deep_agent | 已复用 DeepAgents | 不应再重写循环；工具白名单、禁用默认 shell/文件属于项目约束 |
| 任务委派 | analysis/delegation.py + main_graph.py 手动桥接 | DeepAgents subagents / CompiledSubAgent | 可减少编排胶水，但 run ID、独立证据、取消、部分报告和嵌套 interrupt 必须保留验证 |
| 结构化输出 | query/schema_linking.py _model_json；sql_quality.py 手动字段验证 | with_structured_output + Pydantic | 明显重复，优先改；结构合法不等于表字段/业务正确，后者保留 |
| 参数修复 | analysis/preparation.py 手动多次调用模型修复 task | ToolStrategy(handle_errors) 等 | 优先用统一结构化输出路径；不能忽略原问题覆盖、错误来源和调用预算 |
| 上下文管理 | main_graph.py 最近16条；preparation.py 修复也切16条 | trim_messages、SummarizationMiddleware、LangMem SummarizationNode | 明显薄弱；先处理 AI/tool 配对和 token 预算，再加摘要；中间件不能直接粘到普通 StateGraph 节点 |
| 长期记忆 | runtime/memory.py 自建 CRUD、scope、关键词、衰减 | LangMem + BaseStore | 优先验证并迁移通用提取/更新/工具；保留产品授权规则、身份、管理接口、来源与迁移兼容 |
| 检索 | schema_linking.py 向量距离+文本包含/SequenceMatcher；sql_context.py MMR | 已用 Chroma；可统一 retriever 与融合/重排策略 | 不是重写向量库；问题是启发式阈值和无统一预算，须以召回评测驱动，而非只换类名 |
| Text2SQL 流程 | agents/text2sql_graph.py 澄清→选表→生成→执行/修复→评分→审核 | SQLDatabaseToolkit/标准 SQL agent | 标准工具覆盖通用数据库探查与查询；Catalog、实际字段过滤、审核状态机仍需自定义。优先局部复用，不整套换掉 |
| 人工审核 | text2sql_graph.py 使用 interrupt + Command 恢复，自定决策 | HumanInTheLoopMiddleware | 暂停底座已复用；通用工具审批可复用中间件，edit_schema/重新选表/结果后审核不等价 |
| 重试 | SQL 业务修复循环、prepare_task 修复；未见统一应用级模型重试策略 | ModelRetryMiddleware / ToolRetryMiddleware / Runnable.with_retry | 区分传输重试、参数修复、SQL业务修复；客户端可能已有 SDK 重试，不能叠加后失控或重复执行 |
| 预算与取消 | delegation.py callback；runtime.py/store.py 持久计数；Event | ModelCallLimitMiddleware / ToolCallLimitMiddleware | 单次 Agent 限额可复用；跨重启、内层 SQL/工具次数、墙钟及容器取消不由单个中间件完整覆盖 |
| DB 驱动与元数据 | database.py/sqlite_adapter.py/postgres_adapter.py | SQLAlchemy Inspector / SQLDatabase | 两数据库下薄适配合理，扩库时反射/连接层可复用；只读事务、超时、结果限额仍保留 |
| SQL 安全 | SQLGlot AST + SQLite/PG 只读执行 | 已用 SQLGlot/驱动能力 | 不用通用 SQL 工具取代只读防线；AST 不证明业务安全或语义正确 |
| Python 沙箱 | execution/docker.py 大量 subprocess docker、轮询、输出导入 | Docker SDK；DeepAgents sandbox backend | 生命周期操作值得替换；离线、资源限制、不同 UID、只读输入、文件限额与证据导入仍需自定义验收 |
| PNG/数据校验 | docker.py 手动 PNG chunk/CRC、dataset JSON | 图像库可承担格式解码验证 | 可降低格式解析维护量；自定义大小/资源限制与格式白名单仍需保留 |
| 统计工具 | tools/statistics.py 比较、贡献度、趋势、相关等 | 已依赖 pandas/numpy/scipy，业务外层自写 | 不是所有手写公式都该替换；缺失分组、基期为零、单位、时间粒度属于业务契约 |
| 证据/报告 | store.py、validation.py、reporting.py | Pydantic 已用于结构校验；通用 trace 不等价 | 保留逐条数值/指针/来源/截断与公式校验；JSON Pointer 小工具可换标准库实现，但不是首要风险 |
| 会话服务/恢复 | web/service.py 自建 sessions/messages/requests、请求幂等、单进程锁 | Checkpointer 已使用；平台部署可外包部分运行管理 | 产品消息表合理；与图状态双重状态需一致性测试，现有模式不支持直接多worker扩展 |
| 网页进度 | App.vue 1.5秒轮询；后端 graph.invoke；CLI graph.stream | LangGraph stream/astream + SSE传输 | 可直接复用图事件，不必换Vue；SSE断线、request/run映射仍需产品实现 |
| 可观测性 | 日志、证据记录；未见项目级 trace 接入说明 | LangSmith / 其他 tracing | 属于待接入能力，不是已有 tracing 的重复实现；要处理数据脱敏和上传策略 |
| 测试/评测 | pytest、Fake模型、Docker opt-in；CI仅安装dev后跑pytest | 框架 trace/eval 可辅助 | Fake 测试验证协议，不能证明真实模型质量；CI未显式安装analysis依赖/构建前端/运行Docker专项，需分层流水线 |

## 四个功能缺口不能包装成“已有框架替换”

1. 成功 SQL 仅按 session/turn 存档，未接入跨会话相似检索和人工认可闭环。
2. 指标口径未结构化版本化，也没有 SQL 必要条件校验；LangMem 能辅助提取，但不负责最终遵守。
3. 无完整真实模型评测集和准确率证据；当前测试数量不是 BI 正确率。
4. local-owner 不是身份认证，会话 API 也没有多用户所有权控制；添加 namespace 不等于完成多租户。

## 顺序与验收要求

P1：结构化输出/参数修复 → 上下文配对和预算 → LangMem 接入验证/旧数据迁移。先用当前 DeepSeek、LangGraph 版本做小型真实兼容试验，保留离线失败测试。禁止用原始文本正则拆 JSON 作为默认通路。

P2：统一通用 Agent 协议和 retry/limit 策略；接入 trace；网页传输图事件。保持原有审核暂停恢复、可信参数隐藏、预算耗尽产物和请求幂等契约。

P3：依据数据库扩展需求替换连接/反射层，依据运行维护成本替换 Docker 生命周期层。保留全部只读、资源与证据测试。不为替换而同时更换存储/框架/界面。

业务必做：单独设计确认后的 SQL 经验库和带版本口径库，其认可、适用范围、失效和验证标准不能委托模型自由决定。

## 官方依据

- LangMem：https://langchain-ai.github.io/langmem/reference/
- 结构化输出：https://docs.langchain.com/oss/python/langchain/structured-output
- 通用中间件：https://docs.langchain.com/oss/python/langchain/middleware/built-in
- 短期记忆：https://docs.langchain.com/oss/python/langchain/short-term-memory
- SQL Agent：https://docs.langchain.com/oss/python/langchain/sql-agent
- Subagents：https://docs.langchain.com/oss/python/deepagents/subagents
- Sandboxes：https://docs.langchain.com/oss/python/deepagents/sandboxes
- 图事件：https://docs.langchain.com/oss/python/langgraph/streaming
- Tracing：https://docs.langchain.com/langsmith/observability-quickstart
- SQLAlchemy：https://docs.sqlalchemy.org/en/20/core/reflection.html
- Docker SDK：https://docker-py.readthedocs.io/en/stable/containers.html
- Pydantic Settings：https://docs.pydantic.dev/latest/concepts/pydantic_settings/
