"""App-specific sequencer tools (experimental; public routes only): build a user op, plan submission, run a devnet,
explain errors. Facts come from the stack's `sequencer` section and the sequencer's OpenAPI file."""

from __future__ import annotations

import json
import re
import shlex
from typing import Any

from pydantic import BaseModel, Field

from src.server.tools._envelope import READ_ONLY
from src.server.tools.cartesi._common import (
    EXECUTION_NOTE,
    InvalidInput,
    PreparedPlan,
    Raw,
    Step,
    Support,
    app_ref,
    base_plan,
    check_address,
    check_hex,
    check_int,
    check_url,
    command,
    contract_address,
    dq,
    guarded,
    is_placeholder,
    json_word,
    resolve_stack,
)
from src.stacks import abi as abi_mod
from src.stacks.keccak import keccak256
from src.stacks.registry import Stack

U32_MAX = 2**32 - 1
U16_MAX = 2**16 - 1


def _sequencer(s: Stack):
    if s.manifest.sequencer is None:
        raise InvalidInput(f"Stack {s.id} has no app-specific sequencer integration.", next_steps=["Use the current stack (the sequencer pins rollups-contracts of that stack)."])
    return s.manifest.sequencer


def _type_string(name: str, fields: list[dict]) -> str:
    return f"{name}(" + ",".join(f"{f['type']} {f['name']}" for f in fields) + ")"


def eip712_digest(eip: dict, chain_id: int, app: str, nonce: int, max_fee: int, data: bytes) -> dict[str, str]:
    """EIP-712 digest of a UserOp, computed from the manifest's domain and type definitions."""
    domain_type = _type_string("EIP712Domain", eip["domain_fields"])
    op_type = _type_string(eip["primary_type"], eip["fields"])
    domain_values = {"name": keccak256(eip["name"].encode()), "version": keccak256(eip["version"].encode()), "chainId": chain_id, "verifyingContract": app}
    enc_types, enc_vals = ["bytes32"], [keccak256(domain_type.encode())]
    for f in eip["domain_fields"]:
        enc_types.append("bytes32" if f["type"] in ("string", "bytes") else f["type"])
        enc_vals.append(domain_values[f["name"]])
    domain_sep = keccak256(abi_mod.encode(enc_types, enc_vals))
    msg_values = {"nonce": nonce, "max_fee": max_fee, "data": keccak256(data)}
    op_types, op_vals = ["bytes32"], [keccak256(op_type.encode())]
    for f in eip["fields"]:
        op_types.append("bytes32" if f["type"] in ("string", "bytes") else f["type"])
        op_vals.append(msg_values[f["name"]])
    struct_hash = keccak256(abi_mod.encode(op_types, op_vals))
    digest = keccak256(b"\x19\x01" + domain_sep + struct_hash)
    return {"domain_type": domain_type, "type": op_type, "domain_separator": "0x" + domain_sep.hex(), "struct_hash": "0x" + struct_hash.hex(), "digest": "0x" + digest.hex()}


def typed_data(eip: dict, chain_id: int | str, app: str, message: dict[str, Any]) -> dict[str, Any]:
    return {
        "types": {"EIP712Domain": eip["domain_fields"], eip["primary_type"]: eip["fields"]},
        "primaryType": eip["primary_type"],
        "domain": {"name": eip["name"], "version": eip["version"], "chainId": chain_id, "verifyingContract": app},
        "message": message,
    }


def _signer_flags(s: Stack, chain_id: int, plan: PreparedPlan) -> list[str | Raw]:
    if chain_id == s.manifest.devnet.chain_id:
        acct = s.account("default_sender")
        plan.placeholders["DEVNET_MNEMONIC"] = "The public anvil test mnemonic (anvil prints it at startup). Devnet only."
        return ["--mnemonic", "$DEVNET_MNEMONIC", "--mnemonic-index", str(acct.index)]
    plan.placeholders["KEYSTORE_ACCOUNT"] = "A cast keystore account of the sender (`cast wallet import <name> --interactive`)."
    return ["--account", "$KEYSTORE_ACCOUNT"]


