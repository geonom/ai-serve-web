"""fetch_page's I/O (search_plugin/fetch.py) with faked DNS and a faked web: the URL rules apply to every hop, the
address really connected to is checked, sizes and types are limited, and no proxy from the environment is used."""
import httpx
import pytest

from search_plugin import fetch as F
from search_plugin import textify as T
from search_plugin import url_policy as P

PUBLIC = "93.184.215.14"


class Conn:
    def __init__(self, addr):
        self.addr = addr

    def get_extra_info(self, name):
        return (self.addr, 443) if name == "server_addr" else None


def web(pages, connected=PUBLIC):
    """{url: (status, headers, body)} -> a transport; records what was asked."""
    asked = []

    def handler(request: httpx.Request):
        asked.append(str(request.url))
        status, headers, body = pages.get(str(request.url), (404, {}, b"nope"))
        return httpx.Response(status, headers=headers, content=body, extensions={"network_stream": Conn(connected)})
    return httpx.MockTransport(handler), asked


def dns(table):
    async def resolver(host, port):
        return table.get(host, [])
    return resolver


async def test_a_page_as_text():
    html = b"<html><head><title>Lighthouses</title><style>x{}</style></head><body><nav>Menu</nav>" \
           b"<h1>Lighthouses</h1><p>They guide ships.</p><script>evil()</script><ul><li>one</li><li>two</li></ul>" \
           b"<footer>(c)</footer></body></html>"
    t, asked = web({"https://example.org/": (200, {"content-type": "text/html; charset=utf-8"}, html)})
    page = await F.fetch("https://example.org/", resolver=dns({"example.org": [PUBLIC]}), transport=t)
    assert page.title == "Lighthouses"
    assert "They guide ships." in page.text and "- one" in page.text and "- two" in page.text
    assert "evil" not in page.text and "Menu" not in page.text and "(c)" not in page.text
    assert not page.truncated and asked == ["https://example.org/"]


async def test_refused_before_anything_is_asked():
    t, asked = web({})
    for url in ("http://127.0.0.1/", "http://localhost/", "file:///etc/passwd", "https://example.org:22/"):
        with pytest.raises(P.UrlRefused):
            await F.fetch(url, resolver=dns({}), transport=t)
    assert asked == []


async def test_a_name_resolving_into_the_home_network_is_refused():
    t, asked = web({"https://evil.example/": (200, {"content-type": "text/html"}, b"x")})
    for addrs in (["192.168.1.10"], [PUBLIC, "127.0.0.1"], ["100.100.100.100"], ["::1"]):
        with pytest.raises(P.UrlRefused):
            await F.fetch("https://evil.example/", resolver=dns({"evil.example": addrs}), transport=t)
    assert asked == []


async def test_the_connected_address_is_checked_too():
    # DNS said public, the connection landed on loopback (rebinding): nothing is read from it
    t, _ = web({"https://rebind.example/": (200, {"content-type": "text/html"}, b"<p>secret</p>")},
               connected="127.0.0.1")
    with pytest.raises(P.UrlRefused):
        await F.fetch("https://rebind.example/", resolver=dns({"rebind.example": [PUBLIC]}), transport=t)


async def test_redirects_are_checked_each_time():
    t, asked = web({
        "https://a.example/": (302, {"location": "/b"}, b""),
        "https://a.example/b": (301, {"location": "https://b.example/page"}, b""),
        "https://b.example/page": (200, {"content-type": "text/plain"}, b"arrived"),
    })
    page = await F.fetch("https://a.example/", resolver=dns({"a.example": [PUBLIC], "b.example": [PUBLIC]}),
                         transport=t)
    assert page.url == "https://b.example/page" and page.text == "arrived"

    t, asked = web({"https://a.example/": (302, {"location": "http://192.168.0.1/admin"}, b"")})
    with pytest.raises(P.UrlRefused):
        await F.fetch("https://a.example/", resolver=dns({"a.example": [PUBLIC]}), transport=t)
    assert asked == ["https://a.example/"]

    t, _ = web({"https://b.example/": (302, {"location": "https://internal.example/"}, b"")})
    with pytest.raises(P.UrlRefused):      # the redirect target resolves privately
        await F.fetch("https://b.example/", resolver=dns({"b.example": [PUBLIC], "internal.example": ["10.1.1.1"]}),
                      transport=t)


async def test_too_many_redirects():
    pages = {f"https://a.example/{i}": (302, {"location": f"/{i + 1}"}, b"") for i in range(10)}
    t, asked = web(pages)
    with pytest.raises(F.FetchError):
        await F.fetch("https://a.example/0", resolver=dns({"a.example": [PUBLIC]}), transport=t)
    assert len(asked) == P.MAX_REDIRECTS + 1


