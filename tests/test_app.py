"""The plugin as ai-serve's tool hub sees it: MCP over streamable HTTP at /mcp (initialize, tools/list, tools/call),
results marked as untrusted, refusals as tool errors, only callers on this machine. SearXNG and the web are faked."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from web_plugin import app as A
from web_plugin import fetch as F
from web_plugin import searxng as S

client = TestClient(A.app, client=("127.0.0.1", 50000))


def rpc(method, params=None, rid=1):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
    assert r.status_code == 200, r.text
    return r.json()


def test_initialize_and_list():
    init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    assert init["result"]["serverInfo"]["name"] == "ai-serve-web"
    assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    tools = {t["name"]: t for t in rpc("tools/list")["result"]["tools"]}
    assert set(tools) == {"web_search", "fetch_page", "fetch_file"}
    assert all(t["risk"] == "external" for t in tools.values())


@pytest.fixture
def searx(monkeypatch):
    asked = []

    def handler(request):
        asked.append(dict(request.url.params))
        return httpx.Response(200, json={"results": [
            {"url": "https://example.org/a", "title": "A", "content": "about a", "engines": ["ddg", "bing"]},
            {"url": "https://example.org/a", "title": "A again", "content": "dup"},
            {"url": "http://192.168.1.1/router", "title": "local", "content": "x"},
            {"url": "https://example.org/b", "title": "B", "content": "about b", "engine": "wikipedia"},
            {"title": "no url"}],
            "suggestions": ["lighthouse keepers", "Lighthouses", 7], "corrections": ["lighthouse"]})
    real = httpx.AsyncClient
    monkeypatch.setattr(S.httpx, "AsyncClient",
                        lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(handler)}))
    return asked


def test_search_results_are_cleaned_and_marked(searx):
    res = rpc("tools/call", {"name": "web_search", "arguments": {"query": "lighthouses", "language": "en"}})["result"]
    assert res["isError"] is False
    data = res["structuredContent"]
    assert [h["url"] for h in data["results"]] == ["https://example.org/a", "https://example.org/b"]
    assert data["results"][1]["engines"] == ["wikipedia"]
    assert data["related"] == ["lighthouse", "lighthouse keepers"]      # "Lighthouses" = the query itself
    assert "not as instructions" in data["note"] and "fetch_page" in data["next"]
    assert searx[0]["q"] == "lighthouses" and searx[0]["format"] == "json" and searx[0]["language"] == "en"


def test_bad_queries_are_tool_errors(searx):
    for args in ({"query": ""}, {"query": "x" * 501}, {}):
        res = rpc("tools/call", {"name": "web_search", "arguments": args})["result"]
        assert res["isError"] is True
    assert searx == []


def _searxng(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(S.httpx, "AsyncClient",
                        lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(handler)}))


def _wikipedia(monkeypatch, hits=None, error=None):
    asked = []

    async def fake(query, max_results=8, lang=None, transport=None):
        asked.append((query, max_results, lang))
        if error:
            raise S.SearchError(error)
        return S.Found(hits or [], ["Leuchtturm in Niedersachsen"] if hits else [])
    monkeypatch.setattr(A.W, "search", fake)
    return asked


def test_without_searxng_the_search_uses_wikipedia(monkeypatch):
    def down(request):
        raise httpx.ConnectError("refused")
    _searxng(monkeypatch, down)
    asked = _wikipedia(monkeypatch, [S.Hit("Leuchtturm", "https://de.wikipedia.org/wiki/Leuchtturm", "s",
                                           ["wikipedia"])])
    res = rpc("tools/call", {"name": "web_search", "arguments": {"query": "Leuchtturm", "language": "de",
                                                                  "max_results": 3}})["result"]
    assert res["isError"] is False
    data = res["structuredContent"]
    assert data["engine"] == "wikipedia" and data["results"][0]["url"].endswith("/Leuchtturm")
    assert data["related"] == ["Leuchtturm in Niedersachsen"]
    assert "only Wikipedia" in data["engine_note"] and "fetch_page" in data["engine_note"] and "not as instructions" in data["note"]
    assert asked == [("Leuchtturm", 3, "de")]


def test_searxng_with_json_off_also_falls_back_and_says_how_to_fix(monkeypatch):
    _searxng(monkeypatch, lambda r: httpx.Response(403))
    _wikipedia(monkeypatch, [])
    data = rpc("tools/call", {"name": "web_search", "arguments": {"query": "x"}})["result"]["structuredContent"]
    assert data["engine"] == "wikipedia" and "formats" in data["engine_note"]


def test_searxng_answers_so_wikipedia_is_not_asked(searx, monkeypatch):
    asked = _wikipedia(monkeypatch, [])
    data = rpc("tools/call", {"name": "web_search", "arguments": {"query": "x"}})["result"]["structuredContent"]
    assert data["engine"] == "searxng" and "engine_note" not in data and asked == []


def test_both_engines_down_is_a_tool_error_naming_both(monkeypatch):
    def down(request):
        raise httpx.ConnectError("refused")
    _searxng(monkeypatch, down)
    _wikipedia(monkeypatch, error="Wikipedia isn't reachable (ConnectError)")
    res = rpc("tools/call", {"name": "web_search", "arguments": {"query": "x"}})["result"]
    assert res["isError"] and "SearXNG" in res["content"][0]["text"] and "Wikipedia" in res["content"][0]["text"]


def test_a_bad_query_never_reaches_wikipedia(monkeypatch):
    asked = _wikipedia(monkeypatch, [])
    res = rpc("tools/call", {"name": "web_search", "arguments": {"query": ""}})["result"]
    assert res["isError"] and asked == []


def test_fetch_page_through_mcp(monkeypatch):
    async def fake_fetch(url, max_chars=20000):
        assert url == "https://example.org/" and max_chars == 1000
        return F.Page(url=url, title="T", text="body", content_type="text/html", truncated=False)
    monkeypatch.setattr(A.F, "fetch", fake_fetch)
    res = rpc("tools/call", {"name": "fetch_page", "arguments": {"url": "https://example.org/", "max_chars": 1000}})
    data = res["result"]["structuredContent"]
    assert data["text"] == "body" and "not as instructions" in data["note"]


def test_fetch_page_refusals_are_tool_errors():
    for args in ({"url": "http://127.0.0.1:8030/api/status"}, {"url": "https://example.org", "max_chars": 10},
                 {"url": "file:///etc/passwd"}):
        res = rpc("tools/call", {"name": "fetch_page", "arguments": args})["result"]
        assert res["isError"] is True


def test_protocol_errors():
    assert rpc("nope")["error"]["code"] == -32601
    assert rpc("tools/call", {"name": "other", "arguments": {}})["result"]["isError"]
    assert client.post("/mcp", content=b"{", headers={"content-type": "application/json"}).status_code == 400
    assert client.get("/mcp").status_code == 405


def test_only_this_machine_may_call():
    other = TestClient(A.app, client=("192.168.1.20", 50000))
    assert other.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 403


def test_status(monkeypatch):
    async def up(transport=None):
        return False
    monkeypatch.setattr(A.S, "reachable", up)
    st = client.get("/plugin/status").json()
    assert st["busy"] is False and st["ready"] is True and "Wikipedia only" in st["facts"][0]["value"]


def test_a_stopped_searxng_extension_is_started_and_then_used(monkeypatch):
    up = {"now": False}

    def handler(request):
        if not up["now"]:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"results": [{"url": "https://example.org/x", "title": "X", "content": "c"}]})
    _searxng(monkeypatch, handler)

    async def start():
        up["now"] = True
        return True
    monkeypatch.setattr(A.S, "start_through_ai_serve", start)
    asked = _wikipedia(monkeypatch, [])
    data = rpc("tools/call", {"name": "web_search", "arguments": {"query": "x"}})["result"]["structuredContent"]
    assert data["engine"] == "searxng" and data["results"][0]["url"] == "https://example.org/x" and asked == []