async def sequencer_build_userop(
    application_address: str,
    sender: str,
    nonce: int,
    max_fee: int,
    data: str,
    chain_id: int | None = None,
    sequencer_url: str | None = None,
    stack: str | None = None,
) -> PreparedPlan:
    """Build an app-sequencer user operation: the EIP-712 typed data to sign, its digest, the `cast wallet sign`
    command and the `POST /tx` body (signature left as $SIG). Signing happens on your machine. Experimental.

    nonce: uint32 from GET /nonce. max_fee: uint16 log-space fee, use suggested_max_fee from GET /fee.
    data: the app's method payload, 0x-hex.
    """
    s = resolve_stack(stack)
    seq = _sequencer(s)
    app = check_address(application_address, "application_address", allow_placeholder=False)
    who = check_address(sender, "sender", allow_placeholder=False)
    check_int(nonce, "nonce", 0, U32_MAX - 1)
    check_int(max_fee, "max_fee", 0, U16_MAX)
    payload = check_hex(data, "data", allow_placeholder=False) or "0x"
    cid = s.manifest.devnet.chain_id if chain_id is None else check_int(chain_id, "chain_id", 1)
    assert app and who and cid is not None
    url = check_url(sequencer_url, "sequencer_url") or seq.public_url
    eip = seq.eip712
    message = {"nonce": nonce, "max_fee": max_fee, "data": payload}
    td = typed_data(eip, cid, app, message)
    hashes = eip712_digest(eip, cid, app, nonce, max_fee, bytes.fromhex(payload[2:]))
    body = {"message": message, "signature": "$SIG", "sender": who}
    body_len = len(json.dumps({**body, "signature": "0x" + "00" * 65}, separators=(",", ":")))
    if body_len > seq.body_limit_bytes:
        raise InvalidInput(f"The POST /tx body would be {body_len} bytes; the sequencer accepts at most {seq.body_limit_bytes}.")

    plan = base_plan(s, f"User op nonce {nonce} for {app} on chain {cid} (sequencer {seq.version}, {seq.status}).", notes=[EXECUTION_NOTE, seq.fee_note, seq.nonce_note, eip["sender_note"]])
    plan.warnings.append(f"The sequencer integration is {seq.status}: {seq.notes[0] if seq.notes else ''}".strip())
    signer = _signer_flags(s, cid, plan)
    plan.steps += [
        Step(title="Save the typed data", command=f"printf '%s' {json_word(td).text} > userop.json", expect="userop.json"),
        Step(title="Sign it (EIP-712, eth_signTypedData_v4) on your machine", command="SIG=$(" + command(["cast", "wallet", "sign", "--data", "--from-file", "userop.json", *signer]) + ")", expect="A 65-byte signature (0x + 130 hex digits)."),
        Step(title="Check the signature recovers the sender", command=command(["cast", "wallet", "verify", "--address", who, "--data", "--from-file", "userop.json", "$SIG"]), expect="Validation succeeded."),
        Step(
            title="Submit it",
            command=command(["curl", "-s", "-X", "POST", url.rstrip("/") + "/tx", "-H", "Content-Type: application/json", "-d", json_word(body)]),
            expect='{"ok":true,"sender":...,"nonce":N} (a soft confirmation). Errors: {"ok":false,"code",...}; see explain_sequencer_error.',
        ),
    ]
    plan.verify.append(Step(title="The sender's next nonce advanced", command=command(["curl", "-s", f"{url.rstrip('/')}/nonce?sender={who}"]) + " | jq .next_nonce", expect=str(nonce + 1)))
    plan.data = {"typed_data": td, "eip712": hashes, "tx_body": body, "body_bytes_with_signature": body_len, "sequencer_url": url}
    return plan


