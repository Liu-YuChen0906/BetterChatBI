"""Regression checks for per-session routing and real field values."""

import sqlite3

from fastapi.testclient import TestClient
from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from betterchatbi.analysis import delegation
from betterchatbi.query.value_retrieval import ValueHit
from betterchatbi.runtime import resources
from betterchatbi.web.api import create_app
from betterchatbi.web.service import WebSessionService
from tests.test_agent_graph import FakeRoutingLLM, _tool_call


class OrthogonalEmbeddings(Embeddings):
    def __init__(self):
        self.embedded = []

    def embed_documents(self, texts):
        self.embedded.extend(texts)
        return [[1.0, 0.0] for _ in texts]

    def embed_query(self, text):
        return [0.0, 1.0]


class QueryModel(RunnableLambda):
    """Exercise both prompts using real catalogs, Chroma and SQLite behind the API."""

    def __init__(self, source):
        self.school = source == resources.SCHOOLS_DATA_SOURCE
        self.table = "schools" if self.school else "Orders"
        self.column = "District" if self.school else "order_id"
        self.extractions = []
        self.selection_prompts = []
        self.sql_prompts = []
        super().__init__(self.generate)

    def with_structured_output(self, schema, **kwargs):
        def respond(messages):
            system, question = messages[0].content, messages[-1].content
            name = schema.__name__
            if name == "Clarification":
                self.extractions.append(question)
                return {
                    "needs_clarification": False,
                    "rewrite_question": "统计指定范围内的记录",
                    "keywords": [] if self.school else ["order_id"],
                    "value_terms": ["alameda unified"] if self.school else [],
                }
            if name == "Selection":
                self.selection_prompts.append(system)
                if self.school:
                    assert 'Matched field values: {"District": ["Alameda Unified"]}' in system
                    assert system.strip().endswith("Similar examples:")
                return {"tables": [{"table": self.table, "columns": [self.column]}]}
            if name == "BusinessDSL":
                return {
                    "source": "学校目录" if self.school else "订单",
                    "metrics": ["记录数量"],
                    "filters": ["Alameda Unified 学区"] if self.school else [],
                    "grouping": [], "ordering": [], "limit": None,
                }
            assert name == "Score"
            return {"score": 0.5 if self.school else 0.9, "reasons": []}

        return RunnableLambda(respond)

    def generate(self, prompt):
        system = prompt.to_messages()[0].content
        self.sql_prompts.append(system)
        sql = f"SELECT COUNT(*) AS total FROM {self.table}"
        if self.school:
            district_line = next(line for line in system.splitlines() if line.startswith("- District ("))
            assert 'Matched database values: ["Alameda Unified"]' in district_line
            assert "Table: Orders" not in system
            assert system.strip().endswith("Relevant SQL examples:")
            sql += " WHERE District = 'Alameda Unified'"
        else:
            assert "Table: schools" not in system
        return AIMessage(content=sql)


