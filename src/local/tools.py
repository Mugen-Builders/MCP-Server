"""Local-mode tools: read the developer's project and query local Cartesi services.

They never sign or send transactions and hold no keys. Hosts are loopback-only by default (src.local.net).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import anyio
import anyio.to_thread
from pydantic import BaseModel, Field

from src.local import net
from src.server.tools._envelope import READ_ONLY_OPEN_WORLD
from src.server.tools.cartesi._common import (
    UINT64_MAX,
    InvalidInput,
    PreparedPlan,
    Raw,
    Step,
    Support,
    base_plan,
    chain_context,
    check_address,
    check_int,
    command,
    guarded,
    resolve_stack,
)
from src.server.tools.cartesi.codec_tools import decode_payload
from src.server.tools.cartesi.stack_tools import StackDetection, detect_cartesi_stack
from src.stacks import openrpc
from src.stacks.registry import Stack

MAX_FILE_BYTES = 200_000
_HEX = re.compile(r"0x(?:[0-9a-fA-F]{2})*")
_HEX_UINT = re.compile(r"0x[0-9a-fA-F]{1,16}")
_HASH = re.compile(r"0x[0-9a-fA-F]{64}")


class LocalResult(BaseModel):
    stack: str
    support: Support
    summary: str
    data: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def _node_url(s: Stack, node_url: str | None) -> str:
    url = node_url or s.devnet_url(s.manifest.devnet.jsonrpc_url)
    if not url:
        raise InvalidInput(f"{s.id} has no JSON-RPC endpoint (rollups-node 1.5 serves GraphQL).")
    return net.check_local_url(url, "node_url")


async def _rpc(s: Stack, url: str, method: str, params: dict[str, Any]) -> Any:
    if s.openrpc is None:
        raise InvalidInput(f"{s.id} has no JSON-RPC API.")
    m = s.jsonrpc_method(method)
    if m is None:
        raise InvalidInput(f"{method} is not a method of this node.", next_steps=[f"Methods: {', '.join(sorted(x['name'] for x in s.jsonrpc_methods()))}."])
    try:
        clean, _ = openrpc.coerce_and_validate(s.openrpc, m, params)
    except openrpc.ParamError as exc:
        raise InvalidInput(str(exc)) from exc
    status, body = await net.post_json(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": clean})
    if not isinstance(body, dict):
        raise InvalidInput(f"Unexpected JSON-RPC response (HTTP {status}).")
    if "error" in body:
        err = body["error"] if isinstance(body["error"], dict) else {"message": str(body["error"])}
        code = str(err.get("code"))
        note = (s.manifest.node.jsonrpc.error_notes.get(code) if s.manifest.node.jsonrpc else None) or ""
        raise InvalidInput(f"{method} failed with {code}: {err.get('message')}. {note}".strip(), data={"error": err})
    return body.get("result")


def _data(result: Any, what: str) -> dict:
    """result.data as a dict, or a clean error when the node's answer has another shape."""
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict):
        raise InvalidInput(f"The node returned an unexpected answer for {what}: {str(result)[:200]}")
    return data


def _read_project(project_path: str) -> dict[str, str]:
    root = Path(project_path).expanduser()
    if not root.is_dir():
        raise InvalidInput(f"{project_path} is not a directory.")
    texts: dict[str, str] = {}
    for name, key in (("Dockerfile", "dockerfile"), ("cartesi.toml", "cartesi_toml"), ("package.json", "package_json")):
        f = root / name
        if f.is_file():
            if f.stat().st_size > MAX_FILE_BYTES:
                raise InvalidInput(f"{f} is larger than {MAX_FILE_BYTES} bytes.")
            texts[key] = f.read_text(errors="replace")
    if not texts:
        raise InvalidInput(f"No Dockerfile, cartesi.toml or package.json in {project_path}.", next_steps=["Point project_path at the application directory, or call detect_cartesi_stack with `cartesi --version` output."])
    return texts


async def local_detect_stack(project_path: str) -> StackDetection:
    """Read cartesi.toml, Dockerfile and package.json from a local project directory and identify its stack."""
    texts = await anyio.to_thread.run_sync(_read_project, project_path)
    result = await detect_cartesi_stack(**texts)
    if result.stack is None and not any(e.source == "cli_version" for e in result.evidence):
        result.conflicts.append("No CLI version was read: run `cartesi --version` and pass it to detect_cartesi_stack for a definite answer.")
    return result


async def local_node_query(method: str, params: dict[str, Any] | None = None, node_url: str | None = None, stack: str | None = None) -> LocalResult:
    """Call the local rollups-node JSON-RPC API (default: the devnet's /rpc) with params validated against its OpenRPC spec."""
    s = resolve_stack(stack)
    url = _node_url(s, node_url)
    name = method if method.startswith(("cartesi_", "rpc.")) else f"cartesi_{method}"
    result = await _rpc(s, url, name, dict(params or {}))
    return LocalResult(stack=s.id, support=s.status, summary=f"{name} from {url}", data={"result": result})


