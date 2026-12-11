"""SearXNG installed as ai-serve's extension (service `searxng`) but not running: the search plugin asks the gateway
(AI_SERVE_URL, which ai-serve gives every app) to start it and waits for it, at most START_WAIT_S. No extension, or
one not set up: remembered for a while, the search goes to Wikipedia. A SEARXNG_URL the owner set elsewhere is never
started from here."""
import httpx
import pytest

from search_plugin import searxng as S


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(S, "_no_extension_until", 0.0)
    monkeypatch.setattr(S, "START_WAIT_S", 0.3)
    monkeypatch.setattr(S, "POLL_S", 0.01)
    monkeypatch.setenv("AI_SERVE_URL", "http://127.0.0.1:8030")
    monkeypatch.delenv("SEARXNG_URL", raising=False)


def world(start_status=200, comes_up_after=2):
    seen = {"start": 0, "health": 0}

    def handler(request):
        if request.url.port == 8030:
            assert request.method == "POST" and request.url.path == "/api/services/searxng/start"
            seen["start"] += 1
            return httpx.Response(start_status, json={"status": "starting"})
        assert request.url.path == "/healthz"
        seen["health"] += 1
        if comes_up_after is not None and seen["health"] >= comes_up_after:
            return httpx.Response(200, text="OK")
        raise httpx.ConnectError("refused")
    return httpx.MockTransport(handler), seen


async def test_the_gateway_starts_it_and_the_plugin_waits():
    transport, seen = world()
    assert await S.start_through_ai_serve(transport=transport) is True
    assert seen["start"] == 1 and seen["health"] >= 2


async def test_no_extension_is_remembered():
    transport, seen = world(start_status=404, comes_up_after=None)
    assert await S.start_through_ai_serve(transport=transport) is False
    assert await S.start_through_ai_serve(transport=transport) is False
    assert seen["start"] == 1


async def test_an_extension_not_set_up_counts_as_none():
    transport, seen = world(start_status=409, comes_up_after=None)
    assert await S.start_through_ai_serve(transport=transport) is False


async def test_it_never_comes_up_within_the_wait():
    transport, seen = world(comes_up_after=None)
    assert await S.start_through_ai_serve(transport=transport) is False
    assert await S.start_through_ai_serve(transport=transport) is False     # not waited for again at once
    assert seen["start"] == 1


async def test_an_own_searxng_url_is_never_started(monkeypatch):
    monkeypatch.setenv("SEARXNG_URL", "http://search.example:8080")
    transport, seen = world()
    assert await S.start_through_ai_serve(transport=transport) is False and seen["start"] == 0


async def test_outside_ai_serve_nothing_is_asked(monkeypatch):
    monkeypatch.delenv("AI_SERVE_URL")
    transport, seen = world()
    assert await S.start_through_ai_serve(transport=transport) is False and seen["start"] == 0


async def test_the_gateway_down_is_no_error():
    def handler(request):
        raise httpx.ConnectError("no gateway")
    assert await S.start_through_ai_serve(transport=httpx.MockTransport(handler)) is False
