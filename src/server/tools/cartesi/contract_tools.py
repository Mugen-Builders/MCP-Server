"""prepare_contract_call: raw `cast` commands for inputs and deposits, built from the stack's ABIs and deployments.

On the devnet `cartesi send` / `cartesi deposit` are simpler (prepare_cartesi_command); this tool is for live
chains and advanced use. Addresses are offered only on chains where code was confirmed on-chain.
"""

from __future__ import annotations

from typing import Any, Literal

from src.server.tools._envelope import READ_ONLY
from src.server.tools.cartesi._common import (
    EXECUTION_NOTE,
    InvalidInput,
    PreparedPlan,
    Raw,
    Step,
    app_ref,
    array_word,
    base_plan,
    chain_context,
    check_address,
    check_hex,
    check_uint,
    command,
    contract_address,
    fund_step,
    guarded,
    is_placeholder,
    resolve_stack,
    token_name_for,
)
from src.stacks import abi as abi_mod
from src.stacks.registry import Stack

Action = Literal[
    "add_input",
    "deposit_ether",
    "deposit_erc20",
    "deposit_erc721",
    "deposit_erc1155_single",
    "deposit_erc1155_batch",
    "relay_dapp_address",
]
_KIND = {
    "add_input": "input",
    "deposit_ether": "ether",
    "deposit_erc20": "erc20",
    "deposit_erc721": "erc721",
    "deposit_erc1155_single": "erc1155_single",
    "deposit_erc1155_batch": "erc1155_batch",
    "relay_dapp_address": "dapp_address",
}
# ABI parameter name (lower-case, leading underscores stripped) -> tool argument
_ROLE = {
    "dapp": "application",
    "appcontract": "application",
    "input": "payload",
    "payload": "payload",
    "token": "token",
    "amount": "amount",
    "value": "amount",
    "tokenid": "token_id",
    "tokenids": "token_ids",
    "values": "amounts",
    "execlayerdata": "exec_layer_data",
    "baselayerdata": "base_layer_data",
}