async def test_only_text_and_a_size_limit(monkeypatch):
    t, _ = web({"https://a.example/x.zip": (200, {"content-type": "application/zip"}, b"PK")})
    with pytest.raises(F.FetchError):
        await F.fetch("https://a.example/x.zip", resolver=dns({"a.example": [PUBLIC]}), transport=t)
    monkeypatch.setattr(F, "MAX_BYTES", 1000)
    t, _ = web({"https://a.example/big": (200, {"content-type": "text/plain"}, b"a" * 5000)})
    page = await F.fetch("https://a.example/big", resolver=dns({"a.example": [PUBLIC]}), transport=t)
    assert page.truncated and len(page.text) == 1000
    t, _ = web({"https://a.example/long": (200, {"content-type": "text/plain"}, b"b" * 900)})
    page = await F.fetch("https://a.example/long", max_chars=500, resolver=dns({"a.example": [PUBLIC]}), transport=t)
    assert page.truncated and len(page.text) == 500


async def test_error_pages():
    t, _ = web({"https://a.example/gone": (404, {}, b"")})
    with pytest.raises(F.FetchError):
        await F.fetch("https://a.example/gone", resolver=dns({"a.example": [PUBLIC]}), transport=t)
    t, _ = web({"https://a.example/r": (302, {}, b"")})
    with pytest.raises(F.FetchError):
        await F.fetch("https://a.example/r", resolver=dns({"a.example": [PUBLIC]}), transport=t)


async def test_no_proxy_from_the_environment(monkeypatch):
    seen = {}
    real = httpx.AsyncClient

    def spy(*a, **kw):
        seen.update(kw)
        return real(*a, **kw)
    monkeypatch.setattr(F.httpx, "AsyncClient", spy)
    t, _ = web({"https://example.org/": (200, {"content-type": "text/plain"}, b"x")})
    await F.fetch("https://example.org/", resolver=dns({"example.org": [PUBLIC]}), transport=t)
    assert seen["trust_env"] is False and seen["follow_redirects"] is False


def test_textify_handles_sloppy_html():
    title, text = T.html_to_text("<title>T</title><div><p>a<b>b</div><p>c &amp; d<br>e")
    assert title == "T" and "c & d" in text and "e" in text
    assert T.html_to_text("") == ("", "")
    _, text = T.html_to_text('<p>shown</p><div aria-hidden="true">hidden</div><template>t</template>')
    assert text == "shown"


def test_textify_hidden_parts_end_where_they_end():
    # found live (de.wikipedia.org): an aria-hidden <span> swallowed the rest of the article
    html = ('<title>Page</title><p>before <span aria-hidden="true">x</span> after</p>'
            '<svg><title>icon</title></svg><div aria-hidden="true"><div>inner</div></div><p>the article</p>')
    title, text = T.html_to_text(html)
    assert title == "Page"
    assert "before" in text and "after" in text and "the article" in text
    assert "x" not in text.split() and "inner" not in text and "icon" not in text


def test_textify_prefers_the_main_content():
    menu = "".join(f"<li>Language {i}</li>" for i in range(50))
    html = (f"<title>T</title><div><ul>{menu}</ul></div><main><h1>Lighthouse</h1>"
            "<p>" + "A lighthouse is a tower that guides ships. " * 8 + "</p></main><div>Footer links</div>")
    _, text = T.html_to_text(html)
    assert text.startswith("Lighthouse") and "Language 3" not in text and "Footer" not in text
    _, text = T.html_to_text(f"<ul>{menu}</ul><main><p>short</p></main>")   # too little marked: everything
    assert "Language 3" in text and "short" in text


def test_textify_drops_menus_of_links_but_keeps_real_lists():
    langs = "".join(f'<li><a href="/{i}">Language {i}</a></li>' for i in range(20))
    html = (f"<main><h1>Lighthouse</h1><ul>{langs}</ul><p>" + "A lighthouse guides ships at night. " * 8 +
            "</p><ul><li>a tower</li><li>a lamp</li><li>a lens</li><li>a keeper</li><li>a <a>fog horn</a></li></ul>"
            "</main>")
    _, text = T.html_to_text(html)
    assert "Language 3" not in text
    assert "- a tower" in text and "- a fog horn" in text and "guides ships" in text


@pytest.mark.parametrize("headers,body,expected", [
    # the charset only in the page (older German pages): found 2026-12-11, umlauts came out as replacement characters
    ({"content-type": "text/html"}, '<html><head><meta charset="iso-8859-1"><title>Grüße</title></head>'
     '<body><p>Schöne Grüße aus Köln</p></body></html>'.encode("latin-1"), "Schöne Grüße aus Köln"),
    ({"content-type": "text/html"}, '<html><head><meta http-equiv="Content-Type" content="text/html; '
     'charset=windows-1252"></head><body><p>Preis: 5 € für Äpfel</p></body></html>'.encode("cp1252"),
     "Preis: 5 € für Äpfel"),
    # the header wins over the page
    ({"content-type": "text/html; charset=utf-8"}, '<html><head><meta charset="iso-8859-1"></head><body><p>Grüße</p>'
     '</body></html>'.encode("utf-8"), "Grüße"),
    # an unknown name in the page: utf-8 as before
    ({"content-type": "text/html"}, '<html><head><meta charset="no-such-codec"></head><body><p>Grüße</p></body>'
     '</html>'.encode("utf-8"), "Grüße"),
])
async def test_the_page_s_own_charset(headers, body, expected):
    t, _ = web({"https://example.org/": (200, headers, body)})
    page = await F.fetch("https://example.org/", resolver=dns({"example.org": [PUBLIC]}), transport=t)
    assert expected in page.text