async def sequencer_submission_plan(
    application_address: str | None = None,
    sender: str | None = None,
    chain_id: int | None = None,
    sequencer_url: str | None = None,
    stack: str | None = None,
) -> PreparedPlan:
    """The client flow for submitting to the app sequencer: assert the domain, read nonce and fee, sign, POST /tx,
    and recover from a bad nonce. Experimental; public routes only."""
    s = resolve_stack(stack)
    seq = _sequencer(s)
    app, ph = app_ref(application_address)
    who = check_address(sender, "sender") or "$SENDER"
    cid = s.manifest.devnet.chain_id if chain_id is None else chain_id
    url = (check_url(sequencer_url, "sequencer_url") or seq.public_url).rstrip("/")
    eip = seq.eip712
    served_app = app if is_placeholder(app) else abi_mod.checksum_address(app)  # /domain serves EIP-55
    expected = {"name": eip["name"], "version": eip["version"], "chainId": cid, "verifyingContract": served_app}
    plan = base_plan(s, f"Submitting user ops to the app sequencer at {url} ({seq.status}).", notes=[EXECUTION_NOTE, *seq.flow_rules])
    plan.placeholders.update(ph)
    if who == "$SENDER":
        plan.placeholders["SENDER"] = "The user's address."
    if is_placeholder(app):
        plan.notes.append("verifyingContract in the domain is the application address: the domain check needs the real address (checksummed, as the sequencer serves it).")
    erc20 = contract_address(s, "Erc20Portal", cid) if str(cid) in s.deployments else None
    plan.preconditions += [
        f"The user has a fee balance in the app: deposit the app's fee token through the Erc20Portal{f' ({erc20})' if erc20 else ''} first (a direct input).",
        f"Public routes only: {', '.join(seq.public_routes)}.",
    ]
    nonce_url = f"{url}/nonce?sender={who}"
    nonce_word = dq(nonce_url) if is_placeholder(who) else nonce_url
    domain_check = (
        f".name == {json.dumps(eip['name'])} and .version == {json.dumps(eip['version'])} and .chainId == {int(cid)} "
        "and .verifyingContract == $app"
    )
    plan.steps += [
        Step(title="1. Assert the domain (never sign whatever the server returns)", command=command(["curl", "-s", f"{url}/domain"]) + " | " + command(["jq", "-e", "--arg", "app", served_app, domain_check]), expect="true"),
        Step(title="2. Read the next nonce", command="NONCE=$(" + command(["curl", "-s", nonce_word]) + " | jq -r .next_nonce)", expect="An integer (a hint, not a reservation)."),
        Step(title="3. Read the fee", command="MAX_FEE=$(" + command(["curl", "-s", f"{url}/fee"]) + " | jq -r .suggested_max_fee)", expect="An integer (log-space)."),
        Step(title="4. Build and sign the user op", command="# call sequencer_build_userop with nonce=$NONCE, max_fee=$MAX_FEE and your data, then run its sign step", expect="SIG holds the signature."),
        Step(title="5. Submit (POST /tx)", command="# run the submit step from sequencer_build_userop", expect='{"ok":true,...}'),
        Step(title="6. On 422 'bad nonce: expected N', re-read the nonce and re-sign", command=command(["curl", "-s", nonce_word]) + " | jq .next_nonce", expect="The expected nonce."),
    ]
    plan.data = {"expected_domain": expected, "routes": seq.public_routes, "excluded_routes": seq.excluded_routes, "body_limit_bytes": seq.body_limit_bytes, "errors": [e.model_dump() for e in seq.errors]}
    plan.warnings.append(seq.notes[0] if seq.notes else f"The sequencer integration is {seq.status}.")
    return plan


