"""Fetching one public web page as text, within search_plugin/url_policy.py's rules: the name is resolved and every
address checked before connecting, the address actually connected to is checked again (DNS rebinding), redirects are
followed by hand and each one checked, no proxy from the environment, at most MAX_BYTES read, TIMEOUT_S in all.
Tests: tests/test_fetch.py (a real loopback server, with the address checks pointed at it)."""
from __future__ import annotations

import asyncio
import codecs
import re
import socket
from dataclasses import dataclass
from typing import Awaitable, Callable, List, Optional

import httpx

from search_plugin import url_policy as P
from search_plugin.textify import html_to_text

MAX_BYTES = 3 * 1024 * 1024
TIMEOUT_S = 20.0
TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "text/markdown", "application/json",
              "application/xml", "text/xml")
USER_AGENT = "ai-serve-search/0.1 (fetches one page when asked; no crawling)"


class FetchError(Exception):
    pass


@dataclass
class Page:
    url: str              # after redirects
    title: str
    text: str
    content_type: str
    truncated: bool


async def resolve(host: str, port: int) -> List[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({i[4][0] for i in infos})


# tests replace these two (a loopback server is "public" there); nothing else does
Resolver = Callable[[str, int], Awaitable[List[str]]]
check_address: Callable[[str], None] = P.check_address


def _server_address(response: httpx.Response) -> Optional[str]:
    stream = response.extensions.get("network_stream")
    try:
        addr = stream.get_extra_info("server_addr") if stream is not None else None
    except Exception:
        addr = None
    return addr[0] if isinstance(addr, tuple) and addr else None



_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]{1,40})""", re.I)


def _charset(content_type: str, head: bytes) -> str:
    """The header's charset, else the page's own (<meta charset> / http-equiv, older pages often only say it there),
    else utf-8. Unknown names count as not given."""
    candidates = []
    m = re.search(r"charset\s*=\s*[\"']?([A-Za-z0-9_.:-]{1,40})", content_type, re.I)
    if m:
        candidates.append(m.group(1))
    if head.startswith(b"\xef\xbb\xbf"):
        candidates.append("utf-8-sig")
    m = _META_CHARSET.search(head)
    if m:
        candidates.append(m.group(1).decode("ascii"))
    for name in candidates:
        try:
            return codecs.lookup(name).name
        except LookupError:
            continue
    return "utf-8"


async def fetch(url: str, max_chars: int = 20000, resolver: Resolver = resolve,
                transport: Optional[httpx.AsyncBaseTransport] = None) -> Page:
    async def go() -> Page:
        current = P.check_url(url).url
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, transport=transport,
                                     timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT,
                                                                 "Accept": "text/html,text/plain;q=0.9,*/*;q=0.1"}) as c:
            for _ in range(P.MAX_REDIRECTS + 1):
                target = P.check_url(current)
                addresses = await resolver(target.host, target.port)
                if not addresses:
                    raise P.UrlRefused(f"{target.host} doesn't resolve")
                for a in addresses:
                    check_address(a)
                async with c.stream("GET", current) as r:
                    connected = _server_address(r)
                    if connected is not None:
                        check_address(connected)
                    if r.status_code in (301, 302, 303, 307, 308):
                        location = r.headers.get("location")
                        if not location:
                            raise FetchError(f"redirect without a target ({r.status_code})")
                        current = P.redirect_target(current, location)
                        continue
                    if r.status_code >= 400:
                        raise FetchError(f"the page answered {r.status_code}")
                    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                    if ctype and ctype not in TEXT_TYPES:
                        raise FetchError(f"not a text page ({ctype})")
                    body, truncated = bytearray(), False
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES:
                            del body[MAX_BYTES:]
                            truncated = True
                            break
                    raw = bytes(body).decode(_charset(r.headers.get("content-type", ""), bytes(body[:4096])),
                                             errors="replace")
                    if ctype in ("text/html", "application/xhtml+xml") or (not ctype and "<html" in raw[:2000].lower()):
                        title, text = html_to_text(raw)
                    else:
                        title, text = "", raw.strip()
                    if len(text) > max_chars:
                        text, truncated = text[:max_chars], True
                    return Page(url=current, title=title, text=text, content_type=ctype or "text/html",
                                truncated=truncated)
            raise FetchError(f"more than {P.MAX_REDIRECTS} redirects")

    try:
        return await asyncio.wait_for(go(), TIMEOUT_S + 5)
    except asyncio.TimeoutError:
        raise FetchError("the page took too long")
    except httpx.HTTPError as e:
        raise FetchError(f"couldn't fetch the page ({type(e).__name__})")
