"""prepare_output_execution: execute vouchers and delegate-call vouchers, or validate notices, with their proofs."""

from __future__ import annotations

from typing import Literal

from src.server.tools._envelope import READ_ONLY
from src.server.tools.cartesi._common import (
    EXECUTION_NOTE,
    UINT64_MAX,
    InvalidInput,
    PreparedPlan,
    Raw,
    Step,
    app_ref,
    base_plan,
    chain_context,
    check_int,
    check_url,
    command,
    guarded,
    json_word,
    jsonrpc_curl,
    resolve_stack,
)
from src.stacks import abi as abi_mod
from src.stacks.registry import Stack

OutputKind = Literal["voucher", "delegate_call_voucher", "notice"]
_ENCODING = {"voucher": "Voucher", "delegate_call_voucher": "DelegateCallVoucher", "notice": "Notice"}


def _current(s: Stack, plan: PreparedPlan, kind: OutputKind, app: str, output_index: int, ctx, node_url: str | None) -> None:
    m = s.manifest
    appc = m.contracts.application_contract
    execute = s.signature(appc, m.outputs.execute)
    validate = s.signature(appc, m.outputs.validate_fn or "")
    was = s.cast_signature(appc, m.outputs.was_executed or "")
    if node_url:
        rpc_node = node_url
    elif ctx.network == "devnet":
        rpc_node = s.devnet_url(m.devnet.jsonrpc_url) or ""
    else:
        rpc_node = "$NODE_RPC_URL"
        plan.placeholders["NODE_RPC_URL"] = f"The node's JSON-RPC URL, e.g. {m.node.jsonrpc_url}."
    enc = _ENCODING[kind]
    selector = s.selector(m.contracts.outputs_contract or "", enc)
    fetch = jsonrpc_curl(rpc_node, "cartesi_getOutput", {"application": app, "output_index": hex(output_index)})
    proof = Raw('"($IDX,[$SIBS])"')
    siblings = m.contracts.output_siblings
    plan.steps += [
        Step(title="Fetch the output and its proof from the node", command=f"OUT=$({fetch})", expect="result.data has raw_data; output_hashes_siblings is null until the epoch's claim is computed: wait and retry."),
        Step(
            title="Extract the fields",
            command="RAW=$(echo \"$OUT\" | jq -r '.result.data.raw_data'); IDX=$(echo \"$OUT\" | jq -r '.result.data.index'); "
            "EPOCH=$(echo \"$OUT\" | jq -r '.result.data.epoch_index'); "
            "SIBS=$(echo \"$OUT\" | jq -r '.result.data.output_hashes_siblings | join(\",\")'); "
            "echo \"$OUT\" | jq '.result.data.output_hashes_siblings | length'",
            expect=str(siblings),
        ),
        Step(title=f"Check the output is a {enc}", command="echo \"${RAW:0:10}\"", expect=f"{selector} ({abi_mod.signature(s.function(m.contracts.outputs_contract or '', enc))})"),
        Step(
            title="Check the epoch's claim is accepted",
            command=jsonrpc_curl(rpc_node, "cartesi_getEpoch", {"application": app, "epoch_index": "$EPOCH"}) + " | jq -r '.result.data.status'",
            expect="CLAIM_ACCEPTED (CLAIM_SUBMITTED or CLAIM_STAGED: wait for the claim staging period).",
        ),
    ]
    idx = str(output_index)  # the global index requested; equals `index` in the node's answer
    if kind != "notice":
        plan.steps.append(Step(title="Check the output was not executed yet", command=command(["cast", "call", app, was, idx, "--rpc-url", ctx.rpc]), expect="false"))
    plan.steps.append(
        Step(
            title="Validate the proof on-chain (dry run)" if kind != "notice" else "Validate the notice on-chain",
            command=command(["cast", "call", app, validate, "$RAW", proof, "--rpc-url", ctx.rpc]),
            expect="No revert (empty result). A revert means the claim is not accepted yet or the proof does not match.",
        )
    )
    if kind != "notice":
        plan.steps.append(Step(title="Execute the output", command=command(["cast", "send", app, execute, "$RAW", proof, *ctx.signer, "--rpc-url", ctx.rpc]), expect="status 1 (success); the call ran from the Application contract."))
        plan.verify += [
            Step(title="Now marked executed", command=command(["cast", "call", app, was, idx, "--rpc-url", ctx.rpc]), expect="true"),
            Step(title="The node records the execution", command=fetch + " | jq '.result.data.execution_transaction_hash'", expect="A transaction hash (after a few blocks)."),
        ]
    plan.notes.append("Run the steps in order in ONE shell session: they share OUT, RAW, IDX, EPOCH and SIBS. The verify steps stand alone.")
    plan.preconditions += [
        f"The epoch containing the output has an accepted claim; output_hashes_siblings has exactly {siblings} entries.",
        *m.outputs.notes,
    ]
    alt = s.node_command("execute")
    if alt and kind != "notice":
        plan.notes.append("Standalone node alternative: `cartesi-rollups-cli execute <app-name-or-address> <output-index>` (it fetches the proof itself).")
    if ctx.network == "devnet":
        epoch = (s.option("run", "--epoch-length") or {}).get("default")
        plan.warnings.append(
            f"Under `cartesi run` an epoch closes every {epoch} blocks by default. To test faster start the devnet with "
            f"--epoch-length 10, or mine blocks: `cast rpc anvil_mine {epoch} --rpc-url {ctx.rpc}`."
        )
    plan.data.update(
        {
            "node_jsonrpc_url": rpc_node,
            "functions": {
                "execute": execute,
                "execute_selector": s.selector(appc, m.outputs.execute),
                "validate": validate,
                "was_executed": was,
            },
            "output_encodings": {
                n: {"signature": abi_mod.signature(s.function(m.contracts.outputs_contract or "", n)), "selector": s.selector(m.contracts.outputs_contract or "", n)}
                for n in _ENCODING.values()
            },
            "requirements": ["cast", "curl", "jq", "bash (for ${RAW:0:10})"],
        }
    )


