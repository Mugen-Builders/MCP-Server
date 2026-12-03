"""Stack reference resources (no database): manifests, OpenRPC, contracts per chain, ABIs, CLI trees, sequencer API,
and the application guide. Shared by the hosted and the local server."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver.exceptions import ResourceNotFoundError

from src.stacks import abi as abi_mod
from src.stacks.registry import Stack, StackError, default_stack, get_stack, load_stacks


def _stack(stack_id: str) -> Stack:
    try:
        s = get_stack(stack_id)
    except StackError as exc:
        raise ResourceNotFoundError(f"{exc}. Read cartesi://stacks for the list.") from exc
    if s.status == "unsupported":  # superseded or still under review: never serve its facts as current
        raise ResourceNotFoundError(f"{stack_id} is not supported (superseded or under review); use {default_stack().id}.")
    return s


def stacks_index() -> dict[str, Any]:
    default = default_stack().id
    return {
        "default": default,
        "stacks": [
            {
                "id": s.id,
                "status": s.status,
                "title": s.manifest.title,
                "generation": s.manifest.generation,
                "default": s.id == default,
                "cli": s.manifest.components["cli"],
                "install": s.manifest.cli.install,
                "upgrade_to": None if s.status == "supported" else default,
                "lock": {"upstream_sha256": s.lock.upstream_sha256, "sources": {k: {"url": v.url, "sha256": v.sha256} for k, v in s.lock.sources.items()}},
            }
            for s in load_stacks().values()
        ],
        "detect": "Call detect_cartesi_stack with `cartesi --version` output to map a project to a stack id.",
    }


def stack_manifest(stack_id: str) -> dict[str, Any]:
    s = _stack(stack_id)
    data = s.manifest.model_dump(mode="json", by_alias=True, exclude={"upstream"})
    data["upstream_files"] = sorted(s.lock.files)
    return data


def stack_jsonrpc(stack_id: str) -> dict[str, Any]:
    s = _stack(stack_id)
    if s.openrpc is None:
        raise ResourceNotFoundError(f"{stack_id} has no JSON-RPC API (rollups-node 1.5 serves GraphQL; see the manifest's node.graphql).")
    return s.openrpc


def stack_contracts(stack_id: str, chain_id: str) -> dict[str, Any]:
    s = _stack(stack_id)
    entry = s.deployments.get(chain_id)
    if entry is None:
        raise ResourceNotFoundError(f"{stack_id} lists no deployments for chain {chain_id}; chains: {', '.join(map(str, s.chain_ids()))}.")
    contracts = entry["contracts"]
    return {
        "stack": s.id,
        "chain_id": int(chain_id),
        "chain": entry["name"],
        "check": s.chain_check(int(chain_id)),
        "deployed": {n: c["address"] for n, c in sorted(contracts.items()) if c.get("code")},
        "listed_without_code": {n: c["address"] for n, c in sorted(contracts.items()) if not c.get("code")},
        "note": "Only `deployed` addresses had code at the check; never send to `listed_without_code`.",
    }


def stack_abi(stack_id: str, contract: str) -> dict[str, Any]:
    s = _stack(stack_id)
    if contract not in s.abi_names():
        raise ResourceNotFoundError(f"{stack_id} has no ABI for {contract}; ABIs: {', '.join(s.abi_names())}.")
    items = s.abi(contract)
    return {
        "stack": s.id,
        "contract": contract,
        "functions": [
            {"signature": abi_mod.signature(i), "selector": abi_mod.selector_of(i), "outputs": abi_mod.output_types(i), "state_mutability": i.get("stateMutability")}
            for i in items
            if i.get("type") == "function"
        ],
        "events": [abi_mod.signature(i) for i in items if i.get("type") == "event"],
        "errors": [abi_mod.signature(i) for i in items if i.get("type") == "error"],
        "abi": items,
    }


def stack_cli(stack_id: str) -> dict[str, Any]:
    s = _stack(stack_id)
    return {"stack": s.id, "cli": s.manifest.components["cli"], "commands": s.commands, "address_book": s.address_book, "notes": s.manifest.cli.model_dump(mode="json")}


def stack_node_cli(stack_id: str) -> dict[str, Any]:
    s = _stack(stack_id)
    if not s.node_commands:
        raise ResourceNotFoundError(f"{stack_id} has no captured node CLI.")
    return {"stack": s.id, "binary": "cartesi-rollups-cli", "version": s.manifest.components["rollups_node"].get("tag"), "commands": s.node_commands}


def stack_sequencer_openapi(stack_id: str) -> str:
    s = _stack(stack_id)
    if not s.has_upstream("sequencer/openapi.yaml"):
        raise ResourceNotFoundError(f"{stack_id} has no sequencer integration.")
    return s.upstream_text("sequencer/openapi.yaml")


def _layout_text(layout) -> str:
    sizes = {"address": 20, "uint256": 32, "bool": 1}
    parts, pos = [], 0
    for f in layout.packed:
        size = sizes[f.type]
        parts.append(f"[{pos}:{pos + size}] {f.name} ({f.type})")
        pos += size
    if layout.rest == "raw":
        parts.append(f"[{pos}:] {layout.rest_name or 'rest'} (raw bytes)")
    elif layout.rest == "abi":
        parts.append(f"[{pos}:] abi.encode(" + ", ".join(f"{f.type} {f.name}" for f in layout.rest_types) + ")")
    return " | ".join(parts)


def app_guide_markdown(s: Stack) -> str:
    m = s.manifest
    out = [f"# Writing a Cartesi application backend ({s.id})", "", f"Stack: {m.title}. Status: {m.status}.", ""]
    out += ["## Talking to the rollup", *[f"- {n}" for n in m.guest.notes], "", "| Endpoint | Purpose | Body |", "|---|---|---|"]
    for ep, e in m.guest.rollup_http.items():
        out.append(f"| `{ep}` | {e.purpose} | `{e.body}` |")
        if e.rule:
            out.append(f"|  | {e.rule} |  |")
    out += ["", f"Advance metadata fields: {', '.join(m.guest.metadata_fields)}.", "", "## Deposits (portal payloads)", *[f"- {n}" for n in m.contracts.payload_notes], ""]
    chain = m.devnet.chain_id
    for kind, layout in m.contracts.payload_layouts.items():
        addr = s.address(layout.portal, chain) if layout.portal else None
        out.append(f"- **{kind}** from `{layout.portal}`{f' ({addr} on the devnet)' if addr else ''}: {_layout_text(layout)}")
    if m.contracts.outputs_contract:
        out += ["", "## Output encodings (raw_data of outputs)"]
        for enc in ("Voucher", "Notice", "DelegateCallVoucher"):
            out.append(f"- `{s.signature(m.contracts.outputs_contract, enc)}` selector `{s.selector(m.contracts.outputs_contract, enc)}`")
    out += ["", "## Executing outputs", f"- Execute with `{s.signature(m.contracts.application_contract, m.outputs.execute)}`; proof source: {m.outputs.proof_source}.", *[f"- {n}" for n in m.outputs.notes]]
    out += ["", "## Inspect", f"- {m.inspect.request}", f"- Response: `{m.inspect.response}`", *[f"- {n}" for n in m.inspect.notes]]
    out += ["", "## Input rules", *[f"- {r}" for r in m.contracts.input_rules]]
    if m.contracts.withdrawal_config:
        out += ["", "## Emergency withdrawal", f"- WithdrawalConfig {m.contracts.withdrawal_config}", "- See prepare_emergency_withdrawal for foreclose, withdraw and refund."]
    out += ["", "Tools: decode_payload decodes any of these payloads; encode_input builds inputs."]
    return "\n".join(out)


def stack_app_guide(stack_id: str) -> str:
    return app_guide_markdown(_stack(stack_id))


def register(server) -> None:
    server.resource("cartesi://stacks", name="cartesi_stacks", description="Supported Cartesi stacks, their status and the default.", mime_type="application/json")(stacks_index)
    server.resource("cartesi://stack/{stack_id}/manifest", name="stack_manifest", description="The validated manifest of one stack (hand-set facts and component versions).", mime_type="application/json")(stack_manifest)
    server.resource("cartesi://stack/{stack_id}/jsonrpc", name="stack_jsonrpc", description="The rollups-node OpenRPC spec of one stack (every JSON-RPC method, param and error).", mime_type="application/json")(stack_jsonrpc)
    server.resource("cartesi://stack/{stack_id}/contracts/{chain_id}", name="stack_contracts", description="Contract addresses of one stack on one chain, split by whether code was found there.", mime_type="application/json")(stack_contracts)
    server.resource("cartesi://stack/{stack_id}/abi/{contract}", name="stack_abi", description="One contract ABI with signatures and selectors.", mime_type="application/json")(stack_abi)
    server.resource("cartesi://stack/{stack_id}/cli", name="stack_cli", description="The Cartesi CLI command tree (every command, option and default) and its devnet address book.", mime_type="application/json")(stack_cli)
    server.resource("cartesi://stack/{stack_id}/node-cli", name="stack_node_cli", description="The cartesi-rollups-cli command tree of the stack's rollups-node.", mime_type="application/json")(stack_node_cli)
    server.resource("cartesi://stack/{stack_id}/sequencer/openapi", name="stack_sequencer_openapi", description="The app-specific sequencer OpenAPI file (experimental).", mime_type="application/yaml")(stack_sequencer_openapi)
    server.resource("cartesi://stack/{stack_id}/app-guide", name="stack_app_guide", description="How to write an application backend on this stack: rollup endpoints, metadata, portal payloads, outputs, inspect.", mime_type="text/markdown")(stack_app_guide)
