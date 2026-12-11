"""Web search through a SearXNG instance (a metasearch engine you run yourself: no API key, no account; it asks
several search engines and merges their results). The owner points SEARXNG_URL at it (default
http://127.0.0.1:8888); its JSON output must be switched on (`search: formats: [html, json]` in its settings.yml).
Tests: tests/test_searxng.py."""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from typing import List, Optional

import httpx

from search_plugin import url_policy as P

TIMEOUT_S = 20.0
MAX_RESULTS = 20
DEFAULT_URL = "http://127.0.0.1:8888"
START_WAIT_S = 30.0           # SearXNG loads its engines at start: a few seconds
POLL_S = 0.5
NO_EXTENSION_S = 300.0        # after "no such service" / "not set up", ask the gateway again only after this
_no_extension_until = 0.0


class SearchError(Exception):
    pass


class EngineUnavailable(SearchError):
    """The engine can't answer (not running, JSON off, an error status) -- web_search then tries Wikipedia."""


class NotRunning(EngineUnavailable):
    """Nothing answers at SEARXNG_URL -- maybe the SearXNG extension, not started yet (start_through_ai_serve)."""


@dataclass
class Hit:
    title: str
    url: str
    snippet: str
    engines: List[str]


@dataclass
class Found:
    hits: List[Hit]
    related: List[str] = field(default_factory=list)   # further search terms for a follow-up search


MAX_RELATED = 15


def base_url() -> str:
    return (os.environ.get("SEARXNG_URL") or DEFAULT_URL).rstrip("/")


async def search(query: str, max_results: int = 8, language: Optional[str] = None,
                 transport: Optional[httpx.AsyncBaseTransport] = None) -> Found:
    """`related`: SearXNG's corrections and the suggestions its engines return, as further search terms."""
    query = (query or "").strip()
    if not query or len(query) > 500:
        raise SearchError("query: 1 to 500 characters")
    max_results = max(1, min(int(max_results), MAX_RESULTS))
    params = {"q": query, "format": "json", "pageno": 1, "safesearch": 1}
    if language:
        params["language"] = language
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=TIMEOUT_S, transport=transport) as c:
            r = await c.get(f"{base_url()}/search", params=params)
    except httpx.HTTPError as e:
        raise NotRunning(f"the search engine at {base_url()} isn't reachable ({type(e).__name__}) -- is SearXNG "
                          "running? (README: Search engine)")
    if r.status_code == 403:
        raise EngineUnavailable("SearXNG refused JSON -- switch it on in its settings.yml: search: formats: [html, json]")
    if r.status_code != 200:
        raise EngineUnavailable(f"the search engine answered {r.status_code}")
    try:
        body = r.json()
    except ValueError:
        raise EngineUnavailable("the search engine's answer is not JSON")
    body = body if isinstance(body, dict) else {}
    results = body.get("results") if isinstance(body.get("results"), list) else []
    hits, seen = [], set()
    for item in results:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            continue
        url = item["url"]
        try:
            P.check_url(url)             # only results fetch_page could open
        except P.UrlRefused:
            continue
        if url in seen:
            continue
        seen.add(url)
        engines = item.get("engines") if isinstance(item.get("engines"), list) else [item.get("engine")]
        hits.append(Hit(title=str(item.get("title") or "")[:300], url=url,
                        snippet=str(item.get("content") or "")[:600],
                        engines=[str(e) for e in engines if e][:5]))
        if len(hits) >= max_results:
            break
    related, taken = [], {query.lower()}
    for key in ("corrections", "suggestions"):
        for term in body.get(key) if isinstance(body.get(key), list) else []:
            if isinstance(term, str) and term.strip() and term.strip().lower() not in taken:
                taken.add(term.strip().lower())
                related.append(term.strip()[:200])
    return Found(hits, related[:MAX_RELATED])


async def reachable(transport: Optional[httpx.AsyncBaseTransport] = None) -> bool:
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=3.0, transport=transport) as c:
            return (await c.get(f"{base_url()}/healthz")).status_code == 200
    except httpx.HTTPError:
        return False


async def start_through_ai_serve(transport: Optional[httpx.AsyncBaseTransport] = None) -> bool:
    """SearXNG installed as ai-serve's extension (github.com/geonom/ai-serve-searxng, service id `searxng`) but not
    running: ask the gateway (AI_SERVE_URL, given to every app it starts) to start it, then wait until it answers.
    True once it does. Only for the default address -- a SEARXNG_URL the owner set elsewhere is theirs to run. "No
    such service", "not set up" and a start that doesn't answer within START_WAIT_S are remembered for
    NO_EXTENSION_S, so a search without a working extension doesn't ask the gateway (or wait) every time."""
    global _no_extension_until
    gateway = (os.environ.get("AI_SERVE_URL") or "").rstrip("/")
    if not gateway or base_url() != DEFAULT_URL or time.monotonic() < _no_extension_until:
        return False
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=10.0, transport=transport) as c:
            r = await c.post(f"{gateway}/api/services/searxng/start")
    except httpx.HTTPError:
        return False
    if r.status_code == 404 or (r.status_code == 409 and "set up" in r.text):
        _no_extension_until = time.monotonic() + NO_EXTENSION_S
        return False
    if r.status_code not in (200, 409):          # 409 also: already starting / its port already taken
        return False
    deadline = time.monotonic() + START_WAIT_S
    while time.monotonic() < deadline:
        if await reachable(transport=transport):
            return True
        await asyncio.sleep(POLL_S)
    _no_extension_until = time.monotonic() + NO_EXTENSION_S     # e.g. a clone whose setup.sh never ran
    return False
