"""Search in Wikipedia through its official API -- the search that works without any setup (no key, no account, no
engine to install). Wikimedia allows automated use when the client names itself (User-Agent policy); the answers are
only Wikipedia articles, not the whole web. For the whole web: SearXNG (README: Search engine).

The language becomes part of the host name (<lang>.wikipedia.org), so only plain language codes pass (`de`, `en`,
`zh-yue`); anything else falls back to the default (WIKIPEDIA_LANGUAGE, else en). Tests: tests/test_wikipedia.py."""
from __future__ import annotations

import html
import os
import re
from dataclasses import dataclass
from typing import List, Optional
from urllib.parse import quote

import httpx

from search_plugin.searxng import MAX_RESULTS, Found, Hit, SearchError

TIMEOUT_S = 15.0
MAX_SHORTER = 4
RELATED_FROM = 3       # categories of the first hits only: one request
MAX_RELATED = 15
MAX_CATEGORIES = 10     # room left for the sections and redirect names
USER_AGENT = "ai-serve-search/0.1 (https://github.com/geonom/ai-serve-search; searches when an agent asks)"
_CODE = re.compile(r"[a-z]{2,3}(-[a-z]{2,8})?")
_REGION = re.compile(r"([a-z]{2,3})-[a-z]{2}")
_TAG = re.compile(r"<[^>]*>")


def language(given: object) -> str:
    """A caller's language -> a Wikipedia subdomain; `de-DE` -> `de`, anything odd -> the default."""
    default = (os.environ.get("WIKIPEDIA_LANGUAGE") or "en").lower()
    if not _CODE.fullmatch(default):
        default = "en"
    if not isinstance(given, str):
        return default
    code = given.strip().lower()
    region = _REGION.fullmatch(code)
    if region:
        code = region.group(1)
    return code if _CODE.fullmatch(code) else default


def article_url(lang: str, title: str) -> str:
    return f"https://{lang}.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="/_-.,:~()")


def _plain(snippet: object) -> str:
    return html.unescape(_TAG.sub("", str(snippet or ""))).strip()[:600]


def _words(text: str) -> set:
    return {w for w in re.split(r"\W+", text.lower()) if w}


def _title_fits(title: str, query: str) -> bool:
    """Every word of the article's title is in the query: `Roter Sand` fits `Leuchtturm Roter Sand Baujahr`."""
    words = _words(title)
    return bool(words) and words <= _words(query)


@dataclass
class _Round:
    items: list                    # (title, snippet, section, redirect)
    suggestion: Optional[str] = None


def _text(value: object, limit: int = 200) -> Optional[str]:
    return _plain(value)[:limit] or None if isinstance(value, str) else None


async def _get(c: httpx.AsyncClient, code: str, params: dict) -> dict:
    try:
        r = await c.get(f"https://{code}.wikipedia.org/w/api.php",
                        params={**params, "format": "json", "formatversion": 2, "utf8": 1})
    except httpx.HTTPError as e:
        raise SearchError(f"Wikipedia isn't reachable ({type(e).__name__})")
    if r.status_code != 200:
        raise SearchError(f"Wikipedia answered {r.status_code}")
    try:
        body = r.json()
    except ValueError:
        raise SearchError("Wikipedia's answer is not JSON")
    if not isinstance(body, dict) or "error" in body or not isinstance(body.get("query"), dict):
        raise SearchError("Wikipedia refused the search")
    return body["query"]


async def _ask(c: httpx.AsyncClient, code: str, query: str, n: int) -> _Round:
    q = await _get(c, code, {"action": "query", "list": "search", "srsearch": query, "srlimit": n,
                             "srprop": "snippet|sectiontitle|redirecttitle", "srinfo": "suggestion"})
    items = []
    for item in q.get("search") or []:
        title = item.get("title") if isinstance(item, dict) else None
        if isinstance(title, str) and title.strip():
            items.append((title.strip(), _plain(item.get("snippet")), _text(item.get("sectiontitle")),
                          _text(item.get("redirecttitle"))))
    info = q.get("searchinfo") if isinstance(q.get("searchinfo"), dict) else {}
    return _Round(items, _text(info.get("suggestion"), 300))


