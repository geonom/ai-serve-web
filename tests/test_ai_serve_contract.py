"""This plugin against ai-serve's own rules (ai-serve docs/contracts/plugins.md): the manifest must be valid, the
gateway's checks (backend/plugins/contracts.py) must read every tool of tools/list completely with the risk declared
here, and the tool hub's result shaping (backend/plugins/tool_rules.py) must pass the answers on unchanged.

The rules come from a checkout of ai-serve: AI_SERVE_CORE (the CI checks it out), else ../ai-serve-ui or ../ai-serve
next to this plugin. Without one the test is skipped."""
import importlib.util
import json
import os
import pathlib
import sys

import pytest
from fastapi.testclient import TestClient

HERE = pathlib.Path(__file__).resolve().parent.parent


def _core():
    for c in (os.environ.get("AI_SERVE_CORE"), HERE.parent / "ai-serve-ui", HERE.parent / "ai-serve"):
        if c and (pathlib.Path(c) / "backend" / "plugins" / "contracts.py").is_file():
            return pathlib.Path(c)
    return None


CORE = _core()
pytestmark = pytest.mark.skipif(CORE is None, reason="no ai-serve checkout (AI_SERVE_CORE) to take the rules from")
MANIFEST = json.loads((HERE / "llama-serve.service.json").read_text())


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, CORE / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _client():
    from search_plugin import app as A
    return TestClient(A.app, client=("127.0.0.1", 50000))


def test_manifest_declares_tools():
    C = _load("ai_serve_plugin_contracts", "backend/plugins/contracts.py")
    provides = C.parse_provides(MANIFEST["provides"])
    assert set(provides) == {"tools"} and provides["tools"].gpu == "none"
    assert provides["tools"].endpoints["mcp"] == "/mcp"


def test_tools_list_is_read_completely():
    C = _load("ai_serve_plugin_contracts", "backend/plugins/contracts.py")
    r = _client().post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    raw = r.json()["result"]
    entries, errors = C.normalize_catalog("tools", MANIFEST["id"], raw)
    assert not errors, errors
    assert [e["id"] for e in entries] == [t["name"] for t in raw["tools"]]
    assert all(e["risk"] == "external" for e in entries)      # declared, not the "execute" fallback
    assert all(e["input_schema"]["required"] for e in entries)


def test_tool_hub_passes_answers_on(monkeypatch):
    R = _load("ai_serve_tool_rules", "backend/plugins/tool_rules.py")
    from search_plugin import app as A, fetch as F

    async def fake_fetch(url, max_chars=20000):
        return F.Page(url=url, title="T", text="body", content_type="text/html", truncated=False)
    monkeypatch.setattr(A.F, "fetch", fake_fetch)
    r = _client().post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                     "params": {"name": "fetch_page", "arguments": {"url": "https://example.org/"}}})
    result = r.json()["result"]
    shaped = R.shape_result(result)
    assert shaped["structuredContent"] == result["structuredContent"]
    assert shaped["content"] == result["content"] and shaped["isError"] is False
    status = _client().get("/plugin/status").json()
    C = _load("ai_serve_plugin_contracts", "backend/plugins/contracts.py")
    assert C.normalize_status(status)["busy"] is False
