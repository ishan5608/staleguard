"""Offline tests for the less-travelled branches of staleguard/server.py."""
import httpx
import pytest
from fastapi.testclient import TestClient

from staleguard import server
from staleguard.config import Settings
from staleguard.pipeline import StaleGuard
from tests.test_staleguard import DEMO

REAL_ASYNC_CLIENT = httpx.AsyncClient


def _client(monkeypatch, handler=None, mode="live"):
    """TestClient over a guard in `mode`; outbound httpx calls go to `handler`."""
    guard = StaleGuard(Settings(mode="offline"))
    guard.mode = mode  # offline machinery, live-mode routes
    monkeypatch.setattr(server, "guard", guard)
    if handler:
        monkeypatch.setattr(server.httpx, "AsyncClient",
                            lambda **kw: REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kw))
    return TestClient(server.app)


def _raise(request):
    raise httpx.ConnectError("refused", request=request)


@pytest.mark.parametrize("handler,expected", [
    (lambda r: httpx.Response(200), "up"),
    (lambda r: httpx.Response(503), "status 503"),
    (_raise, "unreachable"),
])
def test_health_reports_gateway_in_live_mode(monkeypatch, handler, expected):
    body = _client(monkeypatch, handler).get("/api/health").json()
    assert body["mode"] == "live" and body["bifrost"] == expected


def test_demo_and_samples_without_example_files(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "ROOT", tmp_path / "pkg")
    monkeypatch.setattr(server, "_SAMPLES", tmp_path / "missing.json")
    c = _client(monkeypatch, mode="offline")
    assert c.get("/api/demo").json()["answer"] == ""
    assert c.get("/api/samples").json() == []


def test_stream_surfaces_pipeline_errors(monkeypatch):
    async def broken(req):
        yield {"type": "stage", "stage": "extract"}
        raise RuntimeError("boom")

    c = _client(monkeypatch, mode="offline")
    monkeypatch.setattr(server.guard, "check_stream", broken)
    with c.stream("POST", "/api/check/stream", json={"answer": "x"}) as r:
        body = "".join(r.iter_text())
    assert "event: stage" in body and "event: error" in body and '"message": "boom"' in body


def test_lifespan_closes_guard(monkeypatch):
    closed = []

    async def aclose():
        closed.append(True)

    c = _client(monkeypatch, mode="offline")
    monkeypatch.setattr(server.guard, "aclose", aclose)
    with c:
        pass
    assert closed == [True]


def test_guarded_completion_rejects_streaming(monkeypatch):
    c = _client(monkeypatch)
    r = c.post("/v1/chat/completions", json={"model": "m", "messages": [], "stream": True})
    assert r.status_code == 400


@pytest.mark.parametrize("upstream,expected", [
    (httpx.Response(429, json={"error": "rate limited"}), {"error": "rate limited"}),
    (httpx.Response(502, text="bad gateway"), {"error": "bad gateway"}),
])
def test_guarded_completion_relays_upstream_errors(monkeypatch, upstream, expected):
    r = _client(monkeypatch, lambda req: upstream).post("/v1/chat/completions",
                                                         json={"model": "m", "messages": []})
    assert r.status_code == upstream.status_code and r.json() == expected


def test_guarded_completion_audits_and_replaces_answer(monkeypatch):
    seen = []

    def bifrost(request):
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": DEMO}}]})

    c = _client(monkeypatch, bifrost)
    r = c.post("/v1/chat/completions", headers={"x-bf-vk": "sk-bf-demo"}, json={
        "model": "m", "messages": [{"role": "user", "content": "Which stack?"}],
        "staleguard": {"knowledge_date": "2024-06", "replace_with_refreshed": True}})
    assert r.status_code == 200
    data = r.json()
    assert seen[0].headers["x-bf-vk"] == "sk-bf-demo" and b"staleguard" not in seen[0].content
    assert data["staleguard"]["question"] == "Which stack?" and "answer" not in data["staleguard"]
    assert data["choices"][0]["message"]["content"] == data["staleguard"]["refreshed_answer"] != DEMO
    assert r.headers["X-StaleGuard-Grade"] == data["staleguard"]["grade"] == "Stale"
