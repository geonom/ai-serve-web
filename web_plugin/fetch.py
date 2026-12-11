"""Fetching one public web page as text (fetch) or one image/PDF as a file (fetch_file), within web_plugin/url_policy.py's rules: the name is resolved and every
address checked before connecting, the address actually connected to is checked again (DNS rebinding), redirects are
followed by hand and each one checked, no proxy from the environment, at most MAX_BYTES read, TIMEOUT_S in all.
Tests: tests/test_fetch.py (a real loopback server, with the address checks pointed at it)."""
from __future__ import annotations

import asyncio
import codecs
import hashlib
import re
import socket
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator, Awaitable, Callable, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

import httpx

from web_plugin import url_policy as P
from web_plugin.textify import html_to_text

MAX_BYTES = 3 * 1024 * 1024
TIMEOUT_S = 20.0
TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "text/markdown", "application/json",
              "application/xml", "text/xml")
USER_AGENT = "ai-serve-web/0.1 (https://github.com/geonom/ai-serve-web; fetches one page or file when asked, no crawling)"
MAX_FILE_BYTES = 20 * 1024 * 1024
# what fetch_file takes, by the file's first bytes (never by the server's content-type): pictures and PDFs only --
# no SVG (it can carry script), no archives or programs
FILE_KINDS: Tuple[Tuple[bytes, int, str, str], ...] = (   # (magic, offset, mime, extension)
    (b"\xff\xd8\xff", 0, "image/jpeg", "jpg"), (b"\x89PNG\r\n\x1a\n", 0, "image/png", "png"),
    (b"GIF87a", 0, "image/gif", "gif"), (b"GIF89a", 0, "image/gif", "gif"), (b"WEBP", 8, "image/webp", "webp"),
    (b"%PDF-", 0, "application/pdf", "pdf"))


class FetchError(Exception):
    pass


@dataclass
class Download:
    url: str              # after redirects
    name: str             # a plain file name with the real type's extension
    mime: str
    data: bytes
    sha256: str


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


@asynccontextmanager
async def _final(c: httpx.AsyncClient, url: str, resolver: Resolver) -> AsyncIterator[Tuple[str, httpx.Response]]:
    """Follow redirects by hand, every hop through url_policy (name, all its addresses, the address really connected
    to); yields (final url, the open response) for a 2xx answer."""
    current = P.check_url(url).url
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
            yield current, r
            return
    raise FetchError(f"more than {P.MAX_REDIRECTS} redirects")


async def fetch(url: str, max_chars: int = 20000, resolver: Resolver = resolve,
                transport: Optional[httpx.AsyncBaseTransport] = None) -> Page:
    async def go() -> Page:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, transport=transport,
                                     timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT,
                                                                 "Accept": "text/html,text/plain;q=0.9,*/*;q=0.1"}) as c:
            async with _final(c, url, resolver) as (current, r):
                ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if ctype and ctype not in TEXT_TYPES:
                    raise FetchError(f"not a text page ({ctype}) -- for pictures and PDFs use fetch_file")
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

    try:
        return await asyncio.wait_for(go(), TIMEOUT_S + 5)
    except asyncio.TimeoutError:
        raise FetchError("the page took too long")
    except httpx.HTTPError as e:
        raise FetchError(f"couldn't fetch the page ({type(e).__name__})")


def file_kind(head: bytes) -> Optional[Tuple[str, str]]:
    for magic, offset, mime, ext in FILE_KINDS:
        if head[offset:offset + len(magic)] == magic:
            return mime, ext
    return None


_DISPOSITION = re.compile(r"""filename\*?=(?:UTF-8'')?["']?([^"';]+)""", re.I)


def file_name(url: str, disposition: str, ext: str) -> str:
    """A plain name from the server's filename or the URL's last part: letters, digits, `.-_` only, no folders, the
    real type's extension, at most 100 characters; `download.<ext>` when nothing is left."""
    m = _DISPOSITION.search(disposition or "")
    raw = unquote(m.group(1)) if m else unquote(urlsplit(url).path)
    raw = raw.replace("\\", "/").rstrip("/")
    parts = [p for p in raw.split("/") if p not in ("", ".", "..")]
    raw = parts[-1] if parts else ""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._-")
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", stem).strip("._-")[:90]
    return f"{stem or 'download'}.{ext}"


async def fetch_file(url: str, resolver: Resolver = resolve,
                     transport: Optional[httpx.AsyncBaseTransport] = None) -> Download:
    """One picture (JPEG, PNG, GIF, WebP) or PDF, whole: a larger file is refused, never cut (a cut picture is
    broken); the type comes from the first bytes."""
    async def go() -> Download:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, transport=transport,
                                     timeout=TIMEOUT_S, headers={"User-Agent": USER_AGENT,
                                                                 "Accept": "image/*,application/pdf;q=0.9"}) as c:
            async with _final(c, url, resolver) as (current, r):
                length = r.headers.get("content-length", "")
                if length.isdigit() and int(length) > MAX_FILE_BYTES:
                    raise FetchError(f"the file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_FILE_BYTES:
                        raise FetchError(f"the file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
                kind = file_kind(bytes(body[:16]))
                if kind is None:
                    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower() or "unknown"
                    raise FetchError(f"not a picture or PDF (the server says {ctype}) -- for web pages use fetch_page")
                data = bytes(body)
                return Download(url=current, name=file_name(current, r.headers.get("content-disposition", ""),
                                                            kind[1]),
                                mime=kind[0], data=data, sha256=hashlib.sha256(data).hexdigest())

    try:
        return await asyncio.wait_for(go(), TIMEOUT_S * 3)
    except asyncio.TimeoutError:
        raise FetchError("the file took too long")
    except httpx.HTTPError as e:
        raise FetchError(f"couldn't fetch the file ({type(e).__name__})")
