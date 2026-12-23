import asyncio
import json

import httpx

from staleguard.config import Settings
from staleguard.models import Category
from staleguard.search import TavilyClient

RESULT = {"title": "Docs", "url": "https://example.com/docs", "content": "v2 is out."}


def run(coro):
    return asyncio.run(coro)


def _client(responder):
    """TavilyClient over a mock transport; returns (client, list of request bodies seen)."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        return responder(body)

    s = Settings(mode="live", tavily_api_key="tvly-test")
    return TavilyClient(s, httpx.AsyncClient(transport=httpx.MockTransport(handler))), seen


def test_results_are_cached_per_query():
    t, seen = _client(lambda body: httpx.Response(200, json={"results": [RESULT]}))
    trace = []
    first = run(t.search("Widget price", Category.PRICING, trace))
    second = run(t.search("  widget PRICE ", Category.PRICING, trace))
    assert first == second == [RESULT]
    assert len(seen) == 1
    assert [e.cached for e in trace] == [False, True]
    assert trace[0].served_by == "tavily" and not trace[0].error


def test_include_domains_and_topic():
    t, seen = _client(lambda body: httpx.Response(200, json={"results": []}))
    run(t.search("Acme CEO", Category.COMPANY_INFO, [], include_domains=["acme.com"]))
    run(t.search("Speed of light", Category.STABLE, []))
    assert seen[0]["include_domains"] == ["acme.com"]
    assert seen[0]["include_domains_mode"] == "prefer"
    assert seen[0]["topic"] == "news"
    assert seen[1]["topic"] == "general"
    assert "start_date" not in seen[1] and "include_domains" not in seen[1]


def test_bad_request_retries_without_date_filter():
    def responder(body):
        if "start_date" in body:
            return httpx.Response(400, json={"detail": "bad date"})
        return httpx.Response(200, json={"results": [RESULT]})

    t, seen = _client(responder)
    trace = []
    assert run(t.search("GDP growth", Category.STATISTIC, trace)) == [RESULT]
    assert len(seen) == 2
    assert "start_date" in seen[0] and "start_date" not in seen[1]
    assert not trace[0].error


def test_http_error_is_traced_and_not_cached():
    t, seen = _client(lambda body: httpx.Response(500, text="boom"))
    trace = []
    assert run(t.search("Widget price", Category.PRICING, trace)) == []
    assert run(t.search("Widget price", Category.PRICING, trace)) == []
    assert len(seen) == 2
    assert "500" in trace[0].error and trace[0].latency_ms >= 0


def test_invalid_json_is_traced():
    t, _ = _client(lambda body: httpx.Response(200, text="not json"))
    trace = []
    assert run(t.search("Widget price", Category.PRICING, trace)) == []
    assert trace[0].error


def test_default_client_and_aclose():
    t = TavilyClient(Settings(mode="live", tavily_api_key="tvly-test"))
    assert isinstance(t._client, httpx.AsyncClient)
    run(t.aclose())
    assert t._client.is_closed
