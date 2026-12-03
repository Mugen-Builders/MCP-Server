"""Local stdio mode: loopback enforcement, local tools against a mocked node/sequencer, and the stdio transport."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from mcp.client import Client

from src.local import net
from src.local.server import build_local_server
from src.server.tools.cartesi._common import InvalidInput
from src.stacks import abi as abi_mod
from src.stacks.registry import get_stack
from tests.cartesi_cases import APP, CUR, ERC20_DEPOSIT, ERC20_PORTAL, USER

pytestmark = pytest.mark.anyio

SIBS = ["0x" + f"{i:064x}" for i in range(63)]
VOUCHER_RAW = "0x237a816f" + "00" * 12 + USER[2:] + "00" * 32 + (96).to_bytes(32, "big").hex() + "00" * 32


def _resp(status: int, obj=None, *, content: bytes | None = None, headers: dict | None = None) -> httpx.Response:
    """A streamed mock response (the client reads with aiter_raw, like a real network response)."""
    body = content if content is not None else json.dumps(obj).encode()
    return httpx.Response(status, stream=httpx.ByteStream(body), headers={"content-type": "application/json", **(headers or {})})


def node_handler(overrides: dict | None = None):
    over = overrides or {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/inspect/"):
            assert request.content == b"balance"
            return _resp(200, {"status": "Accepted", "reports": [{"payload": "0x" + b"42 tokens".hex()}], "processed_input_count": 3})
        if request.url.path == "/domain":
            return _resp(200, over.get("domain", {"name": "CartesiAppSequencer", "version": "1", "chainId": 31337, "verifyingContract": abi_mod.checksum_address(APP)}))
        if request.url.path == "/fee":
            return _resp(200, {"fee": 1356, "recommended_fee": 1356, "suggested_max_fee": 1409})
        if request.url.path == "/nonce":
            return _resp(200, {"sender": USER, "next_nonce": 4})
        if request.url.path == "/redirect":
            return _resp(302, {}, headers={"location": "http://evil.example/"})
        body = json.loads(request.content)
        method = body["method"]
        if (body.get("params") or {}).get("application") == "nope":
            return _resp(200, {"jsonrpc": "2.0", "id": 1, "error": {"code": -31002, "message": "Application not found"}})
        if method in over:
            return _resp(200, over[method])
        if method == "cartesi_getOutput":
            return _resp(200, {"jsonrpc": "2.0", "id": 1, "result": {"data": {"raw_data": VOUCHER_RAW, "index": "0x5", "epoch_index": "0x1", "output_hashes_siblings": SIBS}}})
        if method == "cartesi_getApplication":
            return _resp(200, {"jsonrpc": "2.0", "id": 1, "result": {"data": {"name": "my-app", "iapplication_address": APP}}})
        if method == "cartesi_getEpoch":
            return _resp(200, {"jsonrpc": "2.0", "id": 1, "result": {"data": {"status": "CLAIM_ACCEPTED"}}})
        if method == "cartesi_getInput":
            sig = get_stack(CUR).signature("Inputs", "EvmAdvance")
            raw = "0x" + abi_mod.encode_call(sig, [31337, APP, ERC20_PORTAL, 1, 2, 0, 7, ERC20_DEPOSIT]).hex()
            return _resp(200, {"jsonrpc": "2.0", "id": 1, "result": {"data": {"index": "0x7", "status": "ACCEPTED", "raw_data": raw}}})
        if method == "cartesi_getNodeVersion":
            return _resp(200, {"jsonrpc": "2.0", "id": 1, "result": {"data": "2.0.0-alpha.14"}})
        return _resp(200, {"jsonrpc": "2.0", "id": 1, "error": {"code": -31002, "message": "Application not found"}})

    return handler


@pytest.fixture
async def local_client(monkeypatch):
    monkeypatch.setattr(net, "_TRANSPORT", httpx.MockTransport(node_handler()))
    async with Client(build_local_server()) as c:
        yield c


async def _ok(c, tool, args):
    r = await c.call_tool(tool, args)
    assert not r.is_error, r.content[0].text
    return r.structured_content


async def _err(c, tool, args) -> str:
    r = await c.call_tool(tool, args)
    assert r.is_error, r.content[0].text
    return r.content[0].text


def test_loopback_rules(monkeypatch) -> None:
    for ok in ("http://127.0.0.1:6751/rpc", "http://localhost:3000", "http://[::1]:10011/rpc", "http://127.0.0.5/x"):
        net.check_local_url(ok)
    for bad in ("http://example.com/rpc", "http://10.0.0.1/rpc", "ftp://127.0.0.1/", "http://host.docker.internal/rpc"):
        with pytest.raises(InvalidInput):
            net.check_local_url(bad)
    monkeypatch.setenv("CARTESI_MCP_LOCAL_ALLOWED_HOSTS", "host.docker.internal")
    net.check_local_url("http://host.docker.internal:6751/rpc")


async def test_local_surface(local_client) -> None:
    names = {t.name for t in (await local_client.list_tools()).tools}
    assert {"local_detect_stack", "local_node_query", "local_get_output_proof", "local_inspect", "local_decode_input", "local_sequencer_status"} <= names
    assert "search_knowledge_resources" not in names  # knowledge tools stay on the hosted server
    for t in (await local_client.list_tools()).tools:
        assert t.annotations and t.annotations.read_only_hint is True


async def test_node_query_and_errors(local_client) -> None:
    body = await _ok(local_client, "local_node_query", {"method": "getNodeVersion"})
    assert body["data"]["result"]["data"] == "2.0.0-alpha.14"
    text = await _err(local_client, "local_node_query", {"method": "cartesi_getOutput", "params": {"application": "nope", "output_index": 1}})
    assert "-31002" in text and "configuration error" in text
    text = await _err(local_client, "local_node_query", {"method": "cartesi_getOutput", "params": {"output_index": 1}})
    assert "requires `application`" in text


async def test_output_proof_fills_real_values(local_client, tmp_path) -> None:
    body = await _ok(local_client, "local_get_output_proof", {"application": "my-app", "output_index": 5})
    assert body["data"]["kind"] == "Voucher" and body["data"]["epoch_status"] == "CLAIM_ACCEPTED"
    execute = body["steps"][-1]["command"]
    assert execute.startswith(f"cast send {APP} 'executeOutput(bytes,(uint64,bytes32[]))' {VOUCHER_RAW} \"(5,[0x")
    assert SIBS[-1] in execute and "--unlocked --from" in execute
    if shutil.which("bash"):
        stub = tmp_path / "cast"
        stub.write_text(f"#!{sys.executable}\nimport sys, json; print(json.dumps(sys.argv[1:]))\n")
        stub.chmod(0o755)
        out = subprocess.run(["bash", "-c", execute], env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, capture_output=True, text=True, check=True).stdout
        argv = json.loads(out)
        assert argv[3] == VOUCHER_RAW and argv[4] == "(5,[" + ",".join(SIBS) + "])"  # one shell word, unmangled


async def test_output_proof_refuses_malformed_node_data(monkeypatch) -> None:
    bad = {"cartesi_getOutput": {"jsonrpc": "2.0", "id": 1, "result": {"data": {"raw_data": "0x00; rm -rf ~", "index": "0x5", "epoch_index": "0x1", "output_hashes_siblings": SIBS}}}}
    monkeypatch.setattr(net, "_TRANSPORT", httpx.MockTransport(node_handler(bad)))
    async with Client(build_local_server()) as c:
        text = await _err(c, "local_get_output_proof", {"application": "my-app", "output_index": 5})
    assert "malformed" in text


async def test_output_proof_waits_when_siblings_are_null(monkeypatch) -> None:
    pending = {"cartesi_getOutput": {"jsonrpc": "2.0", "id": 1, "result": {"data": {"raw_data": VOUCHER_RAW, "index": "0x5", "epoch_index": "0x1", "output_hashes_siblings": None}}}}
    monkeypatch.setattr(net, "_TRANSPORT", httpx.MockTransport(node_handler(pending)))
    async with Client(build_local_server()) as c:
        body = await _ok(c, "local_get_output_proof", {"application": "my-app", "output_index": 5})
    assert any("No proof yet" in w for w in body["warnings"])


async def test_inspect_decodes_reports(local_client) -> None:
    body = await _ok(local_client, "local_inspect", {"application": "my-app", "payload": "balance"})
    assert body["data"]["reports"][0]["text"] == "42 tokens"


async def test_decode_input_unwraps_the_deposit(local_client) -> None:
    body = await _ok(local_client, "local_decode_input", {"application": "my-app", "input_index": 7})
    inner = body["data"]["decoded"]["inner"]
    assert inner["kind"] == "erc20" and inner["fields"]["value"] == str(10**18)


async def test_sequencer_status_checks_the_domain(local_client, monkeypatch) -> None:
    body = await _ok(local_client, "local_sequencer_status", {"application_address": APP, "sender": USER})
    assert body["data"]["domain_matches"] is True and body["data"]["nonce"]["next_nonce"] == 4
    monkeypatch.setattr(net, "_TRANSPORT", httpx.MockTransport(node_handler({"domain": {"name": "Evil", "version": "1", "chainId": 31337, "verifyingContract": APP}})))
    async with Client(build_local_server()) as c:
        body = await _ok(c, "local_sequencer_status", {"application_address": APP})
    assert body["data"]["domain_matches"] is False and any("do not sign" in w for w in body["warnings"])


async def test_redirects_are_refused(local_client) -> None:
    with pytest.raises(Exception, match="redirect"):
        await net.get_json("http://127.0.0.1:3000/redirect")


async def test_size_cap(monkeypatch) -> None:
    monkeypatch.setattr(net, "MAX_RESPONSE_BYTES", 100)
    monkeypatch.setattr(net, "_TRANSPORT", httpx.MockTransport(lambda r: _resp(200, content=b"x" * 1000)))
    with pytest.raises(Exception, match="larger than"):
        await net.get_json("http://127.0.0.1:1/x")


async def test_local_detect_stack(local_client, tmp_path) -> None:
    (tmp_path / "Dockerfile").write_text("ARG MACHINE_GUEST_TOOLS_VERSION=0.18.0\n")
    body = await _ok(local_client, "local_detect_stack", {"project_path": str(tmp_path)})
    assert body["stack"] == CUR
    text = await _err(local_client, "local_detect_stack", {"project_path": str(tmp_path / "missing")})
    assert "not a directory" in text


@pytest.mark.skipif(not (Path(sys.prefix) / "bin" / "cartesi-mcp").exists(), reason="package entry point not installed")
async def test_stdio_entry_point_serves_without_a_database() -> None:
    """Spawn `cartesi-mcp --stdio` and talk MCP over stdin/stdout with the SDK's stdio client."""
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    exe = str(Path(sys.prefix) / "bin" / "cartesi-mcp")
    env = {"PATH": os.environ.get("PATH", ""), "DATABASE_URL": "postgresql://nobody@256.0.0.1/none"}
    async with stdio_client(StdioServerParameters(command=exe, args=["--stdio"], env=env)) as (r, w):
        async with ClientSession(r, w) as session:
            init = await session.initialize()
            assert init.server_info.name == "Cartesi MCP Server (local)"
            names = {t.name for t in (await session.list_tools()).tools}
            assert "local_get_output_proof" in names and "prepare_cartesi_command" in names
            result = await session.call_tool("detect_cartesi_stack", {"cli_version": "2.0.0-alpha.43"})
            assert result.structured_content and result.structured_content["stack"] == CUR