async def sequencer_devnet_plan(
    application_address: str | None = None,
    rpc_url: str | None = None,
    batch_submitter_address: str | None = None,
    fixed_log_gas_price: int = 0,
    data_dir: str = "sequencer-data",
    stack: str | None = None,
) -> PreparedPlan:
    """How to run the app sequencer next to a devnet: build the devnet binary, `setup` (no key) then `run` (submitter
    key), with the CARTESI_SEQUENCER_* variables and the known gotchas. Experimental."""
    s = resolve_stack(stack)
    seq = _sequencer(s)
    m = s.manifest
    app, ph = app_ref(application_address)
    rpc = check_url(rpc_url, "rpc_url") or s.devnet_url(m.devnet.chain_url) or ""
    submitter = check_address(batch_submitter_address, "batch_submitter_address") or "$SUBMITTER_ADDRESS"
    check_int(fixed_log_gas_price, "fixed_log_gas_price", -32768, 32767)
    if not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", data_dir):
        raise InvalidInput("data_dir must be a simple path.")
    loopback = bool(re.match(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:|/|$)", rpc))
    tag = m.components["sequencer"]["tag"]
    repo = m.components["sequencer"]["repo"]
    plan = base_plan(s, f"Run sequencer {seq.version} ({seq.status}) against the devnet chain.", notes=[EXECUTION_NOTE, seq.fee_oracle_note, *seq.notes])
    plan.placeholders.update(ph)
    if submitter == "$SUBMITTER_ADDRESS":
        plan.placeholders["SUBMITTER_ADDRESS"] = "A dedicated, funded address equal to the sequencer address compiled into your canonical machine."
    plan.placeholders["SUBMITTER_KEY_FILE"] = "A file holding the submitter's private key (first line), never an inline key."
    plan.preconditions += [
        "Rust (the version in the sequencer's rust-toolchain.toml) and git.",
        "The application is deployed from the sequencer's canonical machine image, whose compiled sequencer address equals the batch submitter.",
        *seq.flow_rules[:1],
    ]
    insecure = [] if loopback else ["CARTESI_SEQUENCER_ALLOW_INSECURE_RPC=true"]
    common = [f"CARTESI_SEQUENCER_BLOCKCHAIN_HTTP_ENDPOINT={rpc}", f"CARTESI_SEQUENCER_DATA_DIR={data_dir}", *insecure]
    setup_env = [*common, f"CARTESI_SEQUENCER_BLOCKCHAIN_ID={m.devnet.chain_id}", f"CARTESI_SEQUENCER_APP_ADDRESS={app}", f"CARTESI_SEQUENCER_BATCH_SUBMITTER_ADDRESS={submitter}", f"CARTESI_SEQUENCER_FEE_ORACLE_FIXED_LOG_GAS_PRICE={fixed_log_gas_price}"]
    run_env = [*common, "CARTESI_SEQUENCER_AUTH_PRIVATE_KEY_FILE=$SUBMITTER_KEY_FILE"]

    def env_cmd(env: list[str], sub: str) -> str:
        parts = []
        for e in env:
            k, _, v = e.partition("=")
            parts.append(f"{k}={dq(v).text}" if is_placeholder(v) else f"{k}={shlex.quote(v)}")
        return " ".join(parts) + f" ./target/release/wallet-sequencer-devnet {sub}"

    plan.steps += [
        Step(title="Get the sequencer source at the release tag", command=command(["git", "clone", "--depth", "1", "--branch", tag, f"https://github.com/{repo}.git"]) + " && cd sequencer"),
        Step(title="Build the devnet binary (the released binary uses the Sepolia config)", command="cargo build --release -p wallet-sequencer --bin wallet-sequencer-devnet", expect="target/release/wallet-sequencer-devnet"),
        Step(title="setup (L1-read-only, idempotent; no key)", command=env_cmd(setup_env, "setup"), expect="Exit 0. Exit 20 means wait: the app's deployment block is not safe yet; retry."),
        Step(title="run (submitter key from a file)", command=env_cmd(run_env, "run"), expect=f"Listening on {seq.public_url} (public) and {seq.internal_listener}."),
    ]
    plan.verify += [
        Step(title="The domain is served", command=command(["curl", "-s", f"{seq.public_url}/domain"]), expect=f'{{"name":"{seq.eip712["name"]}","version":"{seq.eip712["version"]}","chainId":{m.devnet.chain_id},"verifyingContract":"<app>"}}'),
        Step(title="A fee is quoted", command=command(["curl", "-s", f"{seq.public_url}/fee"]), expect="{fee, recommended_fee, suggested_max_fee}; 503 until the first frame opens (needs moving safe blocks)."),
    ]
    plan.warnings += seq.gotchas
    if not loopback:
        plan.notes.append("The RPC is not on loopback, so CARTESI_SEQUENCER_ALLOW_INSECURE_RPC=true is set on every subcommand.")
    plan.data = {"env": seq.env, "subcommands": seq.subcommands, "exit_codes": [e.model_dump() for e in seq.exit_codes], "repo": repo, "tag": tag}
    return plan


class SequencerExplanation(BaseModel):
    stack: str
    support: Support
    matched: list[dict[str, Any]]
    advice: list[str] = Field(default_factory=list)
    all_errors: list[dict[str, Any]]
    all_exit_codes: list[dict[str, Any]]


async def explain_sequencer_error(
    http_status: int | None = None,
    code: str | None = None,
    message: str = "",
    exit_code: int | None = None,
    stack: str | None = None,
) -> SequencerExplanation:
    """Explain an app-sequencer HTTP error ({"ok":false,"code","message"} with its status) or a process exit code,
    and say what to do next."""
    s = resolve_stack(stack)
    seq = _sequencer(s)
    if http_status is None and code is None and exit_code is None and not message:
        raise InvalidInput("Pass http_status and/or code (HTTP errors), or exit_code (process exits), optionally with message.")
    matched: list[dict[str, Any]] = []
    for e in seq.errors:
        if (http_status is None or e.status == http_status) and (code is None or (e.code or "").upper() == code.upper()) and (http_status is not None or code is not None):
            matched.append(e.model_dump())
    if exit_code is not None:
        matched += [x.model_dump() for x in seq.exit_codes if x.code == exit_code]
        if exit_code in (134,):
            matched.append({"code": 134, "meaning": "SIGABRT: a diagnosed terminal runtime fault", "action": "Operator action required; read the logs."})
    advice: list[str] = []
    if message:
        m = re.search(r"bad nonce: expected (\d+), got (\d+)", message)
        if m:
            advice.append(f"Re-sign with nonce {m.group(1)} (you sent {m.group(2)}). Keep one op in flight per sender; GET /nonce is only a hint.")
        if "fee" in message.lower():
            advice.append("Re-read GET /fee and sign with max_fee >= suggested_max_fee; the op pays the frame fee, not max_fee.")
        if "balance" in message.lower():
            advice.append("Deposit the fee token through the Erc20Portal first; fees come from that balance.")
    if not matched and not advice:
        advice.append("No exact match: check the status and code against the lists below.")
    return SequencerExplanation(
        stack=s.id,
        support=s.status,
        matched=matched,
        advice=advice,
        all_errors=[e.model_dump() for e in seq.errors],
        all_exit_codes=[e.model_dump() for e in seq.exit_codes],
    )


def register(server) -> None:
    server.add_tool(guarded(sequencer_build_userop), name="sequencer_build_userop", annotations=READ_ONLY)
    server.add_tool(guarded(sequencer_submission_plan), name="sequencer_submission_plan", annotations=READ_ONLY)
    server.add_tool(guarded(sequencer_devnet_plan), name="sequencer_devnet_plan", annotations=READ_ONLY)
    server.add_tool(guarded(explain_sequencer_error), name="explain_sequencer_error", annotations=READ_ONLY)
