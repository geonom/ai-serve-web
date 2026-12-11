"""fetch_file (web_plugin/fetch.py): one image or PDF from a public address, under the same rules as fetch_page (every
hop checked, the connected address too, no proxy), the type taken from the bytes themselves (not the server's word),
whole or not at all, at most MAX_FILE_BYTES. Faked DNS and web as in tests/test_fetch.py."""
import hashlib

import pytest

from web_plugin import fetch as F
from web_plugin import url_policy as P
from tests.test_fetch import PUBLIC, dns, web

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
GIF = b"GIF89a" + b"\x00" * 100
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 100
PDF = b"%PDF-1.7\n" + b"\x00" * 100
EX = dns({"images.example.org": [PUBLIC], "example.org": [PUBLIC]})


@pytest.mark.parametrize("body,mime,ext", [(JPEG, "image/jpeg", "jpg"), (PNG, "image/png", "png"),
                                           (GIF, "image/gif", "gif"), (WEBP, "image/webp", "webp"),
                                           (PDF, "application/pdf", "pdf")])
async def test_images_and_pdfs_by_their_bytes(body, mime, ext):
    url = "https://images.example.org/photo-1500?ixlib=rb-4.0&w=1200"
    t, _ = web({url: (200, {"content-type": "application/octet-stream"}, body)})
    f = await F.fetch_file(url, resolver=EX, transport=t)
    assert f.mime == mime and f.data == body and f.name == f"photo-1500.{ext}"
    assert f.sha256 == hashlib.sha256(body).hexdigest() and f.url == url


@pytest.mark.parametrize("body", [b"<html><script>x</script></html>", b"<svg onload='x'/>", b"MZ\x90\x00exe",
                                  b"PK\x03\x04zip", b""])
async def test_anything_else_is_refused_whatever_the_server_says(body):
    t, _ = web({"https://example.org/a.jpg": (200, {"content-type": "image/jpeg"}, body)})
    with pytest.raises(F.FetchError):
        await F.fetch_file("https://example.org/a.jpg", resolver=EX, transport=t)


async def test_too_large_is_refused_not_cut(monkeypatch):
    monkeypatch.setattr(F, "MAX_FILE_BYTES", 50)
    t, _ = web({"https://example.org/big.png": (200, {}, PNG)})
    with pytest.raises(F.FetchError, match="larger"):
        await F.fetch_file("https://example.org/big.png", resolver=EX, transport=t)


async def test_the_same_address_rules_as_for_pages():
    t, asked = web({"https://example.org/r": (302, {"location": "http://192.168.1.1/cam.jpg"}, b"")})
    for url in ("http://127.0.0.1/x.png", "file:///etc/passwd"):
        with pytest.raises(P.UrlRefused):
            await F.fetch_file(url, resolver=EX, transport=t)
    with pytest.raises(P.UrlRefused):
        await F.fetch_file("https://example.org/r", resolver=EX, transport=t)
    with pytest.raises(P.UrlRefused):
        await F.fetch_file("https://evil.example/x.png", resolver=dns({"evil.example": ["10.0.0.5"]}), transport=t)
    t2, _ = web({"https://example.org/x.png": (200, {}, PNG)}, connected="127.0.0.1")
    with pytest.raises(P.UrlRefused):
        await F.fetch_file("https://example.org/x.png", resolver=EX, transport=t2)


async def test_redirects_are_followed_and_the_final_address_kept():
    t, asked = web({"https://example.org/short": (301, {"location": "https://images.example.org/real.webp"}, b""),
                    "https://images.example.org/real.webp": (200, {}, WEBP)})
    f = await F.fetch_file("https://example.org/short", resolver=EX, transport=t)
    assert f.url == "https://images.example.org/real.webp" and f.name == "real.webp"


@pytest.mark.parametrize("url,headers,name", [
    ("https://example.org/", {}, "download.png"),
    ("https://example.org/a/..%2F..%2Fetc%2Fpasswd", {}, "passwd.png"),
    ("https://example.org/x", {"content-disposition": 'attachment; filename="Report 2025.png"'}, "Report_2025.png"),
    ("https://example.org/x", {"content-disposition": 'attachment; filename="../../evil.sh"'}, "evil.png"),
    ("https://example.org/very-" + "long" * 40 + ".png", {}, None)])
async def test_file_names_are_plain_and_carry_the_real_type(url, headers, name):
    t, _ = web({url: (200, headers, PNG)})
    f = await F.fetch_file(url, resolver=EX, transport=t)
    assert "/" not in f.name and ".." not in f.name and f.name.endswith(".png") and len(f.name) <= 100
    if name:
        assert f.name == name


async def test_error_pages_are_errors():
    t, _ = web({"https://example.org/gone.png": (404, {}, b"nope")})
    with pytest.raises(F.FetchError, match="404"):
        await F.fetch_file("https://example.org/gone.png", resolver=EX, transport=t)
