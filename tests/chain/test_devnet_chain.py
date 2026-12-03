"""Chain-level checks: run the generated devnet commands with real `cast` against anvil loaded with the release's
own devnet state (the dump named in lock.json, checksum verified).

    CHAIN_TESTS=1 uv run pytest tests/chain

Needs anvil and cast (Foundry, the version the dump was made with) on PATH.
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import socket
import subprocess
import tarfile
import time
from pathlib import Path

import httpx
import pytest

from src.stacks.registry import get_stack
from tests.cartesi_cases import CUR

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(not os.environ.get("CHAIN_TESTS"), reason="set CHAIN_TESTS=1 to run the chain tests (needs anvil and cast)"),
]

STACK = get_stack(CUR)
OWNER = STACK.account("default_sender").address
SALT = "0x" + "00" * 31 + "07"
TEMPLATE_HASH = "0x" + "aa" * 32
ZERO_WC = "(0x0000000000000000000000000000000000000000,0,0,0,0x0000000000000000000000000000000000000000)"


def sh(cmd: list[str] | str, check: bool = True) -> subprocess.CompletedProcess:
    args = cmd if isinstance(cmd, list) else ["bash", "-o", "pipefail", "-c", cmd]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=120)
    if check and proc.returncode != 0:
        raise AssertionError(f"{cmd}\nstdout={proc.stdout}\nstderr={proc.stderr}")
    return proc


@pytest.fixture(scope="module")
def state_file(tmp_path_factory) -> Path:
    src = STACK.lock.sources["devnet_state"]
    cache = Path(os.environ.get("SYNC_CACHE", str(Path.home() / ".cache" / "cartesi-mcp-sync")))
    cache.mkdir(parents=True, exist_ok=True)
    blob_path = cache / f"devnet-state-{src.sha256[:16]}.tar.gz"
    if not blob_path.exists():
        blob_path.write_bytes(httpx.get(src.url, follow_redirects=True, timeout=120).content)
    blob = blob_path.read_bytes()
    assert hashlib.sha256(blob).hexdigest() == src.sha256, "devnet state does not match lock.json"
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        member = next(m for m in tar.getmembers() if m.name.endswith("state.json"))
        f = tar.extractfile(member)
        assert f is not None
        out = tmp_path_factory.mktemp("state") / "state.json"
        out.write_bytes(f.read())
    return out


@pytest.fixture(scope="module")
def anvil(state_file: Path):
    if not shutil.which("anvil") or not shutil.which("cast"):
        pytest.skip("anvil and cast are required")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(["anvil", "--load-state", str(state_file), "--port", str(port), "--silent"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        if sh(["cast", "block-number", "--rpc-url", url], check=False).returncode == 0:
            break
        time.sleep(0.1)
    else:
        proc.terminate()
        pytest.fail("anvil did not start")
    yield url
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture(scope="module")
def app(anvil: str) -> str:
    """Deploy an Authority and an Application through the factories, as the plan's chain CI describes."""
    dev = STACK.manifest.devnet.chain_id
    auth_f, app_f, ibox = STACK.address("AuthorityFactory", dev), STACK.address("ApplicationFactory", dev), STACK.address("InputBox", dev)
    assert auth_f and app_f and ibox
    calc_auth = STACK.cast_signature("AuthorityFactory", "calculateAuthorityAddress")
    new_auth = STACK.signature("AuthorityFactory", "newAuthority(address,uint256,uint256,bytes32)")
    authority = sh(["cast", "call", auth_f, calc_auth, OWNER, "10", "0", SALT, "--rpc-url", anvil]).stdout.strip()
    sh(["cast", "send", auth_f, new_auth, OWNER, "10", "0", SALT, "--unlocked", "--from", OWNER, "--rpc-url", anvil])
    calc_app = STACK.cast_signature("ApplicationFactory", "calculateApplicationAddress")
    new_app = STACK.signature("ApplicationFactory", "newApplication(address,address,bytes32,address,(address,uint8,uint8,uint64,address),bytes32)")
    address = sh(["cast", "call", app_f, calc_app, authority, OWNER, TEMPLATE_HASH, ibox, ZERO_WC, SALT, "--rpc-url", anvil]).stdout.strip()
    sh(["cast", "send", app_f, new_app, authority, OWNER, TEMPLATE_HASH, ibox, ZERO_WC, SALT, "--unlocked", "--from", OWNER, "--rpc-url", anvil])
    assert int(sh(["cast", "codesize", address, "--rpc-url", anvil]).stdout.strip()) > 0
    return address


