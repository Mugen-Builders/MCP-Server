"""Behaviour of the Cartesi tools: typed results, refusals, generated commands executed in bash, spec checks."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.server.tools.cartesi._common import PreparedPlan, command, json_word
from src.stacks import abi as abi_mod
from src.stacks import openrpc
from src.stacks.registry import get_stack
from tests.cartesi_cases import APP, CASES, CUR, INVALID_CASES, LEG, TEST_MULTI, TEST_TOKEN, USER

pytestmark = pytest.mark.anyio

PLAN_TOOLS = {
    "prepare_cartesi_command",
    "prepare_contract_call",
    "prepare_output_execution",
    "prepare_emergency_withdrawal",
    "build_jsonrpc_request",
    "prepare_inspect_request",
    "prepare_node_deployment",
    "encode_input",
    "sequencer_build_userop",
    "sequencer_submission_plan",
    "sequencer_devnet_plan",
}


async def call(client, tool: str, args: dict):
    r = await client.call_tool(tool, args)
    return bool(r.is_error), r


def commands_of(body: dict) -> list[str]:
    return [s["command"] for s in body.get("steps", []) + body.get("verify", []) if not s["command"].startswith("#")]


# --- every case succeeds with a typed result --------------------------------------------------


@pytest.mark.parametrize("tool, args", CASES, ids=[f"{t}-{i}" for i, (t, _) in enumerate(CASES)])
async def test_every_case_returns_a_typed_result(offline_client, tool: str, args: dict) -> None:
    is_error, r = await call(offline_client, tool, args)
    assert not is_error, r.content[0].text
    body = r.structured_content
    assert body is not None
    assert json.loads(r.content[0].text) == body  # text and structured content agree
    if tool in PLAN_TOOLS:
        plan = PreparedPlan.model_validate(body)
        assert plan.stack in (CUR, LEG)
        assert plan.steps, "a plan without steps"
        for step in plan.steps + plan.verify:
            assert "PRIVATE_KEY=" not in step.command and "--private-key" not in step.command


@pytest.mark.parametrize("tool, args, needle", INVALID_CASES, ids=[f"{t}-{i}" for i, (t, _, _) in enumerate(INVALID_CASES)])
async def test_invalid_input_is_refused_with_a_reason(offline_client, tool: str, args: dict, needle: str) -> None:
    is_error, r = await call(offline_client, tool, args)
    text = r.content[0].text
    assert is_error, text
    assert needle.lower() in text.lower(), text


# --- every generated command runs in bash as intended ----------------------------------------

STUB = """#!{python}
import json, os, sys
with open(os.environ["STUB_CALLS"], "a") as fh:
    fh.write(json.dumps(sys.argv) + "\\n")
name = os.path.basename(sys.argv[0])
if name == "curl":
    print('{{"jsonrpc":"2.0","id":1,"result":{{"data":{{"raw_data":"0x00","index":"0x0","epoch_index":"0x0","output_hashes_siblings":[]}}}}}}')
elif name == "jq":
    sys.stdin.read()
    print("0x00")
elif name == "cast" and sys.argv[1:3] == ["wallet", "sign"]:
    print("0x" + "11" * 65)