def _legacy(s: Stack, plan: PreparedPlan, kind: OutputKind, app: str, input_index: int, index: int, ctx, graphql_url: str | None) -> None:
    m = s.manifest
    if kind == "delegate_call_voucher":
        raise InvalidInput(f"Delegate-call vouchers do not exist on {s.id}.")
    gql = m.node.graphql
    assert gql is not None
    if ctx.network == "devnet":
        url = graphql_url or s.devnet_url(m.devnet.graphql_url) or ""
    else:
        url = graphql_url or "$GRAPHQL_URL"
    if url == "$GRAPHQL_URL":
        plan.placeholders["GRAPHQL_URL"] = "The node's GraphQL URL (http://<host>:<port>/graphql)."
    appc = m.contracts.application_contract
    field = "voucher" if kind == "voucher" else "notice"
    variables = {"voucherIndex": index, "inputIndex": input_index} if kind == "voucher" else {"noticeIndex": index, "inputIndex": input_index}
    body = json_word({"query": " ".join(gql.queries[field].split()), "variables": variables})
    proof_jq = (
        f"PROOF=$(jq -r '.data.{field}.proof | \"((\\(.validity.inputIndexWithinEpoch),\\(.validity.outputIndexWithinInput),"
        "\\(.validity.outputHashesRootHash),\\(.validity.vouchersEpochRootHash),\\(.validity.noticesEpochRootHash),"
        "\\(.validity.machineStateHash),[\\(.validity.outputHashInOutputHashesSiblings | join(\",\"))],"
        f"[\\(.validity.outputHashesInEpochSiblings | join(\",\"))]),\\(.context))\"' {field}.json)"
    )
    plan.steps += [
        Step(
            title=f"Fetch the {field} and its proof from GraphQL",
            command=command(["curl", "-s", "-X", "POST", url, "-H", "Content-Type: application/json", "-d", body]) + f" > {field}.json",
            expect=f"data.{field}.proof is not null (null until the epoch closes and the claim is submitted).",
        ),
        Step(
            title="Extract the fields",
            command=(f"DEST=$(jq -r '.data.{field}.destination' {field}.json); " if kind == "voucher" else "")
            + f"PAYLOAD=$(jq -r '.data.{field}.payload' {field}.json); {proof_jq}; echo \"$PROOF\" | cut -c1-60",
            expect="A tuple starting with ((",
        ),
    ]
    if kind == "voucher":
        was = s.cast_signature(appc, m.outputs.was_executed or "")
        execute = s.signature(appc, m.outputs.execute)
        plan.steps += [
            Step(title="Check it was not executed yet", command=command(["cast", "call", app, was, str(input_index), str(index), "--rpc-url", ctx.rpc]), expect="false"),
            Step(title="Execute the voucher", command=command(["cast", "send", app, execute, "$DEST", "$PAYLOAD", "$PROOF", *ctx.signer, "--rpc-url", ctx.rpc]), expect="status 1 (success)"),
        ]
        plan.verify.append(Step(title="Now marked executed", command=command(["cast", "call", app, was, str(input_index), str(index), "--rpc-url", ctx.rpc]), expect="true"))
        plan.data["functions"] = {"execute": execute, "execute_selector": s.selector(appc, m.outputs.execute), "was_executed": was}
    else:
        validate = s.cast_signature(appc, m.outputs.validate_fn or "")
        plan.steps.append(Step(title="Validate the notice on-chain", command=command(["cast", "call", app, validate, "$PAYLOAD", "$PROOF", "--rpc-url", ctx.rpc]), expect="true"))
        plan.data["functions"] = {"validate": validate}
    plan.preconditions += m.outputs.notes
    plan.data["graphql_url"] = url
    plan.data["requirements"] = ["cast", "curl", "jq"]
    if ctx.network == "devnet":
        plan.warnings.append(f"To close the devnet epoch quickly, mine blocks: `cast rpc anvil_mine 800 --rpc-url {ctx.rpc}`.")