def input_count(anvil: str, app: str) -> int:
    ibox = STACK.address("InputBox", STACK.manifest.devnet.chain_id)
    assert ibox
    return int(sh(["cast", "call", ibox, STACK.cast_signature("InputBox", "getNumberOfInputs"), app, "--rpc-url", anvil]).stdout.split()[0])


DEVNET_CALLS = [
    {"action": "add_input", "payload": "0x68656c6c6f"},
    {"action": "deposit_ether", "amount": "1000000000000000"},
    {"action": "deposit_erc20", "token": "TestToken", "amount": "5000", "exec_layer_data": "0xbeef"},
    {"action": "deposit_erc20", "token": "TestUsdc", "amount": "77"},
    {"action": "deposit_erc721", "token": "TestNFT", "token_id": "4242"},
    {"action": "deposit_erc1155_single", "token": "TestMultiToken", "token_id": "1", "amount": "5"},
    {"action": "deposit_erc1155_batch", "token": "TestMultiToken", "token_ids": ["2", "3"], "amounts": ["6", "7"]},
]


@pytest.mark.parametrize("call", DEVNET_CALLS, ids=[c["action"] + "-" + c.get("token", "") for c in DEVNET_CALLS])
async def test_generated_contract_calls_succeed(offline_client, anvil: str, app: str, call: dict) -> None:
    args = {k: v for k, v in call.items() if k != "token"}
    if "token" in call:
        args["token_address"] = STACK.devnet_address(call["token"])
    r = await offline_client.call_tool("prepare_contract_call", {**args, "application_address": app, "rpc_url": anvil})
    assert not r.is_error, r.content[0].text
    plan = r.structured_content
    before = input_count(anvil, app)
    for step in plan["steps"]:
        out = sh(step["command"])
        assert "status               1" in out.stdout or "status" not in out.stdout, out.stdout
    assert input_count(anvil, app) == before + 1
    for step in plan["verify"]:
        out = sh(step["command"]).stdout.strip()
        if "ownerOf" in step["command"]:
            assert out.lower() == app.lower()
        if "balanceOf" in step["command"]:
            assert int(out.split()[0]) > 0


@pytest.mark.parametrize(
    "command, arguments, token",
    [
        ("deposit erc20", ["2.5"], "TestToken"),
        ("deposit erc20", ["3"], "TestUsdc"),
        ("deposit erc721", ["777"], "TestNFT"),
        ("deposit erc1155-single", ["9", "4"], "TestMultiToken"),
        ("deposit erc1155-batch", ["10,11", "1,2"], "TestMultiToken"),
    ],
)
async def test_cli_funding_steps_run_on_the_devnet(offline_client, anvil: str, command: str, arguments: list, token: str) -> None:
    r = await offline_client.call_tool("prepare_cartesi_command", {"command": command, "arguments": arguments, "options": {"--token": STACK.devnet_address(token), "--rpc-url": anvil}})
    assert not r.is_error, r.content[0].text
    cast_steps = [s["command"] for s in r.structured_content["steps"] if s["command"].startswith("cast ")]
    assert cast_steps, "no funding step"
    for c in cast_steps:
        sh(c)


def test_removed_portal_names_revert(anvil: str, app: str) -> None:
    dummy = {"address": app, "uint256": "1", "bytes": "0x", "uint256[]": "[1]"}
    for r in STACK.manifest.contracts.removed_functions:
        portal = STACK.address(r.contract, STACK.manifest.devnet.chain_id)
        assert portal
        types = r.signature[r.signature.index("(") + 1 : -1].split(",")
        proc = sh(["cast", "call", portal, r.signature, *[dummy[t] for t in types], "--from", OWNER, "--rpc-url", anvil], check=False)
        assert proc.returncode != 0, f"{r.signature} did not revert"


def test_current_portal_names_exist_onchain(anvil: str) -> None:
    for kind, ref in STACK.manifest.contracts.portals.items():
        addr = STACK.address(ref.contract, STACK.manifest.devnet.chain_id)
        code = sh(["cast", "code", addr or "", "--rpc-url", anvil]).stdout.strip()
        assert STACK.selector(ref.contract, ref.function)[2:] in code, f"{kind}: selector not in the deployed bytecode"