# --- regressions from the independent review ------------------------------------------------


@pytest.mark.parametrize(
    "override, needle",
    [
        ({"cartesi_getApplication": {"jsonrpc": "2.0", "id": 1, "result": None}}, "unexpected answer"),
        ({"cartesi_getApplication": {"jsonrpc": "2.0", "id": 1, "result": {"data": {"iapplication_address": "$HOME"}}}}, "malformed application address"),
        ({"cartesi_getApplication": {"jsonrpc": "2.0", "id": 1, "result": {"data": {"iapplication_address": "--value=5ether"}}}}, "malformed application address"),
        ({"cartesi_getOutput": {"jsonrpc": "2.0", "id": 1, "result": {"data": {"raw_data": 5, "index": "0x5"}}}}, "malformed output data"),
        ({"cartesi_getOutput": {"jsonrpc": "2.0", "id": 1, "error": "boom"}}, "boom"),
    ],
)
async def test_malformed_node_answers_are_clean_errors(monkeypatch, override: dict, needle: str) -> None:
    monkeypatch.setattr(net, "_TRANSPORT", httpx.MockTransport(node_handler(override)))
    async with Client(build_local_server()) as c:
        text = await _err(c, "local_get_output_proof", {"application": "my-app", "output_index": 5})
    assert needle in text


