import json

import httpx

from betterchatbi.query.value_retrieval import ElasticsearchValueIndex, LocalValueIndex, ValueHit


def test_values_keep_original_spelling_and_respect_independent_mentions():
    district = ValueHit("schools", "District", "Alameda Unified")
    county = ValueHit("schools", "County", "Alameda")
    product = ValueHit("Products", "product_name", "book-6491")
    state = ValueHit("Customers", "state", "NY")
    schools = LocalValueIndex([district, county])
    orders = LocalValueIndex([product, state])

    assert schools.search([], "查 alameda unified 的学校") == [district]
    assert schools.search([], "分别查 Alameda 和 Alameda Unified") == [district, county]
    assert schools.search(["Alameda Unified"], "查这个学区的学校") == [district]
    assert orders.search([], "查询book6491") == [product]
    assert orders.search([], "New York City 有多少客户") == []
    assert orders.search(["NY"], "纽约州客户数") == [state]


def test_elasticsearch_indexes_each_source_and_uses_the_same_matching(monkeypatch):
    indexed = {}

    def respond(request):
        _, index, *operation = request.url.path.split("/")
        if request.method == "HEAD":
            return httpx.Response(200 if index in indexed else 404)
        if request.method == "PUT":
            assert json.loads(request.content)["mappings"]["properties"]["key"] == {"type": "keyword"}
            indexed[index] = {}
        elif operation == ["_bulk"]:
            assert request.headers["content-type"] == "application/x-ndjson"
            assert request.content.endswith(b"\n")
            lines = list(map(json.loads, request.content.splitlines()))
            for action, row in zip(lines[::2], lines[1::2]):
                indexed[index][action["index"]["_id"]] = row
            return httpx.Response(200, json={"errors": False})
        elif operation == ["_count"]:
            return httpx.Response(200, json={"count": len(indexed[index])})
        elif operation == ["_search"]:
            inner = json.loads(request.content)
            terms = inner["query"]["terms"]["key"]
            matches = [
                {"_source": {name: row[name] for name in inner["_source"]}, "sort": [row["row_id"]]}
                for row in indexed[index].values() if row["key"] in terms
            ]
            return httpx.Response(200, json={"hits": {"hits": matches}})
        return httpx.Response(200, json={})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(httpx, "request", client.request)
        district = ValueHit("schools", "District", "Alameda Unified")
        order = ValueHit("Orders", "order_status", "Shipped")
        endpoint = "http://elasticsearch.test"
        schools = ElasticsearchValueIndex(endpoint, "california_schools", [district])
        orders = ElasticsearchValueIndex(endpoint, "tracking_orders", [order])
        same_schools = ElasticsearchValueIndex(endpoint, "california_schools", [district])

        assert same_schools.index == schools.index != orders.index
        assert schools.search([], "alameda unified有多少学校") == [district]
        assert orders.search([], "alameda unified有多少学校") == []
        assert orders.search(["Shipped"], "已发货订单") == [order]
