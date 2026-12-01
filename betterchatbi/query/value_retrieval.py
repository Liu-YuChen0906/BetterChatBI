"""Index distinct dimension values with their exact table and column identifiers."""

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from itertools import islice
from pathlib import Path
from typing import Protocol

import httpx


MAX_VALUE_LENGTH = 160
MAX_VALUE_TOKENS = 16
MAX_HITS_PER_FIELD = 5
TOKENS = re.compile(r"[\u3400-\u9fff]|[^\W_\u3400-\u9fff]+", re.UNICODE)


def _tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"(?<=[a-z])[-_\u2010-\u2015](?=[0-9])", "", text)
    return TOKENS.findall(text)


@dataclass(frozen=True)
class ValueHit:
    table: str
    column: str
    value: str


class ValueIndex(Protocol):
    def search(self, terms: list[str], question: str) -> list[ValueHit]: ...


def read_sqlite_values(path: Path, dimensions: dict[str, list[str]]) -> list[ValueHit]:
    """Read only the explicitly configured fields, preserving verbatim SQLite values."""
    hits = []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
        for table, columns in dimensions.items():
            if table not in tables:
                raise ValueError(f"取值召回配置中的表不存在：{table}")
            available = {row[0] for row in connection.execute("SELECT name FROM pragma_table_info(?)", (table,))}
            for column in dict.fromkeys(columns):
                if column not in available:
                    raise ValueError(f"取值召回配置中的字段不存在：{table}.{column}")
                table_sql = '"' + table.replace('"', '""') + '"'
                column_sql = '"' + column.replace('"', '""') + '"'
                rows = connection.execute(
                    f"SELECT DISTINCT {column_sql} COLLATE BINARY FROM {table_sql} "
                    f"WHERE typeof({column_sql}) = 'text' "
                    f"AND length({column_sql}) BETWEEN 1 AND ? ORDER BY 1",
                    (MAX_VALUE_LENGTH,),
                )
                for (value,) in rows:
                    tokens = _tokens(value)
                    if 0 < len(tokens) <= MAX_VALUE_TOKENS:
                        hits.append(ValueHit(table, column, value))
    return hits


def _query_keys(terms: list[str], question: str) -> dict[str, list[tuple[int, int, int, int]]]:
    keys = defaultdict(list)
    for index, text in enumerate([question, *terms[:16]]):
        tokens = _tokens(text[:2000] if index == 0 else text[:MAX_VALUE_LENGTH])
        for start in range(len(tokens)):
            for end in range(start + 1, min(len(tokens), start + MAX_VALUE_TOKENS) + 1):
                key = " ".join(tokens[start:end])
                explicit = index > 0 and start == 0 and end == len(tokens)
                if len(key) < 3 and not explicit:
                    continue
                priority = 3 if explicit else 2 if index == 0 else 1
                keys[key].append((index, start, end, priority))
    return keys


def _rank(matches: list[ValueHit], keys: dict[str, list[tuple[int, int, int, int]]]) -> list[ValueHit]:
    by_key: dict[str, set[ValueHit]] = defaultdict(set)
    for hit in matches:
        by_key[" ".join(_tokens(hit.value))].add(hit)

    # Suppress a shorter value only at occurrences covered by a longer match.
    # An independent mention of "Alameda" is still available alongside "Alameda Unified".
    coverage: dict[tuple[int, int], int] = defaultdict(int)
    retained = []
    for key in sorted(by_key, key=lambda item: (-item.count(" "), item)):
        locations = keys[key]
        priorities = [priority for text, start, end, priority in locations if coverage[text, start] < end]
        if priorities:
            retained.append((max(priorities), key))
        for text, start, end, _ in locations:
            for position in range(start, end):
                coverage[text, position] = max(end, coverage[text, position])

    results = []
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for _, key in sorted(retained, key=lambda item: (-item[0], -item[1].count(" "), -len(item[1]), item[1])):
        for hit in sorted(by_key[key], key=lambda item: (item.table, item.column, item.value)):
            field = (hit.table, hit.column)
            if counts[field] < MAX_HITS_PER_FIELD:
                counts[field] += 1
                results.append(hit)
    return results


class LocalValueIndex:
    def __init__(self, hits: list[ValueHit]):
        self.by_key: dict[str, list[ValueHit]] = defaultdict(list)
        for hit in hits:
            self.by_key[" ".join(_tokens(hit.value))].append(hit)

    def search(self, terms: list[str], question: str) -> list[ValueHit]:
        keys = _query_keys(terms, question)
        return _rank([hit for key in keys for hit in self.by_key.get(key, ())], keys)


class ElasticsearchValueIndex:
    """Use a source-specific index with immutable contents and idempotent bulk writes."""

    def __init__(self, url: str, source: str, hits: list[ValueHit], *, api_key: str = ""):
        self.url = url.rstrip("/")
        self.headers = {"Authorization": f"ApiKey {api_key}"} if api_key else {}
        digest = hashlib.sha256(b"v1")
        for hit in hits:
            digest.update(json.dumps(asdict(hit), sort_keys=True).encode())
        self.index = f"betterchatbi-values-{source}-{digest.hexdigest()[:24]}"
        if self._request("HEAD").is_success:
            if self._request("GET", "/_count").json()["count"] == len(hits):
                return
        else:
            created = self._request(
                "PUT",
                payload={"mappings": {"dynamic": False, "properties": {
                    "key": {"type": "keyword"},
                    "row_id": {"type": "integer"},
                }}},
                allowed=(400,),
            )
            if created.status_code == 400 and created.json()["error"]["type"] != "resource_already_exists_exception":
                created.raise_for_status()
        records = iter(enumerate(hits))
        while batch := list(islice(records, 500)):
            lines = []
            for row_id, hit in batch:
                lines.append(json.dumps({"index": {"_id": str(row_id)}}))
                lines.append(json.dumps({
                    **asdict(hit), "key": " ".join(_tokens(hit.value)), "row_id": row_id,
                }, ensure_ascii=False))
            response = self._request("POST", "/_bulk", ndjson="\n".join(lines) + "\n").json()
            if response.get("errors"):
                raise RuntimeError("Elasticsearch 字段取值索引批量写入失败。")
        self._request("POST", "/_refresh")

    def _request(self, method, suffix="", *, payload=None, ndjson=None, allowed=()):
        headers = dict(self.headers)
        if ndjson is not None:
            headers["Content-Type"] = "application/x-ndjson"
        response = httpx.request(
            method, f"{self.url}/{self.index}{suffix}", headers=headers,
            json=payload, content=ndjson.encode() if ndjson is not None else None, timeout=10,
        )
        if response.status_code not in allowed and not (method == "HEAD" and response.status_code == 404):
            response.raise_for_status()
        return response

    def search(self, terms: list[str], question: str) -> list[ValueHit]:
        keys = _query_keys(terms, question)
        if not keys:
            return []
        body = {
            "query": {"terms": {"key": list(keys)}},
            "_source": ["table", "column", "value"],
            "size": 500,
            "sort": [{"row_id": "asc"}],
        }
        hits = []
        while True:
            documents = self._request("POST", "/_search", payload=body).json()["hits"]["hits"]
            hits.extend(ValueHit(**document["_source"]) for document in documents)
            if len(documents) < body["size"]:
                return _rank(hits, keys)
            body["search_after"] = documents[-1]["sort"]