async def test_requests_ask_for_uncompressed_bodies(monkeypatch) -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["accept-encoding"] = request.headers.get("accept-encoding")
        return _resp(200, {"ok": True})

    monkeypatch.setattr(net, "_TRANSPORT", httpx.MockTransport(handler))
    await net.get_json("http://127.0.0.1:3000/x")
    assert seen["accept-encoding"] == "identity"


async def test_total_deadline_caps_a_dripping_service(monkeypatch) -> None:
    import anyio

    class Drip(httpx.AsyncByteStream):
        async def __aiter__(self):
            for b in b'{"x": "aaaaaaaa"}':
                await anyio.sleep(0.2)
                yield bytes([b])

    monkeypatch.setattr(net, "TOTAL_DEADLINE", 0.5)
    monkeypatch.setattr(net, "_TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(200, stream=Drip())))
    with pytest.raises(InvalidInput, match="did not finish"):
        await net.get_json("http://127.0.0.1:3000/drip")


async def test_bad_local_inputs_are_clean_errors(local_client) -> None:
    assert "0x-hex" in await _err(local_client, "local_inspect", {"application": "my-app", "payload": "0xzz", "payload_encoding": "hex"})
    assert "not a valid URL" in await _err(local_client, "local_node_query", {"method": "getNodeVersion", "node_url": "http://127.0.0.1:99999/rpc"})


def test_stdio_mode_never_loads_the_database_layer() -> None:
    code = (
        "import sys; from src.main import main; from src.local.server import build_local_server; build_local_server();"
        "bad=[m for m in sys.modules if m.startswith(('src.db','src.server.server','src.server.tools.knowledge','sqlalchemy','asyncpg'))];"
        "print(bad)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(Path(__file__).resolve().parents[1]), env={"PATH": os.environ.get("PATH", "")})
    assert out.stdout.strip() == "[]", out.stdout + out.stderr
