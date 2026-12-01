# 结构化输出、上下文与 LangMem 接入

2026-11-03。本次保留主 Agent/分析 Agent 的不同循环、查询后结束本轮的行为和既有审核/证据机制。

## 结构化输出

`betterchatbi/runtime/structured.py` 定义提取、澄清、选表和评分的 Pydantic schema，并统一调用 LangChain `with_structured_output`。删除默认文本 JSON 解析与去代码围栏流程；实际字段存在性、候选表和业务含义仍单独验证。分析任务参数修复使用同一边界，保留最多两次修复、原用户问题优先和受控失败报告。

真实验证发现当前 DeepSeek thinking 模式拒绝 function_calling 的强制 tool_choice（HTTP 400）。对 ChatDeepSeek 使用框架 JSON mode，显式提供 schema，再由框架/Pydantic 解析校验；其他模型默认 function_calling。不更改用户模型的 thinking 设置，不吞错回退到手工 JSON 解析。评分 schema 结构合法不代表质量分数已校准。

## 上下文管理

`betterchatbi/runtime/context.py` 使用 LangChain trim_messages 和 count_tokens_approximately，输入预算默认 16000 个估算 token，近期历史目标 6000；估算值不是模型服务端的精确 token 数。系统指令始终保留，当前完整用户轮次无法容纳时明确报错，不静默截断。清除孤立工具结果和不完整调用组，保留成对工具交互。

较早的已完成用户轮次调用模型压缩成结构化摘要，保留用户更正、约定、未完成事项和证据索引，不复制完整数据。摘要与已覆盖消息数量写回主图检查点；重启可以继续增量压缩，原消息不删除。摘要最长 6000 字，是背景而非业务证据。当前问题优先于摘要。

摘要失败时不推进覆盖位置、不丢原记录；本次退回预算内近期完整轮次，并记录 context_warning，网页会显示提示。极长单轮历史导致摘要输入超过预算时也走该降级路径。没有声称摘要能无损保留全部细节。查询/分析历史预览分别缩小为最多6000字；完整证据仍按ID读取。

参数修复请求也按预算构建，保留记忆背景和错误说明，不再简单切最近16条。

## LangMem

依赖固定 langmem==0.0.30，现有核心包未升级。实际使用 create_manage_memory_tool/create_search_memory_tool 和 LangGraph SqliteStore。产品适配层保留原管理页面接口、可信身份注入、来源/时间元数据、容量限制、敏感格式检测、保留策略与幂等规则。来源信息在 LangMem 的单次 put 中写入，避免先写裸内容后补元数据。

初始化时从旧表幂等迁移，保留来源和时间；迁移标记避免已删除记忆重启复活。备份旧表不删除，不提供新数据自动回写旧版本。详见 memory-system.md。

当前未配置 embedding 索引，检索仍是字面匹配+近期条目补充，不能将 LangMem 接入等同于语义搜索。没有启用后台自动提取，避免改变“用户明确授权才写入”的现有规则；本次也不加入 SQL 经验库或版本化口径库。

## 验证

- 真实 DeepSeek：问题提取、质量评分、分析任务结构化、摘要四项通过，不查询业务数据库。
- 离线回归覆盖：非法字段/分数、参数修复耗尽、审核恢复、工具消息配对、预算拒绝、增量摘要、摘要失败、摘要检查点重开、真实 LangMem CRUD/search、隔离、来源、旧数据迁移与防复活。
- 最终完整离线回归：140 passed、17 skipped；跳过项主要为需外部 PostgreSQL / Docker 的专项。
- pip check 无依赖冲突。LangMem 的传递依赖 trustcall 有 LangGraph deprecated import 警告，当前可运行；未修改第三方包。
- 不将小型真实调用等同于完整数据分析质量验收；本次无浏览器视觉验收。