async def prepare_output_execution(
    application_address: str | None = None,
    output_index: int = 0,
    kind: OutputKind = "voucher",
    chain_id: int | None = None,
    rpc_url: str | None = None,
    node_url: str | None = None,
    sender: str | None = None,
    input_index: int | None = None,
    stack: str | None = None,
) -> PreparedPlan:
    """Prepare the commands to execute a voucher or delegate-call voucher, or validate a notice, with its proof.

    Current stack: output_index is the global output index (cartesi_getOutput gives the proof; executeOutput runs it).
    CLI 1.5: pass input_index and output_index = the voucher/notice index within that input (GraphQL proof,
    executeVoucher / validateNotice). node_url is the node JSON-RPC URL (current) or GraphQL URL (1.5); defaults
    to the devnet. chain_id defaults to the devnet.
    """
    s = resolve_stack(stack)
    check_int(output_index, "output_index", 0, UINT64_MAX)
    check_int(input_index, "input_index", 0, UINT64_MAX)
    node_url = check_url(node_url, "node_url")
    ctx = chain_context(s, chain_id, rpc_url, sender)
    app, app_ph = app_ref(application_address)
    label = kind.replace("_", "-")
    plan = base_plan(s, f"{'Validate' if kind == 'notice' else 'Execute'} {label} {output_index} on {s.chain_name(ctx.chain_id)}.", notes=[EXECUTION_NOTE, *ctx.notes])
    plan.placeholders.update({**app_ph, **ctx.placeholders})
    if s.is_legacy:
        if input_index is None:
            raise InvalidInput("CLI 1.5 identifies outputs by (input_index, index within the input): pass input_index.")
        _legacy(s, plan, kind, app, input_index, output_index, ctx, node_url)
    else:
        if input_index is not None:
            plan.notes.append("input_index is not needed on this stack: output_index is global (cartesi_listOutputs shows it).")
        _current(s, plan, kind, app, output_index, ctx, node_url)
    plan.data.update({"chain_id": ctx.chain_id, "network": ctx.network, "kind": kind, "output_index": output_index})
    return plan


def register(server) -> None:
    server.add_tool(guarded(prepare_output_execution), name="prepare_output_execution", annotations=READ_ONLY)