def test_web_data_sources_preserve_followups_and_review_across_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(delegation, "load_analysis_service", lambda *args, **kwargs: None)
    monkeypatch.setattr(delegation, "load_analysis_store", lambda: None)
    orders = resources.DEFAULT_DATA_SOURCE
    schools = resources.SCHOOLS_DATA_SOURCE
    root = resources.PROJECT_DIR
    monkeypatch.setattr(resources, "PROJECT_DIR", tmp_path)
    (tmp_path / "data").symlink_to(root / "data", target_is_directory=True)
    config = tmp_path / "config.yaml"
    config.write_text(
        "catalog_store: {store_type: file_system, data_path: data/tracking_orders/catalog}\n"
        "embedding_model: {class: langchain_openai.OpenAIEmbeddings}\n",
        encoding="utf-8",
    )
    embedding = OrthogonalEmbeddings()
    monkeypatch.setattr(resources, "OpenAIEmbeddings", lambda **params: embedding)
    resources.initialize_chroma(
        resources.FileCatalog(root / "data" / orders / "catalog"),
        embedding, tmp_path / resources.DEFAULT_VECTOR_DB_PATH, build_missing=True,
    )
    models = {source: QueryModel(source) for source in (orders, schools)}
    loaded = {}

    def factory(source):
        item = resources.load_resources(config, llm=models[source], data_source=source)
        loaded[source] = item
        return item

    db = tmp_path / "web.sqlite"
    with sqlite3.connect(db) as connection:
        connection.executescript("""
            CREATE TABLE web_sessions (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL,
                turn_id INTEGER NOT NULL DEFAULT 0, pending_id TEXT,
                pending_payload TEXT, active_request_id TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            INSERT INTO web_sessions (id, title, status, created_at, updated_at)
            VALUES ('old', '旧会话', 'idle', '2026-11-29', '2026-11-29');
        """)

    def app(calls):
        router = FakeRoutingLLM(calls)
        return create_app(lambda: WebSessionService(
            db, llm=router, resources_for_source=factory,
        ))

    def ask(client, session, question, turn):
        response = client.post(f"/api/sessions/{session}/messages", json={"content": question, "request_id": f"ask-{turn}"})
        assert response.status_code == 200
        result = response.json()
        assert (result["pending"] or {}).get("kind") == "dsl_review", result["messages"][-1]["payload"]
        return result

    def approve(client, state, request_id):
        response = client.post(f"/api/sessions/{state['id']}/resume", json={
            "request_id": request_id, "interaction_id": state["pending"]["id"], "decision": "approve",
        })
        assert response.status_code == 200
        return response.json()

    with TestClient(app([_tool_call(1), _tool_call(1), _tool_call(2, [1])])) as client:
        assert client.get("/api/data-sources").json() == [{"id": orders, "name": "订单库"}, {"id": schools, "name": "学校库"}]
        assert client.get("/api/sessions/old").json()["data_source"] == orders
        assert client.post("/api/sessions", json={"data_source": "unknown"}).status_code == 422
        order_session = client.post("/api/sessions").json()
        school_session = client.post("/api/sessions", json={"data_source": schools}).json()
        assert order_session["data_source_name"] == "订单库"
        assert school_session["data_source_name"] == "学校库"
        both = {item["id"]: item["data_source"] for item in client.get("/api/sessions").json()}
        assert both[order_session["id"]] == orders and both[school_session["id"]] == schools

        school_draft = ask(client, school_session["id"], "alameda unified有多少学校？", 1)
        order_query = approve(client, ask(client, order_session["id"], "一共有多少订单？", 1), "dsl-1")
        assert "FROM Orders" in order_query["messages"][-1]["payload"]["sql"]
        order_followup = approve(client, ask(client, order_session["id"], "再按相同范围确认一次", 2), "dsl-2")
        assert "FROM Orders" in order_followup["messages"][-1]["payload"]["sql"]

        school_resources = loaded[schools]
        assert set(school_resources.catalog.get_table_list()) == {"schools", "frpm", "satscores"}
        assert school_resources.indexes.columns.get()["ids"]
        assert school_resources.indexes.text2sql.get()["ids"] == []
        assert school_resources.indexes.table_selection_example.get()["ids"] == []
        assert ValueHit("schools", "District", "Alameda Unified") in school_resources.values.search(
            [], "alameda unified有多少学校？",
        )
        assert not loaded[orders].values.search([], "alameda unified有多少学校？")

    with TestClient(app([_tool_call(2, [1])])) as client:
        review = approve(client, school_draft, "dsl-1")
        assert review["pending"]["kind"] == "sql_review"
        assert "WHERE District = 'Alameda Unified'" in review["pending"]["sql"]
        completed = approve(client, review, "sql-1")
        assert completed["messages"][-1]["payload"]["rows"] == [[35]]

        followup = ask(client, school_session["id"], "再按刚才的学区核对学校总数", 2)
        completed = approve(client, approve(client, followup, "dsl-2"), "sql-2")
        assert completed["messages"][-1]["payload"]["rows"] == [[35]]
        assert "一共有多少订单" not in models[schools].extractions[-1]
        assert "alameda unified有多少学校" in models[schools].extractions[-1]
        assert "一共有多少订单" in models[orders].extractions[-1]
