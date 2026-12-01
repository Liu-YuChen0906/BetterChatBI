<div align="center">

<img src="docs/assets/readme-hero.svg" alt="BetterChatBI — Ask. Confirm. Query. Trace." width="100%" />

**从自然语言，到可确认的查询与可追溯的分析。**

基于 LangGraph 的本地数据问答项目，提供 Vue 网页和命令行入口。<br />
先确认业务口径，再执行只读 SQL；分析结论可以回查数据、计算与执行产物。

<code>LangGraph</code> · <code>LangChain</code> · <code>FastAPI</code> · <code>Vue 3</code> · <code>Chroma</code><br />
<code>SQLite / PostgreSQL</code> · <code>LangMem</code> · <code>DeepAgents · 可选</code>

[查询流程](#workflow) · [快速开始](#quickstart) · [可选分析](#analysis) · [验证与边界](#validation) · [源码导航](#source)

</div>

---

<a id="workflow"></a>

## 🧭 一个问题，怎样走到结果

```mermaid
flowchart TD
    Input[网页 / CLI：用户问题] --> Agent[主 Agent：理解消息、选择工具]
    Agent -->|普通交流| Chat[文字回复]
    Agent -->|偏好与约定| Memory[记忆工具]
    Memory --> Agent
    Agent -->|简单查数：run_text2sql| Extract[提取问题 · 必要时暂停澄清]
    Extract --> Link[选表选字段 · 校验真实结构]
    Link --> Context[整理业务规则与相似 SQL 示例]
    Context --> DSL[起草业务查询清单]
    DSL --> Confirm[用户确认 / 修改 / 取消]
    Confirm -->|确认| SQL[生成 SQL]
    SQL --> Execute[只读执行]
    Execute -->|可修复错误，最多 3 次| Repair[根据错误修复 SQL]
    Repair --> Execute
    Execute -->|成功| Score[模型评分 · 低评分或不可用时人工审核]
    Score -->|完成或批准| Result[保存成功记录 · 展示 SQL 与结果表]
    Agent -.->|可选：data_analysis| Analysis[多步分析 · 固定统计 / Docker Python]
    Analysis --> Evidence[校验报告 · 展示执行证据]

    classDef human fill:#fff5d6,stroke:#c98b16,color:#604100;
    classDef output fill:#e4f8f0,stroke:#27a478,color:#14533e;
    class Confirm human;
    class Result,Evidence output;
```

例如，先问「列出每位客户的姓名和订单数量」，确认业务清单后查看 SQL 与结果，再追问「只看订单数量最多的前 10 位客户」。

默认简单查询最多返回 **100 行**，SQL 执行时间默认 **2 秒**；结果行数上限不限制聚合查询的扫描量。成功后的模型评分低于 **0.7** 或评分不可用时进入人工审核，分数不代表准确率。

<a id="quickstart"></a>

## 🚀 快速开始

下面的命令均从仓库根目录开始。准备 Python、Node.js 与 npm；完整分析验收记录使用 Python 3.12，现有 CI 使用 Python 3.13。

### 1 · 安装并配置

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

# 仅首次创建；已有配置时保留原文件
test -f config.yaml || cp config.yaml.example config.yaml
```

编辑本地 `config.yaml`：

| 配置 | 用途 |
| --- | --- |
| `default_llm.params` | DeepSeek 聊天模型的密钥、模型名和参数 |
| `embedding_model.params` | 兼容 `OpenAIEmbeddings` 接口的嵌入服务密钥、地址和模型 |
| `catalog_store.data_path` | 订单库 Catalog，配置模板使用 `data/tracking_orders/catalog/` |
| `vector_db_path` | 订单库 Chroma 索引目录，默认 `var/chroma/tracking_orders/` |
| `database` | 订单库的连接，默认样例订单 SQLite |
| `value_retrieval.elasticsearch_url` | 可选的 Elasticsearch 地址，默认使用本地取值索引 |

查询和建索引都会使用配置的模型服务。`config.yaml`、运行时索引和检查点不提交到 Git。

### 2 · 首次建立检索索引

仓库附带订单和学校 SQLite 数据库及各自的 Catalog。首次使用订单库前，执行下方命令建立三组 Chroma 索引。学校库在首次查询时用同一个嵌入服务建立独立字段索引，目录为 `var/chroma/california_schools/`，两类示例索引为空。修改嵌入模型后，需使用新的索引目录或重新构建对应索引。

<details>
<summary><strong>展开建索引命令</strong></summary>

```bash
python - <<'PY'
from pathlib import Path

import yaml
from langchain_openai import OpenAIEmbeddings

from betterchatbi.query.catalog import FileCatalog
from betterchatbi.runtime.resources import DEFAULT_VECTOR_DB_PATH, initialize_chroma

root = Path.cwd()
config = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))

