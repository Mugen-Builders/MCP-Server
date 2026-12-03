"""prepare_emergency_withdrawal: foreclose, prove the accounts drive, withdraw and refund (current stack)."""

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
    check_address,
    check_int,
    command,
    guarded,
    jsonrpc_curl,
    resolve_stack,
)
from src.server.tools.cartesi.cli_tools import build_invocation, normalize_command
from src.stacks.registry import default_stack

Stage = Literal["all", "foreclose", "withdraw", "refund"]
Form = Literal["cli", "node_cli", "contract"]


async def prepare_emergency_withdrawal(
    application_address: str | None = None,
    stage: Stage = "all",
    form: Form | None = None,
    account: str | None = None,
    input_index: int | None = None,
    chain_id: int | None = None,
    rpc_url: str | None = None,
    sender: str | None = None,
    stack: str | None = None,
) -> PreparedPlan:
    """Prepare the emergency-withdrawal flow of an application deployed with a WithdrawalConfig: the guardian
    forecloses it, the accounts-drive root is proven, users withdraw their funds, and deposits that were not
    finalized are refunded.

    form: "cli" (`cartesi foreclose/withdraw/refund`, devnet default), "node_cli" (`cartesi-rollups-cli`, live
    default) or "contract" (raw cast calls, for reference). account: the address withdrawing. input_index: the
    deposit input to refund.
    """
    s = resolve_stack(stack)
    m = s.manifest
    if s.is_legacy:
        raise InvalidInput(f"{s.id} has no emergency withdrawal (v1 contracts).", next_steps=[f"Upgrade to {default_stack().id} to deploy applications with a WithdrawalConfig."])
    ctx = chain_context(s, chain_id, rpc_url, sender)
    form = form or ("cli" if ctx.network == "devnet" else "node_cli")
    if form == "cli" and ctx.network != "devnet":
        raise InvalidInput("The `cartesi` CLI forms work on the devnet only; use form 'node_cli' or 'contract' on a live chain.")
    app, app_ph = app_ref(application_address)
    who = check_address(account, "account") or "$ACCOUNT"
    check_int(input_index, "input_index", 0, UINT64_MAX)
    appc = m.contracts.application_contract
    sig = lambda name: s.cast_signature(appc, name)  # noqa: E731

    plan = base_plan(s, f"Emergency withdrawal ({stage}, {form}) for {app} on {s.chain_name(ctx.chain_id)}.", notes=[EXECUTION_NOTE, *ctx.notes])
    plan.placeholders.update({**app_ph, **ctx.placeholders})
    if who == "$ACCOUNT":
        plan.placeholders["ACCOUNT"] = "The address whose funds are withdrawn."
    plan.preconditions += [
        f"The application was deployed with a WithdrawalConfig {m.contracts.withdrawal_config}",
        "Only the guardian can foreclose. Foreclosure is irreversible: the application stops accepting inputs.",
        "Withdrawals use the accounts drive of the last accepted epoch: inputs after it are not reflected, and their deposits can be refunded instead.",
    ]
    if m.sequencer:
        plan.preconditions.append("If a sequencer serves this application, stop and disable it before foreclosing.")
    plan.steps.append(Step(title="Read the withdrawal configuration", command=command(["cast", "call", app, sig("getWithdrawalConfig"), "--rpc-url", ctx.rpc]), expect="A non-zero guardian; all zeros means emergency withdrawal is disabled for this application."))

    def cli(path: str, args: list[str], opts: dict) -> str:
        p, cmd = normalize_command(s, path)
        argv, _ = build_invocation(s, p, cmd, args, opts)
        return command(argv)

    def node(path: str, *args: str, opts: dict | None = None) -> str:
        cmdspec = s.node_command(path)
        if cmdspec is None:
            raise InvalidInput(f"`cartesi-rollups-cli {path}` does not exist on {s.id}.")
        argv: list[str | Raw] = ["cartesi-rollups-cli", *path.split(" "), *args]
        for k, v in (opts or {}).items():
            if s.node_option(path, k) is None:
                raise InvalidInput(f"`cartesi-rollups-cli {path}` has no {k}.")  # pragma: no cover
            argv += [k] if v is True else [k, v]
        return command(argv)

    app_opt = {"--application": app}
    if stage in ("all", "foreclose"):
        if form == "cli":
            plan.steps.append(Step(title="Foreclose (signs as the guardian, found in the node mnemonic)", command=cli("foreclose", [], {**app_opt, "--yes": True}), expect="The foreclosure transaction succeeds."))
        elif form == "node_cli":
            plan.steps.append(Step(title="Foreclose (guardian signs from CARTESI_AUTH_*)", command=node("foreclose", app, opts={"--yes": True}), expect="The foreclosure transaction succeeds."))
        else:
            signer = ctx.signer
            guardian = m.devnet.accounts.get("guardian")
            if ctx.network == "devnet" and sender is None and guardian:
                signer = ["--unlocked", "--from", guardian.address]  # only the guardian may foreclose
                plan.notes.append(f"Foreclosure is sent from devnet account {guardian.index} ({guardian.address}), {guardian.role}.")
            elif ctx.network == "live":
                plan.notes.append("KEYSTORE_ACCOUNT must be the guardian for the foreclose call (getWithdrawalConfig shows it).")
            plan.steps.append(Step(title="Foreclose (from the guardian account)", command=command(["cast", "send", app, s.signature(appc, "foreclose"), *signer, "--rpc-url", ctx.rpc]), expect="status 1 (success); NotGuardian means the sender is not the guardian."))
        plan.verify.append(Step(title="The application is foreclosed", command=command(["cast", "call", app, sig("isForeclosed"), "--rpc-url", ctx.rpc]), expect="true"))
    if stage in ("all", "withdraw"):
        if form == "cli":
            plan.steps.append(
                Step(
                    title="Withdraw one account (the CLI replays the machine, proves the accounts-drive root if needed, then withdraws)",
                    command=cli("withdraw", [], {**app_opt, "--account": who, "--yes": True}),
                    expect="The withdrawal transaction succeeds; the funds go to the account per the WithdrawalOutputBuilder.",
                )
            )
        elif form == "node_cli":
            plan.placeholders.update(
                {
                    "DRIVE_ROOT_PROOF": "JSON proof of the accounts-drive root (generate it with `cartesi withdraw` on a machine that can replay the application, or your own tooling).",
                    "ACCOUNT_PROOF": "JSON proof of the account (same source).",
                }
            )
            plan.steps += [
                Step(title="Anchor the accounts-drive Merkle root (once per application)", command=node("prove-drive-root", app, opts={"--proof-file": "$DRIVE_ROOT_PROOF", "--yes": True}), expect="The root is anchored on-chain."),
                Step(title="Withdraw one account", command=node("withdraw", app, opts={"--proof-file": "$ACCOUNT_PROOF", "--yes": True}), expect="The withdrawal transaction succeeds."),
            ]
        else:
            plan.placeholders.update({"DRIVE_ROOT": "bytes32 accounts-drive root", "DRIVE_PROOF": "bytes32[] siblings proving it", "ACCOUNT_BYTES": "the account leaf bytes", "ACCOUNT_INDEX": "uint64 index of the account", "ACCOUNT_SIBLINGS": "bytes32[] siblings"})
            plan.steps += [
                Step(title="Anchor the accounts-drive root", command=command(["cast", "send", app, s.signature(appc, "proveAccountsDriveMerkleRoot"), "$DRIVE_ROOT", "$DRIVE_PROOF", *ctx.signer, "--rpc-url", ctx.rpc]), expect="status 1 (success)"),
                Step(title="Withdraw one account", command=command(["cast", "send", app, s.signature(appc, "withdraw"), "$ACCOUNT_BYTES", Raw('"($ACCOUNT_INDEX,$ACCOUNT_SIBLINGS)"'), *ctx.signer, "--rpc-url", ctx.rpc]), expect="status 1 (success)"),
            ]
            plan.notes.append("Proofs come from replaying the machine at the last accepted epoch; `cartesi withdraw` and the node machine tool generate them.")
        plan.verify += [
            Step(title="The accounts-drive root is anchored", command=command(["cast", "call", app, sig("getAccountsDriveMerkleRoot"), "--rpc-url", ctx.rpc]), expect="true and a non-zero root (false means it is not proven yet)."),
            Step(title="Withdrawals so far", command=command(["cast", "call", app, sig("getNumberOfWithdrawals"), "--rpc-url", ctx.rpc]), expect="Grew by one."),
        ]
        if ctx.network == "devnet":
            plan.verify.append(Step(title="The node recorded the withdrawal", command=jsonrpc_curl(s.devnet_url(m.devnet.jsonrpc_url) or "", "cartesi_listWithdrawals", {"application": app}) + " | jq '.result.data'", expect="A Withdrawal entry for the account."))
    if stage in ("all", "refund"):
        idx = str(input_index) if input_index is not None else "$INPUT_INDEX"
        if input_index is None:
            plan.placeholders["INPUT_INDEX"] = "The index of the deposit input that was not finalized before the foreclosure."
        if form == "cli":
            plan.steps.append(Step(title="Refund a deposit that was not finalized", command=cli("refund", [idx], {**app_opt, "--yes": True}), expect="The refund transaction succeeds."))
        elif form == "node_cli":
            plan.steps += [
                Step(title="Export the complete deposit input", command=node("read inputs", app, idx, opts={"--jsonrpc": True}) + " | jq -er '.data.raw_data' > deposit-input.hex", expect="deposit-input.hex holds 0x-hex."),
                Step(title="Refund it", command=node("refund", app, idx, opts={"--input-file": "deposit-input.hex", "--yes": True}), expect="The refund transaction succeeds."),
            ]
        else:
            plan.placeholders["INPUT_BYTES"] = "The complete InputAdded.input bytes of the deposit (cartesi_getInput raw_data)."
            plan.steps.append(Step(title="Issue the refund", command=command(["cast", "send", app, s.signature(appc, "issueRefund"), idx, "$INPUT_BYTES", *ctx.signer, "--rpc-url", ctx.rpc]), expect="status 1 (success)"))
        plan.verify.append(Step(title="The refund is recorded", command=command(["cast", "call", app, sig("wasRefundForInputIssued"), idx, "--rpc-url", ctx.rpc]), expect="true"))
    plan.data = {
        "chain_id": ctx.chain_id,
        "form": form,
        "functions": {name: s.signature(appc, name) for name in ("foreclose", "proveAccountsDriveMerkleRoot", "withdraw", "issueRefund", "isForeclosed", "getWithdrawalConfig", "wereAccountFundsWithdrawn", "wasRefundForInputIssued")},
        "withdrawal_config": m.contracts.withdrawal_config,
    }
    return plan


def register(server) -> None:
    server.add_tool(guarded(prepare_emergency_withdrawal), name="prepare_emergency_withdrawal", annotations=READ_ONLY)