async def _categories(c: httpx.AsyncClient, code: str, titles: List[str]) -> List[str]:
    """Visible categories of these articles, the ones most of them share first; `Kategorie:`/`Category:` dropped,
    Wikipedia's own maintenance categories left out. Errors cost nothing: no categories."""
    try:
        q = await _get(c, code, {"action": "query", "prop": "categories", "titles": "|".join(titles),
                                 "clshow": "!hidden", "cllimit": 100})
    except SearchError:
        return []
    count, order = {}, []
    for page in q.get("pages") or []:
        for cat in (page.get("categories") or []) if isinstance(page, dict) else []:
            name = cat.get("title") if isinstance(cat, dict) else None
            if not isinstance(name, str) or ":" not in name:
                continue
            name = name.split(":", 1)[1].strip()
            if not name or name.lower().startswith("wikipedia:"):
                continue
            if name not in count:
                order.append(name)
            count[name] = count.get(name, 0) + 1
    return sorted(order, key=lambda n: -count[n])        # stable: equal counts keep Wikipedia's order


async def search(query: str, max_results: int = 8, lang: object = None,
                 transport: Optional[httpx.AsyncBaseTransport] = None) -> Found:
    """Wikipedia finds articles containing every word, so a question-style query ("Roter Sand height year built")
    misses the article itself. When no title in the answer fits the query, the query is shortened from the end, one
    word at a time (at most MAX_SHORTER more requests), until one does; that answer comes first. A query finding
    nothing at all is retried once with Wikipedia's spelling suggestion.

    `related`: further search terms for a model to search on -- the suggestion, the sections and redirect names the
    hits were found under, and the categories of the first RELATED_FROM hits."""
    query = (query or "").strip()
    if not query or len(query) > 500:
        raise SearchError("query: 1 to 500 characters")
    max_results = max(1, min(int(max_results), MAX_RESULTS))
    code = language(lang)
    rounds: List[_Round] = []
    suggestion = None
    async with httpx.AsyncClient(trust_env=False, timeout=TIMEOUT_S, transport=transport,
                                 headers={"User-Agent": USER_AGENT}) as c:
        current = query
        rounds.append(await _ask(c, code, current, max_results))
        if not rounds[0].items and rounds[0].suggestion and rounds[0].suggestion.lower() != query.lower():
            suggestion = current = rounds[0].suggestion
            rounds = [await _ask(c, code, current, max_results)]
        words = current.split()
        for _ in range(MAX_SHORTER):
            if any(_title_fits(t[0], current) for t in rounds[-1].items) or len(words) <= 1:
                break
            words = words[:-1]
            current = " ".join(words)
            try:
                rounds.append(await _ask(c, code, current, max_results))
            except SearchError:
                break
        fits = len(rounds) > 1 and any(_title_fits(t[0], current) for t in rounds[-1].items)
        ordered = rounds[-1:] + rounds[:-1] if fits else rounds
        hits, seen, hints = [], set(), []
        for found in ordered:
            for title, snippet, section, redirect in found.items:
                url = article_url(code, title)
                if url in seen:
                    continue
                seen.add(url)
                hits.append(Hit(title=title[:300], url=url, snippet=snippet, engines=["wikipedia"]))
                if len(hits) <= max_results:
                    hints += [h for h in (redirect, f"{title}: {section}" if section else None) if h]
        hits = hits[:max_results]
        categories = await _categories(c, code, [h.title for h in hits[:RELATED_FROM]]) if hits else []
    related, taken = [], set()
    for term in ([suggestion] if suggestion else []) + categories[:MAX_CATEGORIES] + hints:
        if term and term.lower() not in taken and term.lower() != query.lower():
            taken.add(term.lower())
            related.append(term)
    return Found(hits, related[:MAX_RELATED])
