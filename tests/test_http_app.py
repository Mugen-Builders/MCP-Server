"""The HTTP app as uvicorn serves it: health route, MCP over streamable HTTP, transport security."""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from src.core.config import Settings
from src.main import create_app
from src.server.server import build_transport_security
from tests.conftest import TEST_DATABASE_URL

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


@pytest.fixture(scope="module")
def http():
    from src.db.session import engine

    with TestClient(create_app(), base_url="http://localhost:8000") as c:
        yield c
        # Pooled asyncpg connections belong to this client's event loop; release them inside it.
        assert c.portal is not None
        c.portal.call(engine.dispose)


def test_health(http: TestClient) -> None:
    r = http.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_initialize_returns_json(http: TestClient) -> None:
    r = http.post("/mcp", headers=MCP_HEADERS, content=json.dumps(INIT))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert body["result"]["serverInfo"]["name"] == "Cartesi Knowledge MCP Server"
    assert "## Cartesi stacks" in body["result"]["instructions"]


def test_rejects_unknown_host(http: TestClient) -> None:
    r = http.post("/mcp", headers={**MCP_HEADERS, "host": "evil.example"}, content=json.dumps(INIT))
    assert r.status_code == 421


def test_rejects_unknown_origin(http: TestClient) -> None:
    r = http.post("/mcp", headers={**MCP_HEADERS, "origin": "https://evil.example"}, content=json.dumps(INIT))
    assert r.status_code == 403


def test_rejects_oversized_body(http: TestClient) -> None:
    big = json.dumps({**INIT, "params": {**INIT["params"], "pad": "x" * (4 * 1024 * 1024 + 1)}})
    r = http.post("/mcp", headers=MCP_HEADERS, content=big)
    assert r.status_code == 413


def test_production_drops_localhost_and_keeps_extras() -> None:
    prod = Settings(APP_ENV="production", EXTRA_ALLOWED_HOSTS="mcp.example.org", EXTRA_ALLOWED_ORIGINS="https://mcp.example.org")
    ts = build_transport_security(prod)
    assert ts.enable_dns_rebinding_protection is True
    assert ts.allowed_hosts == ["mcp.example.org"]
    assert ts.allowed_origins == ["https://mcp.example.org"]

    dev = build_transport_security(Settings(APP_ENV="development"))
    assert "localhost:*" in dev.allowed_hosts
    assert "http://localhost:*" in dev.allowed_origins


def test_stateless_no_session_is_kept(http: TestClient) -> None:
    # Was: every initialize created a session that lived until DELETE (unbounded memory on a public endpoint).
    for _ in range(5):
        r = http.post("/mcp", headers=MCP_HEADERS, content=json.dumps(INIT))
        assert r.status_code == 200
        assert "mcp-session-id" not in {k.lower() for k in r.headers}
    listed = http.post(
        "/mcp",
        headers={**MCP_HEADERS, "mcp-protocol-version": "2025-06-18"},
        content=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
    )
    assert listed.status_code == 200, listed.text
    names = {t["name"] for t in listed.json()["result"]["tools"]}
    assert {"search_knowledge_resources", "prepare_output_execution", "detect_cartesi_stack"} <= names


def test_tool_call_over_http(http: TestClient) -> None:
    r = http.post(
        "/mcp",
        headers={**MCP_HEADERS, "mcp-protocol-version": "2025-06-18"},
        content=json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "detect_cartesi_stack", "arguments": {"cli_version": "2.0.0-alpha.43"}},
            }
        ),
    )
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result.get("isError") in (None, False)
    assert result["structuredContent"]["stack"] == "cli-2.0.0-alpha.43"
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]


def test_ready_reflects_the_database(http: TestClient) -> None:
    r = http.get("/ready")
    if TEST_DATABASE_URL:
        assert r.status_code == 200
        assert r.json() == {"status": "ok", "database": "ok"}
    else:
        assert r.status_code == 503
        assert r.json()["database"] == "unreachable"
