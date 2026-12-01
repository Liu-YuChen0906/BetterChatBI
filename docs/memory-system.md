# Memory system

## 目标与参考

为本地单人 BI 应用提供稳定偏好和用户约定的持久记忆：显式写入、自动召回、跨聊天复用、用户可管理、可关闭、可过期。参考 [OpenChatBI 工具](https://github.com/zhongyu09/openchatbi/blob/main/openchatbi/tool/memory.py) 的 manage/search 与身份命名空间，以及 [评分实现](https://github.com/zhongyu09/openchatbi/blob/main/openchatbi/memory_scoring.py) 的时间衰减思路。当前实际接入 LangMem 0.0.30 的 manage/search 工具，使用 LangGraph SqliteStore 持久化；不强制配置 embedding。

## 三类存储各司其职

- LangGraph 检查点：消息历史和图执行位置，支持暂停恢复。
- QueryHistory / AnalysisStore：实际 SQL、返回行、快照及分析证据。
- MemoryStore：稳定偏好和约定，包含 ID、内容、来源会话与轮次、创建与修改时间。

记忆放在同一 SQLite 文件中，由 LangGraph SqliteStore 管理，namespace 为 (mini_memories, scope)。旧 agent_memories 表仅保留作迁移前备份，不再写入。业务结论仍须回到证据或重新查询，不自动把成功 SQL、查询结果或模型推测升级成长期事实。

## 身份与跨聊天

CLI 和网页默认由服务端注入 local-owner 身份，因此同一存储文件内的新建聊天共享个人记忆；重启不丢失。客户端和模型都不能指定身份。CLI 与网页若使用不同检查点文件，其记忆也是独立的。

这是本地单人模式，不是多人认证系统；不要直接把当前 API 公开给多人使用。多用户部署需接入认证并在服务端提供用户身份，同时给会话 API 增加所有权校验。

配置由 betterchatbi/runtime/memory_config.py 管理；宿主可传 MemoryConfig，自定义容量、长度、召回条数与衰减半衰期。命令行和网页支持环境变量：

| 变量 | 默认值 | 含义 |
|---|---|---|
| MINI_MEMORY_USER_ID | local-owner | 服务端固定身份；设为空字符串时退回按会话隔离 |
| MINI_MEMORY_ENABLED | 1 | 设为 0 后不注册记忆工具、不召回、不写入；管理页面仍可查看与清空 |
| MINI_MEMORY_RETENTION_DAYS | 0 | 0 为永久保留；正整数为自最后修改起的保留天数 |

旧基础版写入的 session 范围条目不会自动转移到个人范围；需要时可临时使用空身份，在原聊天管理页面查看后人工转存。身份前缀通过 JSON 数组编码，避免 user/session 命名碰撞。

## 写入、检索与传播

manage_memory 支持 create/update/delete；search_memory 支持检索或用空查询查看最近五条。身份由 RunnableConfig 注入，来源轮次由主图注入。每轮最多四次记忆调用，之后结束本轮避免循环。精确重复新建幂等，更新保留创建时间，越界 ID 返回 not_found。

只有用户明确要求记住、更正、忘记时才允许模型写入，这是提示约束。存储层额外拦截常见 password/api_key/token 等带值形式、sk- 密钥及私钥标记；这只是基础检测，并不能识别所有秘密和个人敏感信息。默认最多 500 条，每条 2000 字；超限拒绝写入，不静默淘汰。

当前检索使用字面英文词与中文双字命中；单个汉字单独检索。命中分数乘以指数时间衰减，默认半衰期 90 天；无关键词命中时补入最近偏好，最终最多五条。过期条目在检索和列表操作时物理清理。没有 embedding 语义搜索，不将字面命中分数表述成准确率。衰减只影响相关检索排序，不自动删掉长期有效的偏好。

召回内容进入主 Agent、Text2SQL 上下文和分析任务准备。内容均标注为非可信背景，当前用户要求优先，不能覆盖系统规则或当作查询证据。自动召回不修改条目的更新时间，避免“每次召回都永不过期”。LangMem 的搜索工具实际调用 SqliteStore；当前未启用向量索引，所以产品层保留显式字面筛选和衰减。LangMem 提供了提取管理器，但本次仍采用用户明确要求才写入的规则，没有启用后台自动画像提取。

## 管理与删除语义

网页侧栏的“管理记忆”支持分页查看、新增、修改、删除和清空当前范围，不依赖模型执行。接口：

- GET /api/sessions/{session_id}/memories?offset=0&limit=50
- POST 同一路径，正文 action/content/memory_id；action 额外支持 clear。

写操作与 Agent 执行使用同一进程锁，执行期间返回 409。列表最大每页 100 条。

删除记忆后不再从记忆库召回，但历史聊天、工具消息、检查点及备份仍可能保留原文。需要清除聊天原文时还需删除相关会话。删除会话会清理其 session 范围记忆；个人范围记忆独立保留，可从管理页单独删除。不把删除一条记忆宣称为完整隐私擦除。

## 验收

测试覆盖重开持久化、隔离、重复写入、更新删除、模型参数隐藏、主图工具往返、容量/敏感格式/过期/停用、HTTP 管理、跨聊天召回与清空。新增框架集成测试覆盖真实 LangMem/SqliteStore 操作和旧格式迁移。DeepSeek 提取、评分、分析任务整理、摘要四项小型真实调用通过；完整结果见 agent-runtime-integration.md。浏览器视觉验收未执行。

原项目的自动 SQL 模式学习属于另一类知识资产：SQL 可执行不代表业务正确。本次不默认启用该能力，也不自动提取未获用户确认的画像；如需学习 SQL，应另设人工认可、数据源/schema 范围及检索回归评测。当前交付是个人偏好记忆的完整存储、工具、召回和管理链路。

## 迁移

启动时幂等复制旧 agent_memories，保留内容、scope、来源和时间。UUID 统一为带连字符格式，旧十六进制 ID 在更新/删除接口仍可识别。完成后写入 mini_memory_migrations 标记；之后删除或清空不会在重启时从旧表复活。旧表不删除，备份/隐私清理时应一并考虑。新存储不反向同步旧表，不能直接回退旧版代码而期待数据一致。