"""
PROGRAMS = ("cast", "curl", "cartesi", "jq", "cartesi-rollups-cli", "cartesi-rollups-node", "git", "cargo", "printf", "wallet-sequencer-devnet")
ENV_VALUES = {
    "APP_ADDRESS": APP,
    "APP": "my-app",
    "SENDER_ADDRESS": USER,
    "SENDER": USER,
    "ACCOUNT": USER,
    "RPC_URL": "https://rpc.example/x",
    "NODE_RPC_URL": "https://node.example/rpc",
    "GRAPHQL_URL": "https://node.example/graphql",
    "KEYSTORE_ACCOUNT": "mykey",
    "DEVNET_MNEMONIC": "word word word",
    "DATABASE_URL": "postgres://u:p@h/db",
    "CLAIMER_KEY_FILE": "/k1",
    "PRT_KEY_FILE": "/k2",
    "QUORUM_ADDRESS": "0x" + "33" * 20,
    "SUBMITTER_ADDRESS": "0x" + "44" * 20,
    "SUBMITTER_KEY_FILE": "/k3",
    "INPUT_INDEX": "3",
    "DRIVE_ROOT_PROOF": "/p1",
    "ACCOUNT_PROOF": "/p2",
    "DRIVE_ROOT": "0x" + "00" * 32,
    "DRIVE_PROOF": "[]",
    "ACCOUNT_BYTES": "0x",
    "ACCOUNT_INDEX": "0",
    "ACCOUNT_SIBLINGS": "[]",
    "INPUT_BYTES": "0x",
    "DEST": "0x" + "11" * 20,
    "PAYLOAD": "0x",
    "PROOF": "((0,0,0x00,0x00,0x00,0x00,[],[]),0x)",
}


@pytest.fixture(scope="module")
def stub_path(tmp_path_factory) -> Path:
    bindir = tmp_path_factory.mktemp("stubs")
    for name in PROGRAMS:
        if name == "printf":
            continue
        path = bindir / name
        path.write_text(STUB.format(python=sys.executable))
        path.chmod(0o755)
    return bindir


def run_in_bash(cmd: str, stub_path: Path, tmp_path: Path) -> list[list[str]]:
    calls = tmp_path / "calls.jsonl"
    calls.unlink(missing_ok=True)
    (tmp_path / "my-app").mkdir(exist_ok=True)
    (tmp_path / "sequencer").mkdir(exist_ok=True)
    for name in ("voucher.json", "notice.json"):
        (tmp_path / name).write_text('{"data":{}}')
    seq_bin = tmp_path / "target" / "release" / "wallet-sequencer-devnet"
    seq_bin.parent.mkdir(parents=True, exist_ok=True)
    seq_bin.write_text(STUB.format(python=sys.executable))
    seq_bin.chmod(0o755)
    env = {"PATH": f"{stub_path}:/usr/bin:/bin", "STUB_CALLS": str(calls), "HOME": str(tmp_path), **ENV_VALUES}
    proc = subprocess.run(["bash", "-o", "pipefail", "-c", cmd], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=20)
    assert proc.returncode == 0, f"{cmd}\nstdout={proc.stdout}\nstderr={proc.stderr}"
    assert proc.stderr == "", f"{cmd}\nstderr={proc.stderr}"
    return [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is required")
@pytest.mark.parametrize("tool, args", [c for c in CASES if c[0] in PLAN_TOOLS], ids=[f"{t}-{i}" for i, (t, _) in enumerate(c for c in CASES if c[0] in PLAN_TOOLS)])
async def test_every_command_runs_in_bash(offline_client, stub_path, tmp_path, tool: str, args: dict) -> None:
    is_error, r = await call(offline_client, tool, args)
    assert not is_error, r.content[0].text
    for cmd in commands_of(r.structured_content):
        calls = run_in_bash(cmd, stub_path, tmp_path)
        if cmd.startswith(("cd ", "echo ", "export ", "printf ")) or "${RAW" in cmd:
            continue
        assert calls, f"no program ran: {cmd}"
        for argv in calls:
            assert os.path.basename(argv[0]) in PROGRAMS, argv
            for arg in argv[1:]:
                for var in ENV_VALUES:
                    assert f"${var}" not in arg, (cmd, arg)
            if os.path.basename(argv[0]) == "curl" and "-d" in argv:
                json.loads(argv[argv.index("-d") + 1])  # valid JSON after shell processing


def test_json_word_survives_quotes_and_placeholders() -> None:
    word = json_word({"application": "$APP_ADDRESS", "note": "it's \"quoted\" $HOME `x`"})
    out = subprocess.run(["bash", "-c", command(["printf", "%s", word])], env={"APP_ADDRESS": "0xabc", "HOME": "/h", "PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
    assert json.loads(out.stdout) == {"application": "0xabc", "note": "it's \"quoted\" $HOME `x`"}


# --- specific behaviours ---------------------------------------------------------------------


async def _plan(client, tool: str, args: dict) -> dict:
    is_error, r = await call(client, tool, args)
    assert not is_error, r.content[0].text
    return r.structured_content


async def test_devnet_mint_comes_before_the_cli_deposit(offline_client) -> None:
    body = await _plan(offline_client, "prepare_cartesi_command", {"command": "deposit erc20", "arguments": ["1.5"], "options": {"--token": TEST_TOKEN}})
    cmds = [s["command"] for s in body["steps"]]
    assert cmds[0].startswith("cast send " + TEST_TOKEN + " 'mint(address,uint256)'")
    assert " 1500000000000000000 " in cmds[0]  # 1.5 tokens at 18 decimals, in base units
    assert cmds[-1].startswith("cartesi deposit erc20")


async def test_usdc_mint_uses_six_decimals(offline_client) -> None:
    from tests.cartesi_cases import TEST_USDC

    body = await _plan(offline_client, "prepare_cartesi_command", {"command": "deposit erc20", "arguments": ["10"], "options": {"--token": TEST_USDC}})
    assert " 10000000 " in body["steps"][0]["command"]


async def test_batch_mint_uses_the_stacks_own_signature(offline_client) -> None:
    body = await _plan(offline_client, "prepare_cartesi_command", {"command": "deposit erc1155-batch", "arguments": ["1,2", "3,4"], "options": {"--token": TEST_MULTI}})
    assert "'mintBatch(address,uint256[],uint256[])'" in body["steps"][0]["command"]  # no bytes argument on this stack


async def test_legacy_send_erc20_approves_first_with_18_decimals(offline_client) -> None:
    from tests.cartesi_cases import LEG_TOKEN

    body = await _plan(offline_client, "prepare_cartesi_command", {"command": "send erc20", "options": {"--token": LEG_TOKEN, "--amount": "2"}, "stack": LEG})
    cmds = [s["command"] for s in body["steps"]]
    assert "'transfer(address,uint256)'" in cmds[0] and "--from 0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266" in cmds[0]
    assert "'approve(address,uint256)'" in cmds[1] and "2000000000000000000" in cmds[1]
    assert cmds[2].startswith("cartesi send erc20") and '--dapp "$APP_ADDRESS"' in cmds[2] and "--mnemonic-index 8" in cmds[2]


async def test_contract_call_refuses_chains_without_code_and_names_alternatives(offline_client) -> None:
    is_error, r = await call(offline_client, "prepare_contract_call", {"action": "add_input", "payload": "0x", "chain_id": 8453})
    assert is_error
    text = r.content[0].text
    assert "no code" in text and "Base Sepolia" in text and "Ethereum Sepolia" in text


async def test_contract_call_calldata_matches_cast(offline_client) -> None:
    body = await _plan(offline_client, "prepare_contract_call", {"action": "deposit_erc20", "application_address": APP, "token_address": TEST_TOKEN, "amount": "1000", "exec_layer_data": "0xbeef"})
    ours = body["data"]["calldata"]
    if shutil.which("cast") is None:
        pytest.skip("cast not installed")
    theirs = subprocess.run(["cast", "calldata", body["data"]["function"], TEST_TOKEN, APP, "1000", "0xbeef"], capture_output=True, text=True, check=True).stdout.strip()
    assert ours == theirs


async def test_output_execution_checks_type_and_acceptance(offline_client) -> None:
    body = await _plan(offline_client, "prepare_output_execution", {"application_address": APP, "output_index": 3})
    titles = [s["title"] for s in body["steps"]]
    assert any("Voucher" in t for t in titles) and any("accepted" in t for t in titles)
    expects = {s["title"]: s["expect"] for s in body["steps"]}
    assert any(e and e.startswith("0x237a816f") for e in expects.values())
    assert '"($IDX,[$SIBS])"' in body["steps"][-1]["command"] and "executeOutput(bytes,(uint64,bytes32[]))" in body["steps"][-1]["command"]


async def test_jsonrpc_decimal_index_becomes_hex(offline_client) -> None:
    body = await _plan(offline_client, "build_jsonrpc_request", {"method": "cartesi_getOutput", "params": {"application": "a", "output_index": 26}})
    assert body["data"]["request"]["params"]["output_index"] == "0x1a"
    assert any("converted 26" in n for n in body["notes"])


def _minimal_params(spec: dict, method: dict) -> dict:
    out = {}
    for p in method["params"]:
        if not p.get("required"):
            continue
        sch = openrpc._resolve(spec, p["schema"])
        if "oneOf" in sch:
            sch = openrpc._resolve(spec, sch["oneOf"][0])
        pat = sch.get("pattern", "")
        if "{64}" in pat:
            out[p["name"]] = "0x" + "11" * 32
        elif "{40}" in pat:
            out[p["name"]] = "0x" + "22" * 20
        elif "1," in pat:
            out[p["name"]] = "0x1"
        elif sch.get("type") == "integer":
            out[p["name"]] = 1
        else:
            out[p["name"]] = "my-app"
    return out


async def test_every_openrpc_method_builds(offline_client) -> None:
    s = get_stack(CUR)
    assert len(s.jsonrpc_methods()) == 32 and s.openrpc is not None
    for m in s.jsonrpc_methods():
        params = _minimal_params(s.openrpc, m)
        is_error, r = await call(offline_client, "build_jsonrpc_request", {"method": m["name"], "params": params})
        assert not is_error, (m["name"], params, r.content[0].text)
        req = r.structured_content["data"]["request"]
        assert req["method"] == m["name"] and set(req["params"]) == set(params)


async def test_decode_payloads(offline_client) -> None:
    from tests.cartesi_cases import ERC20_DEPOSIT, ERC20_PORTAL, LEG_ERC20_DEPOSIT, LEG_ERC20_PORTAL, NOTICE, VOUCHER

    d = await _plan(offline_client, "decode_payload", {"payload": ERC20_DEPOSIT, "msg_sender": ERC20_PORTAL})
    assert d["kind"] == "erc20" and d["fields"]["token"] == TEST_TOKEN and d["fields"]["value"] == str(10**18) and d["fields"]["exec_layer_data"] == "0xbeef"
    d = await _plan(offline_client, "decode_payload", {"payload": VOUCHER})
    assert d["kind"] == "voucher" and d["fields"]["value"] == "0" and d["inner"]["selector"] == "0xa9059cbb"
    assert "transfer(address,uint256)" in d["inner"]["known_functions"]
    d = await _plan(offline_client, "decode_payload", {"payload": NOTICE})
    assert d["kind"] == "notice" and d["fields"]["payload_text"] == "hello"
    d = await _plan(offline_client, "decode_payload", {"payload": LEG_ERC20_DEPOSIT, "msg_sender": LEG_ERC20_PORTAL, "stack": LEG})
    assert d["fields"]["success"] is True and d["fields"]["amount"] == "5"


async def test_decode_evm_advance_unwraps_a_deposit(offline_client) -> None:
    from tests.cartesi_cases import ERC20_DEPOSIT, ERC20_PORTAL

    s = get_stack(CUR)
    sig = s.signature("Inputs", "EvmAdvance")
    raw = "0x" + abi_mod.encode_call(sig, [31337, APP, ERC20_PORTAL, 10, 1700000000, 0, 4, ERC20_DEPOSIT]).hex()
    d = await _plan(offline_client, "decode_payload", {"payload": raw})
    assert d["kind"] == "evm_advance" and d["fields"]["index"] == "4"
    assert d["inner"]["kind"] == "erc20" and d["inner"]["fields"]["sender"].lower() == USER


async def test_encode_input_cli_equivalence(offline_client) -> None:
    body = await _plan(offline_client, "encode_input", {"encoding": "abi", "abi_types": "address,uint256", "values": [USER, "100"]})
    assert body["steps"][0]["command"].startswith("cartesi send --encoding abi --abi-params address,uint256")
    body = await _plan(offline_client, "encode_input", {"encoding": "abi", "abi_types": "uint256[],string", "values": [["1"], "a,b"]})
    assert body["steps"][0]["command"].startswith("cartesi send --encoding hex 0x")


@pytest.mark.skipif(shutil.which("cast") is None, reason="cast not installed")
async def test_eip712_digest_matches_cast_signing(offline_client, tmp_path) -> None:
    """Signing our typed data with cast must equal signing our digest directly: the digest is right."""
    body = await _plan(offline_client, "sequencer_build_userop", {"application_address": APP, "sender": USER, "nonce": 5, "max_fee": 1409, "data": "0x0102"})
    (tmp_path / "td.json").write_text(json.dumps(body["data"]["typed_data"]))
    key = "0x" + "01" * 32  # throwaway test key, used only inside this test
    sig_td = subprocess.run(["cast", "wallet", "sign", "--data", "--from-file", str(tmp_path / "td.json"), "--private-key", key], capture_output=True, text=True, check=True).stdout.strip()
    sig_raw = subprocess.run(["cast", "wallet", "sign", "--no-hash", body["data"]["eip712"]["digest"], "--private-key", key], capture_output=True, text=True, check=True).stdout.strip()
    assert sig_td == sig_raw


async def test_explain_bad_nonce(offline_client) -> None:
    body = await _plan(offline_client, "explain_sequencer_error", {"http_status": 422, "message": "bad nonce: expected 7, got 6"})
    assert any("nonce 7" in a for a in body["advice"])
    assert body["matched"][0]["code"] == "EXECUTION_REJECTED"


async def test_superseded_alpha_needs_no_rebuild(offline_client) -> None:
    body = await _plan(offline_client, "detect_cartesi_stack", {"cli_version": "2.0.0-alpha.42"})
    assert body["stack"] is None and body["support"] == "unsupported"
    assert any("no rebuild" in s for s in body["upgrade_steps"])


async def test_detect_unsupported_alpha_gives_upgrade_steps(offline_client) -> None:
    body = await _plan(offline_client, "detect_cartesi_stack", {"cli_version": "2.0.0-alpha.38"})
    assert body["stack"] is None and body["support"] == "unsupported"
    assert any("npm install -g @cartesi/cli@" in s for s in body["upgrade_steps"])


# --- no release facts in tool code -----------------------------------------------------------

TOOL_FILES = sorted(
    [*Path("src/server/tools/cartesi").glob("*.py"), Path("src/server/catalog.py"), Path("src/server/resources/stack_resources.py"), Path("src/server/prompts/cartesi_prompts.py"), *Path("src/local").glob("*.py")]
)


def test_no_release_facts_in_tool_code() -> None:
    from src.stacks.registry import load_stacks

    numbers: set[str] = set()
    function_names: set[str] = set()
    for s in load_stacks().values():
        m = s.manifest
        numbers |= {str(n) for n in (m.devnet.port, m.devnet.chain_id, *s.chain_ids()) if n >= 1000}  # small ids (1, 10) are everywhere
        function_names |= {ref.function for ref in m.contracts.portals.values()}
        function_names |= {m.outputs.execute, *(x for x in (m.outputs.validate_fn, m.outputs.was_executed) if x)}
        function_names |= {r.signature.split("(")[0] for r in m.contracts.removed_functions}
    patterns = {
        "address": re.compile(r"0x[0-9a-fA-F]{40}"),
        "selector": re.compile(r"(?<![0-9a-fA-Fx])0x[0-9a-fA-F]{8}(?![0-9a-fA-F])"),
        "version": re.compile(r"\d+\.\d+\.\d+-alpha|\balpha\.\d+"),
        "number": re.compile(r"\b(" + "|".join(sorted(numbers)) + r")\b"),
        "signature": re.compile(r"\b(" + "|".join(sorted(function_names)) + r")\("),
    }
    problems = []
    for path in TOOL_FILES:
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            for kind, pat in patterns.items():
                if pat.search(line):
                    problems.append(f"{path}:{lineno}: {kind}: {line.strip()[:120]}")
    assert not problems, "\n".join(problems)


# --- regressions from the independent review (Phase 3/4) -------------------------------------


@pytest.mark.parametrize(
    "tool, args",
    [
        ("prepare_inspect_request", {"application": "a", "payload": "x", "node_url": "http://localhost:8080/$(id)"}),
        ("prepare_inspect_request", {"application": "a", "payload": "x", "node_url": 'http://localhost:8080/";id;"'}),
        ("sequencer_submission_plan", {"sequencer_url": "http://localhost:3000/';id;'"}),
        ("sequencer_submission_plan", {"sequencer_url": "http://localhost:3000/$(id)"}),
        ("sequencer_devnet_plan", {"rpc_url": "http://127.0.0.1:8545/;id;"}),
        ("sequencer_devnet_plan", {"rpc_url": "http://127.0.0.1:8545/`id`"}),
    ],
)
async def test_shell_metacharacters_in_urls_are_refused(offline_client, tool: str, args: dict) -> None:
    is_error, r = await call(offline_client, tool, args)
    assert is_error and "not allowed in a URL" in r.content[0].text, r.content[0].text


async def test_query_string_urls_stay_one_word(offline_client, stub_path, tmp_path) -> None:
    body = await _plan(offline_client, "sequencer_devnet_plan", {"application_address": APP, "rpc_url": "http://127.0.0.1:8545/?a=1&b=2", "batch_submitter_address": USER})
    setup = next(s["command"] for s in body["steps"] if s["title"].startswith("setup"))
    # the prefix assignment reaches the command's environment: read it from a child shell
    probe = setup.replace("./target/release/wallet-sequencer-devnet setup", "sh -c 'printf %s \"$CARTESI_SEQUENCER_BLOCKCHAIN_HTTP_ENDPOINT\"'")
    out = subprocess.run(["bash", "-c", probe], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}).stdout
    assert out == "http://127.0.0.1:8545/?a=1&b=2"


async def test_inspect_text_body_starting_with_at_is_sent_as_text(offline_client) -> None:
    body = await _plan(offline_client, "prepare_inspect_request", {"application": "my-app", "payload": "@balance"})
    cmd = body["steps"][1]["command"]
    assert cmd.startswith("printf ") and "--data-binary @-" in cmd
    out = subprocess.run(["bash", "-c", cmd.split(" | ")[0]], capture_output=True).stdout
    assert out == b"@balance"


async def test_inspect_node_url_is_the_server_base(offline_client) -> None:
    body = await _plan(offline_client, "prepare_inspect_request", {"application": "my-app", "payload": "x", "node_url": "http://127.0.0.1:10012"})
    assert body["data"]["url"] == "http://127.0.0.1:10012/inspect/my-app"


@pytest.mark.parametrize("consensus, extra, expected", [
    ("authority", {}, {"INPUT_BOX", "APPLICATION_FACTORY", "SELF_HOSTED_APPLICATION_FACTORY"}),
    ("prt", {}, {"INPUT_BOX", "APPLICATION_FACTORY", "SELF_HOSTED_APPLICATION_FACTORY", "DAVE_APP_FACTORY"}),
    ("quorum", {"validators": ["0x" + "11" * 20]}, {"INPUT_BOX", "QUORUM_FACTORY"}),
])
async def test_deployment_exports_contract_addresses(offline_client, consensus: str, extra: dict, expected: set) -> None:
    body = await _plan(offline_client, "prepare_node_deployment", {"consensus": consensus, **extra})
    env_step = next(s["command"] for s in body["steps"] if s["title"].startswith("Configure"))
    exported = {m.group(1) for m in re.finditer(r"export CARTESI_CONTRACTS_([A-Z_]+)_ADDRESS=0x[0-9a-fA-F]{40}", env_step)}
    assert expected <= exported, exported


@pytest.mark.parametrize("bad", [1.9, True, "x", "3"])
async def test_withdrawal_config_needs_exact_integers(offline_client, bad) -> None:
    wc = {"guardian": "0x" + "11" * 20, "log2_leaves_per_account": bad, "log2_max_num_of_accounts": 10, "accounts_drive_start_index": 0, "withdrawal_output_builder": "0x" + "22" * 20}
    is_error, r = await call(offline_client, "prepare_node_deployment", {"withdrawal": wc})
    assert is_error and "integer" in r.content[0].text


async def test_devnet_contract_foreclose_is_sent_by_the_guardian(offline_client) -> None:
    body = await _plan(offline_client, "prepare_emergency_withdrawal", {"application_address": APP, "stage": "foreclose", "form": "contract"})
    cmd = next(s["command"] for s in body["steps"] if s["title"].startswith("Foreclose"))
    assert "--from " + get_stack(CUR).account("guardian").address in cmd


async def test_positional_values_starting_with_dash(offline_client) -> None:
    body = await _plan(offline_client, "prepare_cartesi_command", {"command": "send", "arguments": ["-hello"]})
    assert body["steps"][-1]["command"].endswith("cartesi send -- -hello")
    body = await _plan(offline_client, "encode_input", {"encoding": "string", "value": "-hello"})
    assert body["steps"][0]["command"] == "cartesi send --encoding string -- -hello"


@pytest.mark.skipif(shutil.which("cast") is None, reason="cast not installed")
async def test_encode_input_cast_cross_check_handles_tuples(offline_client) -> None:
    body = await _plan(offline_client, "encode_input", {"encoding": "abi", "abi_types": "(uint256,address),bool", "values": [["1", USER], True]})
    out = subprocess.run(["bash", "-c", body["verify"][0]["command"]], capture_output=True, text=True).stdout.strip()
    assert out == body["data"]["payload"]


@pytest.mark.parametrize("tool, args, needle", [
    ("encode_input", {"encoding": "abi", "abi_types": "uint256", "values": ["1_000"]}, "not an integer"),
    ("decode_payload", {"payload": "0x415bf363"}, "does not decode"),
    ("build_jsonrpc_request", {"method": "getOutput", "params": {"application": "my-app", "output_index": "²"}}, "does not match"),
    ("build_jsonrpc_request", {"method": "getOutput", "params": {"application": "my-app\n", "output_index": "0x1"}}, "does not match"),
])
async def test_malformed_values_get_a_clean_reason(offline_client, tool: str, args: dict, needle: str) -> None:
    is_error, r = await call(offline_client, tool, args)
    assert is_error and needle in r.content[0].text, r.content[0].text


async def test_placeholder_port_does_not_crash(offline_client) -> None:
    body = await _plan(offline_client, "prepare_cartesi_command", {"command": "run", "options": {"--port": "$PORT"}})
    assert any("placeholder $PORT" in n for n in body["notes"])
    body = await _plan(offline_client, "prepare_cartesi_command", {"command": "run", "options": {"--listen-port": "$PORT"}, "stack": LEG})
    assert body["steps"]


async def test_legacy_points_at_the_default_stack(offline_client) -> None:
    from src.stacks.registry import default_stack

    body = await _plan(offline_client, "prepare_inspect_request", {"payload": "hi", "stack": LEG})
    assert default_stack().id in body["warnings"][0]


async def test_superseded_stack_resources_are_refused(offline_client) -> None:
    with pytest.raises(Exception, match="not supported"):
        await offline_client.read_resource("cartesi://stack/cli-2.0.0-alpha.42/contracts/31337")


async def test_verify_steps_read_real_application_fields(offline_client) -> None:
    body = await _plan(offline_client, "prepare_cartesi_command", {"command": "run"})
    rpc_verify = next(s for s in body["verify"] if "listApplications" in s["command"])
    assert "enabled" in rpc_verify["command"] and "status" in rpc_verify["command"] and "state" not in rpc_verify["command"]


def test_quoting_helpers_only_expand_whole_placeholders() -> None:
    from src.server.tools.cartesi._common import InvalidInput, array_word

    word = json_word({"note": '"$USER', "app": "$APP"})
    out = subprocess.run(["bash", "-c", command(["printf", "%s", word])], env={"USER": "alice", "APP": "0xabc", "PATH": "/usr/bin:/bin"}, capture_output=True, text=True).stdout
    assert json.loads(out) == {"note": '"$USER', "app": "0xabc"}
    with pytest.raises(InvalidInput):
        array_word(["1", "$(id -un)"])
