"""LangMem tools backed by a persistent LangGraph SqliteStore and product policy."""
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.store.sqlite import SqliteStore
from langmem import create_manage_memory_tool, create_search_memory_tool
from betterchatbi.runtime.memory_config import MemoryConfig


def memory_scope(config: RunnableConfig) -> str:
    values = config.get('configurable', {})
    if values.get('user_id'):
        return json.dumps(['user', str(values['user_id'])])
    if not values.get('thread_id'):
        raise ValueError('Memory requires a trusted thread_id or user_id')
    return json.dumps(['session', str(values['thread_id'])])


def namespace(scope):
    # Scope is a single literal component; no template expansion of user input.
    return ('mini_memories', scope)


class MemoryStore:
    def __init__(self, path: str | Path, policy: MemoryConfig | None = None):
        self.path = Path(path)
        self.policy = policy or MemoryConfig()
        self._migrate()

    @contextmanager
    def backend(self):
        connection = sqlite3.connect(self.path, check_same_thread=False)
        store = SqliteStore(connection)
        try:
            store.setup()
            connection.commit()
            yield store
        finally:
            connection.close()

    def _migrate(self):
        """Idempotent copy; completion marker prevents resurrection after deletion."""
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS mini_memory_migrations (name TEXT PRIMARY KEY)')
            done = db.execute("SELECT 1 FROM mini_memory_migrations WHERE name='langmem_v1'").fetchone()
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_memories'").fetchone()
            if done:
                return
            db.row_factory = sqlite3.Row
            rows = db.execute('SELECT * FROM agent_memories').fetchall() if exists else []
        with self.backend() as store:
            for row in rows:
                value = dict(row)
                identity, scope = str(UUID(value.pop('id'))), value.pop('scope')
                if store.get(namespace(scope), identity) is None:
                    store.put(namespace(scope), identity, value)
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR IGNORE INTO mini_memory_migrations VALUES ('langmem_v1')")

    def manage(self, scope, action, content, memory_id, source_thread, source_turn):
        if not self.policy.enabled:
            raise ValueError('Memory is disabled')
        if action not in {'create', 'update', 'delete'}:
            raise ValueError('action must be create, update or delete')
        content = content.strip()
        if action != 'delete' and not 1 <= len(content) <= self.policy.max_chars:
            raise ValueError('content exceeds configured length limit')
        if action != 'delete' and re.search(
            r'(?i)(?:password|api[_ -]?key|secret|token|密码|密钥)\s*[:=：]\s*\S+|sk-[a-zA-Z0-9_-]{12,}|-----BEGIN .*PRIVATE KEY', content):
            raise ValueError('疑似凭据，请勿存入记忆')
        self.prune(scope)
        ns = namespace(scope)
        with self.backend() as store:
            identity = str(UUID(memory_id)) if memory_id else None
            old = store.get(ns, identity) if identity else None
            if action != 'create' and old is None:
                return {'status': 'not_found'}
            if action == 'create':
                items = store.search(ns, limit=self.policy.max_items + 1)
                duplicate = next((item for item in items if item.value['content'] == content), None)
                if duplicate:
                    return {'status': 'unchanged', 'memory_id': duplicate.key}
                if len(items) >= self.policy.max_items:
                    raise ValueError('记忆容量已满，请删除不再需要的条目')
            # Enrich within LangMem's single write, so a crash cannot lose metadata.
            class SourcedStore(SqliteStore):
                written_key = identity

                def put(bound, namespace, key, value, *args, **kwargs):
                    now = datetime.now(timezone.utc).isoformat()
                    payload = {**value, 'source_thread': source_thread,
                               'source_turn': source_turn,
                               'created_at': old.value['created_at'] if old else now,
                               'updated_at': now}
                    super().put(namespace, key, payload, *args, **kwargs)
                    bound.written_key = key

            sourced = SourcedStore(store.conn)
            memory_tool = create_manage_memory_tool(ns, store=sourced)
            memory_tool.invoke({'action': action, 'content': content or None,
                                'id': identity if action != 'create' else None})
            identity = sourced.written_key
        return {'status': action, 'memory_id': identity}

    @staticmethod
    def _view(item):
        return {'id': item.key, **item.value}

    def list(self, scope, offset=0, limit=50):
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError('Invalid pagination')
        self.prune(scope)
        with self.backend() as store:
            items = store.search(namespace(scope), limit=self.policy.max_items + 1)
        items.sort(key=lambda item: (item.value.get('updated_at', ''), item.key), reverse=True)
        return [self._view(item) for item in items[offset:offset + limit]]

    def search(self, scope, query, limit=5):
        if not self.policy.enabled:
            return []
        if not 1 <= limit <= 10 or len(query) > 2000:
            raise ValueError('limit must be 1–10; query at most 2000 characters')
        self.prune(scope)
        with self.backend() as store:
            search = create_search_memory_tool(namespace(scope), store=store)
            items = json.loads(search.invoke({'query': query, 'limit': self.policy.max_items}))
        # SQLite without an embedding index is a document store. Keep literal filtering explicit.
        terms = set(re.findall(r'[a-z0-9_]+', query.lower()))
        for word in re.findall(r'[\u4e00-\u9fff]+', query):
            terms.update(word[i:i + 2] for i in range(max(1, len(word) - 1)))
        if not terms and query.strip():
            terms = {query.lower().strip()}
        ranked = []
        for item in items:
            value = item['value']
            hits = sum(term in value['content'].lower() for term in terms)
            if query.strip() and not hits:
                continue
            age = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(value['updated_at'])).total_seconds() / 86400)
            score = hits * 2 ** (-age / self.policy.half_life_days)
            ranked.append((score, value['updated_at'], {'id': item['key'], **value}))
        ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
        return [row[2] for row in ranked[:limit]]

    def recall(self, scope, query):
        if not self.policy.enabled:
            return []
        merged = self.search(scope, query, self.policy.recall_limit) + self.list(scope, limit=self.policy.recall_limit)
        return list({item['id']: item for item in merged}.values())[:self.policy.recall_limit]

    def clear(self, scope):
        with self.backend() as store:
            items = store.search(namespace(scope), limit=self.policy.max_items + 1)
            for item in items:
                store.delete(namespace(scope), item.key)
        return len(items)

    def prune(self, scope):
        if not self.policy.retention_days:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=self.policy.retention_days)).isoformat()
        with self.backend() as store:
            items = store.search(namespace(scope), limit=self.policy.max_items + 1)
            stale = [item for item in items if item.value['updated_at'] < cutoff]
            for item in stale:
                store.delete(namespace(scope), item.key)
        return len(stale)


def create_memory_tools(store: MemoryStore, turn_provider):
    """Compatibility/policy facade; operations execute real LangMem tools internally."""
    @tool
    def manage_memory(action: str, content: str, memory_id: str, config: RunnableConfig) -> dict:
        """仅在用户明确要求记住、更正、忘记时管理记忆。action=create/update/delete；新建ID留空，删除内容留空。"""
        try:
            return store.manage(memory_scope(config), action, content, memory_id,
                                str(config.get('configurable', {}).get('thread_id', '')), turn_provider())
        except ValueError as error:
            return {'status': 'invalid', 'error': str(error)}

    @tool
    def search_memory(query: str, config: RunnableConfig) -> list[dict]:
        """检索当前身份下的长期记忆；空查询列出最近条目。记忆不是实时数据证据。"""
        try:
            return store.search(memory_scope(config), query)
        except ValueError as error:
            return [{'status': 'invalid', 'error': str(error)}]
    return [manage_memory, search_memory]
