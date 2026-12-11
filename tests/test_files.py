"""fetch_file through MCP and the plugin's /files endpoint: the tool's answer carries only facts about the file (ai-serve's
tool hub passes text, never bytes, into a model's context); the bytes wait at /files/<id> for an hour, for ai-serve to
hand on. Only callers on this machine; ids are long random tokens; the store has a size limit."""
import time

import pytest
from fastapi.testclient import TestClient

from web_plugin import app as A
from web_plugin import fetch as F
from web_plugin import files as FS

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100


def rpc(client, name, args):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": name, "arguments": args}})
    return r.json()["result"]


@pytest.fixture
def local():
    return TestClient(A.app, client=("127.0.0.1", 50000))


@pytest.fixture
def fake_fetch(monkeypatch):
    async def fake(url, resolver=None, transport=None):
        if "bad" in url:
            raise F.FetchError("not a picture or PDF (the server says text/html)")
        return F.Download(url=url + "?final", name="photo.png", mime="image/png", data=PNG, sha256="ab" * 32)
    monkeypatch.setattr(A.F, "fetch_file", fake)
    monkeypatch.setattr(A, "STORE", FS.FileStore())


def test_listed_as_external(local):
    r = local.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()
    tool = {t["name"]: t for t in r["result"]["tools"]}["fetch_file"]
    assert tool["risk"] == "external" and tool["inputSchema"]["required"] == ["url"]


def test_the_answer_has_facts_not_bytes_and_the_bytes_wait(local, fake_fetch):
    res = rpc(local, "fetch_file", {"url": "https://images.example.org/p.png"})
    assert res["isError"] is False
    data = res["structuredContent"]
    assert data["name"] == "photo.png" and data["mime"] == "image/png" and data["bytes"] == len(PNG)
    assert data["source"] == "https://images.example.org/p.png" and data["url"].endswith("?final")
    assert "iVBOR" not in str(res) and "\\x89PNG" not in str(res)            # no bytes in the answer
    fid = data["file"]["id"]
    assert len(fid) >= 20
    got = local.get(f"/files/{fid}")
    assert got.status_code == 200 and got.content == PNG and got.headers["content-type"] == "image/png"
    assert 'filename="photo.png"' in got.headers["content-disposition"]


def test_errors_are_tool_errors(local, fake_fetch):
    res = rpc(local, "fetch_file", {"url": "https://example.org/bad"})
    assert res["isError"] and "not a picture" in res["content"][0]["text"]
    assert rpc(local, "fetch_file", {})["isError"]


def test_unknown_and_odd_ids(local, fake_fetch):
    for fid in ("nope", "../../etc/passwd", "x" * 200):
        assert local.get(f"/files/{fid}").status_code == 404


def test_only_this_machine_gets_files(fake_fetch):
    other = TestClient(A.app, client=("192.168.1.20", 50000))
    assert other.get("/files/whatever").status_code == 403


def test_the_store_forgets_after_an_hour_and_keeps_within_its_size():
    s = FS.FileStore(max_bytes=250, ttl_s=3600)
    a = s.put(F.Download("u", "a.png", "image/png", b"a" * 100, "x"))
    b = s.put(F.Download("u", "b.png", "image/png", b"b" * 100, "x"))
    c = s.put(F.Download("u", "c.png", "image/png", b"c" * 100, "x"))       # over 250: the oldest goes
    assert s.get(a) is None and s.get(b) and s.get(c)
    s.ttl_s = 0
    time.sleep(0.01)
    assert s.get(b) is None