def local_path(value):
    path = Path(value)
    return path if path.is_absolute() else root / path

catalog = FileCatalog(local_path(config["catalog_store"]["data_path"]))
embedding = OpenAIEmbeddings(**config["embedding_model"]["params"])
index_path = local_path(config.get("vector_db_path", DEFAULT_VECTOR_DB_PATH))
initialize_chroma(catalog, embedding, index_path, build_missing=True)
print(f"索引已准备好：{index_path}")
PY
```

已有索引与 Chroma 迁移版本不兼容时，先保留旧目录，再使用新目录重建，并更新配置中的 `vector_db_path`。

</details>

### 3 · 启动网页

终端 A，在已激活 Python 环境的项目根目录启动单 worker 后端。同一时刻仅运行一个 Agent 任务。

```bash
python -m uvicorn web_api:app --host 127.0.0.1 --port 8000
```

终端 B，在项目根目录启动前端：

```bash
cd frontend
npm ci
npm run dev
```

打开 Vite 输出的本地地址（默认 `http://127.0.0.1:5173`），新建会话时选择订单库或学校库。同一会话的提问、追问和审核始终使用所选库。开发前端将 `/api` 代理到端口 8000，后端存活检查为 `http://127.0.0.1:8000/api/health`。 [选库与字段取值召回](docs/多库选择与真实取值召回.md)

<details>
<summary><strong>CLI、构建后单端口访问与随附运行时</strong></summary>

直接使用命令行：

```bash
python main.py
# 将 THREAD_ID 替换为已有会话编号，恢复或继续追问
python main.py --resume "THREAD_ID"
```

构建前端后，重新启动后端即可通过 `http://127.0.0.1:8000` 访问构建页面：

```bash
npm --prefix frontend run build
python -m uvicorn web_api:app --host 127.0.0.1 --port 8000
```

如果当前应用终端缺少 Node.js，可使用已有的随附运行时：

```bash
sh scripts/with-runtime.sh node --version
sh scripts/with-runtime.sh pnpm --version
sh scripts/with-runtime.sh npm --prefix frontend run dev
```

脚本只调整本次命令的 PATH，并优先使用随附独立 Git。默认运行时根目录为 `~/.cache/codex-runtimes/codex-primary-runtime/dependencies`，可通过 `CODEX_RUNTIME_ROOT` 覆盖；它不会自动安装运行时。

</details>

## 🗄️ 数据源与个人记忆

默认业务数据库为 `data/tracking_orders/tracking_orders.sqlite`，包括客户、订单、商品、发票和物流相关表。

```yaml
database:
  type: sqlite
  path: data/tracking_orders/tracking_orders.sqlite
```

PostgreSQL 可改为 `type: postgres`、`url_env: MINI_DATABASE_URL`，并在启动前将连接串写入该环境变量。账号应仅具备目标表的查询权限；执行器使用只读事务。表字段还需与 Catalog 对齐，接入新业务库时应一起维护目录与索引。

同一次运行选择一个业务数据源；Web 会话和检查点仍使用自身的 SQLite。扩展其他数据库时，实现 [`DatabaseAdapter`](betterchatbi/query/database.py) 并通过 `register_adapter` 注册；方言示例可放入对应数据源的 `catalog/sql_example_<dialect>.yaml`。