async def local_get_output_proof(
    application: str,
    output_index: int,
    node_url: str | None = None,
    rpc_url: str | None = None,
    chain_id: int | None = None,
    stack: str | None = None,
) -> PreparedPlan:
    """Fetch an output and its proof from the local node, check it, and return a ready `executeOutput` (or
    `validateOutput` for notices) command with the real values filled in and a signer placeholder."""
    s = resolve_stack(stack)
    if s.is_legacy:
        raise InvalidInput(f"{s.id} serves proofs through GraphQL; use prepare_output_execution with input_index.")
    check_int(output_index, "output_index", 0, UINT64_MAX)
    url = _node_url(s, node_url)
    m = s.manifest
    data = _data(await _rpc(s, url, "cartesi_getOutput", {"application": application, "output_index": hex(output_index)}), "cartesi_getOutput")
    raw, index, sibs, epoch = data.get("raw_data"), data.get("index"), data.get("output_hashes_siblings"), data.get("epoch_index")
    if not (isinstance(raw, str) and _HEX.fullmatch(raw)) or not (isinstance(index, str) and _HEX_UINT.fullmatch(index)):
        raise InvalidInput("The node returned malformed output data (raw_data or index are not hex).")
    if sibs is not None and not (isinstance(sibs, list) and all(isinstance(x, str) and _HASH.fullmatch(x) for x in sibs)):
        raise InvalidInput("The node returned malformed output data (siblings are not 32-byte hashes).")
    ctx = chain_context(s, chain_id, rpc_url, None)
    plan = base_plan(s, f"Output {output_index} of {application}.")
    plan.placeholders.update(ctx.placeholders)
    app_addr = _data(await _rpc(s, url, "cartesi_getApplication", {"application": application}), "cartesi_getApplication").get("iapplication_address")
    if not isinstance(app_addr, str):
        raise InvalidInput(f"Could not read the address of {application} from the node.")
    try:
        check_address(app_addr, "the node's iapplication_address", allow_placeholder=False)  # it goes into commands
    except InvalidInput as exc:
        raise InvalidInput(f"The node returned a malformed application address: {exc}") from exc
    outputs_abi = m.contracts.outputs_contract or ""
    kind = next((k for k in ("Voucher", "Notice", "DelegateCallVoucher") if raw.startswith(s.selector(outputs_abi, k))), "unknown")
    status = None
    if isinstance(epoch, str) and _HEX_UINT.fullmatch(epoch):
        status = _data(await _rpc(s, url, "cartesi_getEpoch", {"application": application, "epoch_index": epoch}), "cartesi_getEpoch").get("status")
    plan.data = {"raw_data": raw, "index": index, "epoch_index": epoch, "epoch_status": status, "kind": kind, "application_address": app_addr, "siblings": sibs, "executed_tx": data.get("execution_transaction_hash")}
    if sibs is None:
        plan.warnings.append("No proof yet: output_hashes_siblings is null until the epoch's claim is computed. Wait for the epoch to close.")
        plan.summary += " Proof not available yet."
        plan.steps.append(Step(title="Check again later", command=command(["cartesi", "status"]), expect="The epoch of this output is closed."))
        return plan
    if len(sibs) != m.contracts.output_siblings:
        raise InvalidInput(f"The node returned {len(sibs)} siblings; expected {m.contracts.output_siblings}.")
    if status != "CLAIM_ACCEPTED":
        plan.warnings.append(f"Epoch status is {status}: execution reverts until the claim is accepted (after the claim staging period).")
    appc = m.contracts.application_contract
    idx = int(index, 16)  # raw_data, index and siblings were checked as strict hex above: they go into commands
    joined = ",".join(sibs)
    proof = Raw(f'"({idx},[{joined}])"')
    validate = command(["cast", "call", app_addr, s.signature(appc, m.outputs.validate_fn or ""), raw, proof, "--rpc-url", ctx.rpc])
    plan.steps.append(Step(title="Validate the proof (dry run)", command=validate, expect="No revert."))
    if kind != "Notice":
        was = s.cast_signature(appc, m.outputs.was_executed or "")
        plan.steps.append(Step(title="Check it was not executed", command=command(["cast", "call", app_addr, was, str(idx), "--rpc-url", ctx.rpc]), expect="false"))
        plan.steps.append(Step(title="Execute it", command=command(["cast", "send", app_addr, s.signature(appc, m.outputs.execute), raw, proof, *ctx.signer, "--rpc-url", ctx.rpc]), expect="status 1 (success)"))
    plan.notes.append("The values above were read from your node just now; the server did not sign or send anything.")
    return plan