def max_payload_bytes(s: Stack) -> int | None:
    """Largest payload whose encoded EvmAdvance input still fits the InputBox limit (from the Inputs ABI)."""
    limit = s.manifest.contracts.max_input_bytes
    if not limit or "Inputs" not in s.abi_names():
        return None
    adv = s.function("Inputs", "EvmAdvance")
    head = 32 * len(adv["inputs"])
    dynamic = sum(32 for p in adv["inputs"] if p["type"] in ("bytes", "string"))
    room = limit - 4 - head - dynamic
    return (room // 32) * 32


def _role_of(param: dict) -> str:
    key = param["name"].lstrip("_").lower()
    if key not in _ROLE:
        raise InvalidInput(f"unexpected ABI parameter {param['name']!r}")
    return _ROLE[key]


async def prepare_contract_call(
    action: Action,
    application_address: str | None = None,
    chain_id: int | None = None,
    payload: str | None = None,
    token_address: str | None = None,
    amount: str | None = None,
    token_id: str | None = None,
    token_ids: list[str] | None = None,
    amounts: list[str] | None = None,
    exec_layer_data: str | None = None,
    base_layer_data: str | None = None,
    sender: str | None = None,
    rpc_url: str | None = None,
    stack: str | None = None,
) -> PreparedPlan:
    """Prepare raw `cast` commands to add an input or deposit Ether/ERC-20/ERC-721/ERC-1155 through the portals,
    including the token approval and, on the devnet, minting test tokens.

    chain_id defaults to the devnet; live chains use a cast keystore account and are offered only where
    the contracts have code. Amounts are integers in base units (wei for Ether). payload, exec_layer_data and
    base_layer_data are 0x-hex (use encode_input to build a payload). relay_dapp_address exists only on CLI 1.5.
    """
    s = resolve_stack(stack)
    m = s.manifest
    kind = _KIND[action]
    ref = m.contracts.portals.get(kind)
    if ref is None:
        raise InvalidInput(f"{action} does not exist on stack {s.id}.", next_steps=[f"Actions on {s.id}: {', '.join(a for a, k in _KIND.items() if k in m.contracts.portals)}."])
    ctx = chain_context(s, chain_id, rpc_url, sender)
    portal = contract_address(s, ref.contract, ctx.chain_id)
    fn = s.function(ref.contract, ref.function)
    sig = abi_mod.signature(fn)
    app, app_ph = app_ref(application_address)

    values: dict[str, Any] = {
        "application": app,
        "payload": check_hex(payload, "payload"),
        "token": check_address(token_address, "token_address"),
        "amount": check_uint(amount, "amount"),
        "token_id": check_uint(token_id, "token_id"),
        "token_ids": [check_uint(x, "token_ids") for x in token_ids] if token_ids else None,
        "amounts": [check_uint(x, "amounts") for x in amounts] if amounts else None,
        "exec_layer_data": check_hex(exec_layer_data, "exec_layer_data"),
        "base_layer_data": check_hex(base_layer_data, "base_layer_data"),
    }
    if values["token_ids"] is not None and values["amounts"] is not None and len(values["token_ids"]) != len(values["amounts"]):
        raise InvalidInput("token_ids and amounts must have the same number of entries.")

    plan = base_plan(s, f"{action} through {ref.contract} on {s.chain_name(ctx.chain_id)} ({ctx.chain_id}).", notes=[EXECUTION_NOTE, *ctx.notes])
    plan.placeholders.update({**app_ph, **ctx.placeholders})
    plan.preconditions.extend(m.contracts.input_rules)

    args: list[str | Raw] = []
    concrete: list[Any] = []
    missing = []
    for p in fn["inputs"]:
        role = _role_of(p)
        v = values[role]
        if v is None and p["type"] == "bytes":
            v = "0x"
        if v is None:
            missing.append(role)
            continue
        if isinstance(v, list):
            args.append(array_word(v))
        else:
            args.append(v)
        concrete.append(v)
    payable_value = None
    if fn.get("stateMutability") == "payable":
        payable_value = values["amount"]
        if payable_value is None:
            missing.append("amount")
    if missing:
        raise InvalidInput(f"{action} needs: {', '.join(sorted(set(missing)))}.")

    if values["payload"] and not is_placeholder(values["payload"]):
        size = (len(values["payload"]) - 2) // 2
        cap = max_payload_bytes(s)
        if cap is not None and size > cap:
            raise InvalidInput(f"payload is {size} bytes; the InputBox accepts at most {cap} payload bytes on {s.id} (encoded input limit {m.contracts.max_input_bytes} bytes).")

    token = values["token"]
    if ref.approve and token:
        tname = token_name_for(s, token) if ctx.network == "devnet" else None
        if tname:
            st = fund_step(s, tname, kind, ctx.sender, ctx.rpc, amount=values["amount"], token_id=values["token_id"], token_ids=values["token_ids"], amounts=values["amounts"])
            if st:
                plan.steps.append(st)
            else:
                plan.notes.append(f"{tname} is a devnet test token: fund the depositor before the deposit (see the devnet notes of the stack).")
        if ref.approve == "erc20":
            approve_sig = s.signature("IERC20", "approve")
            plan.steps.append(Step(title=f"Approve {ref.contract} to pull the tokens", command=command(["cast", "send", token, approve_sig, portal, values["amount"], *ctx.signer, "--rpc-url", ctx.rpc]), expect="status 1 (success)"))
        elif ref.approve == "erc721":
            approve_sig = s.signature("IERC721", "approve")
            plan.steps.append(Step(title=f"Approve {ref.contract} for the token", command=command(["cast", "send", token, approve_sig, portal, values["token_id"], *ctx.signer, "--rpc-url", ctx.rpc]), expect="status 1 (success)"))
            plan.notes.append(f"Alternative: `{s.signature('IERC721', 'setApprovalForAll')}` with ({portal}, true) approves every token of the collection.")
        elif ref.approve == "erc1155":
            approve_sig = s.signature("IERC1155", "setApprovalForAll")
            plan.steps.append(Step(title=f"Approve {ref.contract} for the collection", command=command(["cast", "send", token, approve_sig, portal, "true", *ctx.signer, "--rpc-url", ctx.rpc]), expect="status 1 (success)"))

    send = ["cast", "send", portal, sig, *args]
    if payable_value is not None:
        send += ["--value", payable_value]
    plan.steps.append(Step(title=f"Call {ref.contract}.{fn['name']}", command=command([*send, *ctx.signer, "--rpc-url", ctx.rpc]), expect="status 1 (success)"))

    input_box = contract_address(s, "InputBox", ctx.chain_id)
    count_sig = s.cast_signature("InputBox", "getNumberOfInputs")
    plan.verify.append(Step(title="The input count of the application grew by one", command=command(["cast", "call", input_box, count_sig, app, "--rpc-url", ctx.rpc]), expect="One more than before the call."))
    if kind == "erc20" and token:
        plan.verify.append(Step(title="The application holds the tokens", command=command(["cast", "call", token, s.cast_signature("IERC20", "balanceOf"), app, "--rpc-url", ctx.rpc]), expect="Increased by the amount."))
    elif kind == "erc721" and token:
        plan.verify.append(Step(title="The application owns the token", command=command(["cast", "call", token, s.cast_signature("IERC721", "ownerOf"), values["token_id"], "--rpc-url", ctx.rpc]), expect=f"The application address ({app})."))
    elif kind == "erc1155_single" and token:
        plan.verify.append(Step(title="The application holds the tokens", command=command(["cast", "call", token, s.cast_signature("IERC1155", "balanceOf"), app, values["token_id"], "--rpc-url", ctx.rpc]), expect="Increased by the amount."))
    elif kind == "ether":
        plan.verify.append(Step(title="The application holds the Ether", command=command(["cast", "balance", app, "--rpc-url", ctx.rpc]), expect="Increased by the value."))

    data: dict[str, Any] = {
        "chain_id": ctx.chain_id,
        "network": ctx.network,
        "to": portal,
        "function": sig,
        "selector": abi_mod.selector_of(fn),
        "signer": ctx.sender,
        "value": payable_value,
        "abi_inputs": [{"name": p["name"], "type": abi_mod.canonical_type(p)} for p in fn["inputs"]],
    }
    if not any(isinstance(v, str) and v.startswith("$") for v in concrete) and not (payable_value or "").startswith("$"):
        data["calldata"] = "0x" + abi_mod.encode_call(sig, concrete).hex()
    if kind in ("erc20", "erc721", "erc1155_single", "erc1155_batch", "ether"):
        layout = m.contracts.payload_layouts.get(kind)
        if layout:
            data["payload_the_app_receives"] = {
                "msg_sender": portal,
                "packed": [f"{f.name} ({f.type})" for f in layout.packed],
                "rest": layout.rest if layout.rest != "abi" else "abi.encode(" + ", ".join(f"{f.type} {f.name}" for f in layout.rest_types) + ")",
            }
    if ctx.network == "devnet":
        plan.notes.append("On the devnet, `cartesi send` / `cartesi deposit` do the same with less typing (prepare_cartesi_command).")
    plan.data = data
    return plan


def register(server) -> None:
    server.add_tool(guarded(prepare_contract_call), name="prepare_contract_call", annotations=READ_ONLY)