| 记忆设置 | 默认值 | 行为 |
| --- | --- | --- |
| `MINI_MEMORY_ENABLED` | `1` | 设为 `0` 时停止注册、召回和写入记忆；管理页仍可查看、清空 |
| `MINI_MEMORY_USER_ID` | `local-owner` | 同一存储文件内共享个人记忆；空字符串表示按会话隔离 |
| `MINI_MEMORY_RETENTION_DAYS` | `0` | 永久保留；正整数表示自最后修改起的保留天数 |

CLI 和 Web 在 `var/checkpoints/` 中分别使用 `checkpoints.sqlite` 和 `web_checkpoints.sqlite`，因此默认也使用各自的记忆存储。当前记忆检索是字面匹配、时间衰减与近期条目补充，没有启用向量语义搜索或后台自动画像。详见 [记忆系统](docs/memory-system.md)。

<a id="analysis"></a>

## 🧪 可选：从查数到有执行证据的分析

`analysis.enabled` 默认关闭。启用后，主 Agent 可以将多步任务交给 DeepAgents 分析分支，使用固定统计工具或受限 Docker Python，并保存数据、计算与报告之间的引用关系。

**当前固定计算范围：** 描述统计、两期对比、每日趋势、单维可加总贡献分解、相关分析与历史滚动 z-score。Python 产物包括结构化数据和 PNG。

```bash
python -m pip install -r requirements/analysis.txt
docker build -f Dockerfile.analysis -t betterchatbi-analysis:1 .
```

在已有 `config.yaml` 中保留样例的 `analysis` 配置，将 `enabled` 设为 `true`。分析模型默认复用主模型，也可配置 `analysis.model`。

执行证据包括父 SQL、数据快照、源码、日志与产物 hash。报告校验覆盖引用、数值、单位及部分固定计算重算；自由解释、SQL 业务语义和因果判断仍需人工核实。Python 仅在容器内执行，容器不可用时明确失败。

<details>
<summary><strong>合成演示、真实模型模式与证据查看</strong></summary>

固定 SQL 与计算的合成演示，无需调用模型：

```bash
python -m betterchatbi.analysis.demo
```

加入真实 Docker Python 执行并启动只读展示页：

```bash
python -m betterchatbi.analysis.demo --python --serve
# http://127.0.0.1:8765
```

使用配置的真实模型对合成数据开展分析：

```bash
python -m betterchatbi.analysis.demo --llm --config config.yaml
```

演示默认写入 `var/analysis/demo/`；实际分析服务默认写入 `var/analysis/`。查看演示产生的证据与导出 PNG：

```bash
python -m betterchatbi.analysis.reporting --store var/analysis/demo \
  --session synthetic-demo --id "EVIDENCE_ID"

python -m betterchatbi.analysis.reporting --store var/analysis/demo \
  --session synthetic-demo --id "ARTIFACT_ID" --artifact --output /tmp/analysis.png
```

输出的 ID 以实际运行结果为准。合成演示、真实模型分析与 Text2SQL 准确率评测是不同验证。

如需安装记录中的完整开发依赖，使用 `requirements/analysis-dev.lock`。镜像构建还可通过 `--build-arg ANALYSIS_PIP_INDEX_URL=<镜像地址>` 指定可达的 PyPI 镜像。

</details>

实际 Docker、模型与浏览器记录见 [分析验收记录](docs/data-analysis-agent-acceptance.md)。其中 2026-11-03 的真实模型报告保留为 **partial**：数值与引用校验通过，业务原因及部分时间口径仍待核实。

<a id="validation"></a>

## 📐 验证与当前边界

### 运行检查

```bash
python -m pip install -r requirements/dev.txt
python -m pytest -q -o addopts='' tests

npm --prefix frontend ci
npm --prefix frontend run build
```

Docker 专项需要额外安装分析依赖，并准备运行中的 Docker 与执行镜像：

