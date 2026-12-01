"""Memory persistence, isolation and graph integration contracts."""
import sqlite3

from langchain_core.messages import AIMessage
from langgraph.checkpoint.sqlite import SqliteSaver

from betterchatbi.runtime.memory import MemoryStore, create_memory_tools, memory_scope
from betterchatbi.runtime.query_history import QueryHistory
from betterchatbi.agents.main_graph import build_agent_graph, new_agent_turn
from tests.test_agent_graph import FakeRoutingLLM


def test_persistence_isolation_and_lifecycle(tmp_path):
    path = tmp_path / 'memory.sqlite'
    store = MemoryStore(path)
    created = store.manage('a', 'create', '默认使用中文回复', '', 'thread', 2)
    mid = created['memory_id']
    assert store.manage('a', 'create', '默认使用中文回复', '', 'thread', 2)['status'] == 'unchanged'
    store = MemoryStore(path)
    assert store.search('a', '中文')[0]['source_turn'] == 2
    assert store.search('b', '') == []
    assert store.manage('b', 'delete', '', mid, 'other', 1)['status'] == 'not_found'
    assert store.manage('a', 'update', '默认使用英文回复', mid, 'thread', 3)['status'] == 'update'
    assert store.search('a', '中文') == []
    assert store.search('a', '英文')[0]['id'] == mid
    assert store.manage('a', 'delete', '', mid, 'thread', 4)['status'] == 'delete'
    assert store.search('a', '') == []


def test_scope_and_schema(tmp_path):
    assert memory_scope({'configurable': {'thread_id': 'a'}}) != memory_scope({'configurable': {'thread_id': 'b'}})
    assert memory_scope({'configurable': {'thread_id': 'a', 'user_id': 'u'}}) == memory_scope({'configurable': {'thread_id': 'b', 'user_id': 'u'}})
    for tool in create_memory_tools(MemoryStore(tmp_path / 'm.sqlite'), lambda: 1):
        schema = tool.tool_call_schema.model_json_schema()['properties']
        assert not {'config', 'user_id', 'scope', 'source_turn', 'thread_id'} & schema.keys()


def test_memory_tool_round_trip_in_graph(tmp_path):
    path = tmp_path / 'checkpoints.sqlite'
    model = FakeRoutingLLM([
        AIMessage(content='', tool_calls=[{'name': 'manage_memory', 'args': {
            'action': 'create', 'content': '偏好中文', 'memory_id': ''}, 'id': 'mem-1'}]),
        AIMessage(content='已记住。'),
        AIMessage(content='你偏好中文。'),
    ])
    with sqlite3.connect(path, check_same_thread=False) as connection:
        graph = build_agent_graph(model, SqliteSaver(connection), QueryHistory(path), lambda: None)
        config = {'configurable': {'thread_id': 'session'}}
        assert graph.invoke(new_agent_turn('记住我偏好中文', 1), config)['reply'] == '已记住。'
        assert graph.invoke(new_agent_turn('我的中文偏好？', 2), config)['reply'] == '你偏好中文。'
    assert MemoryStore(path).search(memory_scope(config), '')[0]['source_turn'] == 1
    assert '偏好中文' in model.prompts[-1][0].content


def test_policy_limits_credentials_expiry_and_disabled(tmp_path):
    import pytest
    from betterchatbi.runtime.memory_config import MemoryConfig
    path = tmp_path / 'policy.sqlite'
    store = MemoryStore(path, MemoryConfig(max_items=1, retention_days=1))
    with pytest.raises(ValueError, match='疑似凭据'):
        store.manage('a', 'create', 'api_key: example-test-credential', '', 's', 1)
    store.manage('a', 'create', '中文回复', '', 's', 1)
    with pytest.raises(ValueError, match='容量'):
        store.manage('a', 'create', '另一条', '', 's', 1)
    assert store.recall('a', 'unrelated question')[0]['content'] == '中文回复'
    from betterchatbi.runtime.memory import namespace
    with store.backend() as backend:
        for item in backend.search(namespace('a')):
            backend.put(namespace('a'), item.key, {**item.value, 'updated_at': '2000-01-01T00:00:00+00:00'})
    assert store.list('a') == []
    disabled = MemoryStore(path, MemoryConfig(enabled=False))
    assert disabled.recall('a', '') == []
    with pytest.raises(ValueError, match='disabled'):
        disabled.manage('a', 'create', '中文', '', 's', 1)


def test_web_memory_management_and_cross_chat(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from betterchatbi.web.api import create_app
    from tests.test_web_service import service_for
    service, _ = service_for(tmp_path, monkeypatch, [AIMessage(content='你好')])
    with TestClient(create_app(lambda: service)) as client:
        a = client.post('/api/sessions').json()['id']
        b = client.post('/api/sessions').json()['id']
        root = f'/api/sessions/{a}/memories'
        created = client.post(root, json={'action': 'create', 'content': '偏好中文'}).json()
        assert created['status'] == 'create'
        result = client.get(f'/api/sessions/{b}/memories').json()
        assert result['scope'] == 'user'
        assert result['items'][0]['content'] == '偏好中文'
        client.post(f'/api/sessions/{b}/messages', json={'content': '你好', 'request_id': 'test'})
        assert '偏好中文' in service.llm.prompts[-1][0].content
        assert client.get(root + '?limit=101').status_code == 422
        assert client.post(root, json={'action': 'create', 'content': 'password: test-secret'}).status_code == 422
        assert client.post(root, json={'action': 'update', 'memory_id': created['memory_id'], 'content': '简洁回复'}).json()['status'] == 'update'
        assert client.post(root, json={'action': 'clear'}).json()['deleted'] == 1
        assert client.get(root).json()['items'] == []


def test_legacy_migration_preserves_source_and_does_not_resurrect(tmp_path):
    from uuid import uuid4
    from betterchatbi.runtime.memory import namespace
    path = tmp_path / 'legacy.sqlite'
    identity = uuid4().hex
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE agent_memories (scope TEXT,id TEXT,content TEXT,source_thread TEXT,source_turn INTEGER,created_at TEXT,updated_at TEXT)')
        db.execute('INSERT INTO agent_memories VALUES (?,?,?,?,?,?,?)',
                   ('a', identity, '旧口径', 'old-session', 7, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'))
    store = MemoryStore(path)
    migrated = store.list('a')[0]
    assert migrated['source_turn'] == 7 and migrated['source_thread'] == 'old-session'
    with store.backend() as backend:
        assert backend.get(namespace('a'), migrated['id']).value['content'] == '旧口径'
    store.manage('a', 'update', '新口径', identity, 'new-session', 8)
    assert store.list('a')[0]['created_at'] == migrated['created_at']
    store.clear('a')
    assert MemoryStore(path).list('a') == []
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM agent_memories').fetchone()[0] == 1