async def local_inspect(application: str, payload: str = "", payload_encoding: Literal["text", "hex"] = "text", node_url: str | None = None, stack: str | None = None) -> LocalResult:
    """Send an inspect request to the local node and decode the reports (hex and, when printable, text)."""
    s = resolve_stack(stack)
    m = s.manifest
    if payload_encoding == "hex":
        if not _HEX.fullmatch(payload):
            raise InvalidInput("payload must be 0x-hex with an even number of digits when payload_encoding is 'hex'.")
        raw = bytes.fromhex(payload[2:])
    else:
        raw = payload.encode()
    if m.inspect.max_bytes and len(raw) > m.inspect.max_bytes:
        raise InvalidInput(f"payload is larger than {m.inspect.max_bytes} bytes.")
    if m.inspect.method == "POST":
        base = node_url.rstrip("/") + "/inspect/" + quote(application, safe="") if node_url else s.devnet_url(m.devnet.inspect_url, application=quote(application, safe="")) or ""
        status, body = await net.post_bytes(net.check_local_url(base, "node_url"), raw)
    else:
        prefix = (node_url.rstrip("/") + "/inspect/") if node_url else s.devnet_url(m.devnet.inspect_url, payload="") or ""
        status, body = await net.get_text_json(net.check_local_url(prefix + quote(raw.decode("utf-8", "replace"), safe=""), "node_url"))
    reports = []
    for r in (body.get("reports") or []) if isinstance(body, dict) else []:
        hx = r.get("payload", "")
        text = None
        try:
            text = bytes.fromhex(hx[2:]).decode()
        except (ValueError, UnicodeDecodeError):
            pass
        reports.append({"payload": hx, "text": text})
    warnings = [] if status == 200 else [f"HTTP {status}. {m.inspect.errors or ''}".strip()]
    return LocalResult(stack=s.id, support=s.status, summary=f"Inspect {application}: HTTP {status}, status {body.get('status') if isinstance(body, dict) else '?'}", data={"http_status": status, "response": body, "reports": reports}, warnings=warnings)


async def local_decode_input(application: str, input_index: int, node_url: str | None = None, stack: str | None = None) -> LocalResult:
    """Fetch an input from the local node and decode it (EvmAdvance, and the deposit inside it when a portal sent it)."""
    s = resolve_stack(stack)
    check_int(input_index, "input_index", 0, UINT64_MAX)
    url = _node_url(s, node_url)
    data = _data(await _rpc(s, url, "cartesi_getInput", {"application": application, "input_index": hex(input_index)}), "cartesi_getInput")
    raw = data.get("raw_data")
    if raw is not None and not (isinstance(raw, str) and _HEX.fullmatch(raw)):
        raise InvalidInput("The node returned malformed input data (raw_data is not hex).")
    decoded = await decode_payload(raw, kind="evm_advance", stack=s.id) if raw else None
    return LocalResult(
        stack=s.id,
        support=s.status,
        summary=f"Input {input_index} of {application}: status {data.get('status')}",
        data={"node": {k: data.get(k) for k in ("index", "status", "epoch_index", "transaction_reference", "decoded_data")}, "decoded": decoded.model_dump() if decoded else None},
    )


async def local_sequencer_status(sequencer_url: str | None = None, application_address: str | None = None, sender: str | None = None, chain_id: int | None = None, stack: str | None = None) -> LocalResult:
    """Read GET /domain, /fee and /nonce from a local app sequencer and assert the domain matches the expected one."""
    s = resolve_stack(stack)
    seq = s.manifest.sequencer
    if seq is None:
        raise InvalidInput(f"{s.id} has no sequencer integration.")
    base = net.check_local_url((sequencer_url or seq.public_url).rstrip("/"), "sequencer_url")
    app = check_address(application_address, "application_address", allow_placeholder=False)
    who = check_address(sender, "sender", allow_placeholder=False)
    _, domain = await net.get_json(f"{base}/domain")
    fee_status, fee = await net.get_text_json(f"{base}/fee")
    nonce = None
    if who:
        _, nonce = await net.get_json(f"{base}/nonce?sender={who}")
    warnings, matches = [], None
    if app:
        from src.stacks import abi as abi_mod

        expected = {"name": seq.eip712["name"], "version": seq.eip712["version"], "chainId": chain_id or s.manifest.devnet.chain_id, "verifyingContract": abi_mod.checksum_address(app)}
        matches = isinstance(domain, dict) and {k: domain.get(k) for k in expected} == expected
        if not matches:
            warnings.append(f"The served domain {domain} differs from the expected {expected}: do not sign against it.")
    if fee_status == 503:
        warnings.append("GET /fee answered 503: no open frame yet (the L1 safe head must advance).")
    return LocalResult(stack=s.id, support=s.status, summary=f"Sequencer at {base}", data={"domain": domain, "domain_matches": matches, "fee": fee, "nonce": nonce}, warnings=warnings)


def register(server) -> None:
    for fn in (local_detect_stack, local_node_query, local_get_output_proof, local_inspect, local_decode_input, local_sequencer_status):
        server.add_tool(guarded(fn), name=fn.__name__, annotations=READ_ONLY_OPEN_WORLD)