```bash
RUN_ANALYSIS_DOCKER=1 python -m pytest -q -o addopts='' tests/test_analysis_docker.py
```

Docker 测试默认跳过；启用后仍可能因 daemon 或镜像缺失而跳过。PostgreSQL 集成测试需要 `TEST_POSTGRES_DSN`；仓库 [CI 配置](.github/workflows/test.yml) 提供临时 PostgreSQL 服务。离线测试使用模型替身验证流程与契约，不能替代真实模型质量评测。

### 使用范围

- **本地单人模式。** 当前会话隔离与服务端固定身份不等于多用户认证；公开部署需要另行设计鉴权和会话所有权。
- **结果可能截断。** 简单查询默认保留前 100 行，成功历史保存的是实际返回行；分析中的超限明细也不自动分页拼接。
- **评分是审核线索。** SQL 可执行、模型自评分较高或报告数值校验通过，都不能单独证明业务答案正确。
- **统计有明确范围。** 当前不提供预测、因果推断或完整 Adtributor；分析保留期默认 30 天，按配置清理，删除会话会联动清理分析产物。

<a id="source"></a>

## 🧩 源码导航

```text
BetterChatBI/
├── frontend/             Vue 页面、查询结果、审核与记忆面板
├── betterchatbi/         Python 后端包
│   ├── agents/           主 Agent 与 Text2SQL 状态图
│   ├── query/            业务 DSL、选表、上下文、SQL、适配器与评分
│   ├── runtime/          模型与索引、结构化输出、上下文、历史与记忆
│   ├── analysis/         分析工具、Docker 执行、证据存储与报告校验
│   ├── web/              FastAPI、会话、幂等请求与暂停恢复
│   └── cli/              命令行交互与结果展示
├── data/                 每个数据源的 SQLite 与 Catalog
│   ├── tracking_orders/
│   └── california_schools/
├── scripts/              运行时辅助
├── evals/text2sql/        本地评测脚本、题集、计划与错题复盘
├── var/                  本地索引、检查点、分析证据与评测结果
├── tests/                离线、数据库与可选 Docker 测试
├── requirements/         按用途拆分的依赖与验收锁文件
└── docs/                 架构、设计与验收说明
```

从旧目录升级时，按 `config.yaml.example` 更新本机配置中的默认数据和索引路径。先停掉旧服务，再把根目录的检查点文件及同名 SQLite 附属文件一起移入 `var/checkpoints/`。旧 `chroma_db/california_schools/` 对应 `var/chroma/california_schools/`，其余订单索引对应 `var/chroma/tracking_orders/`。

想沿着一个问题读代码，可以从这条链开始：

[`App.vue`](frontend/src/App.vue) → [`api.py`](betterchatbi/web/api.py) → [`service.py`](betterchatbi/web/service.py) → [`main_graph.py`](betterchatbi/agents/main_graph.py) → [`text2sql_graph.py`](betterchatbi/agents/text2sql_graph.py) → [`sqlite_adapter.py`](betterchatbi/query/sqlite_adapter.py)

| 继续阅读 | 内容 |
| --- | --- |
| [代码架构](docs/architecture.md) | 模块依赖、状态、检查点与分析执行边界 |
| [结构化输出与上下文](docs/agent-runtime-integration.md) | Pydantic schema、上下文预算、摘要及 LangMem 接入 |
| [记忆系统](docs/memory-system.md) | 身份范围、召回、来源、管理与删除语义 |
| [分析验收记录](docs/data-analysis-agent-acceptance.md) | 已执行的 Docker、模型与网页验证及限制 |
| [订单库经典问题](docs/订单数据库50个经典问题.md) | 熟悉样例业务库与练习查询 |

---

<div align="center">

**BetterChatBI · Ask → Confirm → Query → Trace**

作者：**刘昱辰（Liu Yuchen）** · 项目原创代码采用 [MIT License](LICENSE)。<br />
第三方样例材料的来源与许可需单独核对。

</div>
