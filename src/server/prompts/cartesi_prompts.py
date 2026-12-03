"""Multi-step Cartesi workflows as MCP prompts (no database; shared by the hosted and local servers)."""

from __future__ import annotations

from src.stacks.registry import default_stack

_START = (
    "Ask for `cartesi --version` if you do not know it and call detect_cartesi_stack; pass the stack id it returns as "
    "`stack` to every Cartesi tool. Never ask for or repeat a private key: the tools return commands with placeholders, "
    "and the user runs them on their machine."
)


def deposit_and_withdraw_flow(asset: str = "erc20", network: str = "devnet") -> str:
    """Deposit an asset into a Cartesi application and get it back out through a voucher."""
    return (
        f"Guide the user through depositing {asset} into their Cartesi application on {network} and withdrawing it. {_START}\n"
        "1. On the devnet call prepare_cartesi_command with command='deposit "
        + ("ether" if asset == "ether" else asset)
        + "' (it adds the test-token mint step); on a live chain call prepare_contract_call with the matching deposit action "
        "(it adds the approval and only offers chains where the portal has code).\n"
        "2. Explain what the application receives: read cartesi://stack/{id}/app-guide (portal payload layouts) or call "
        "decode_payload on the input payload with msg_sender = the portal.\n"
        "3. For the withdrawal, the application must emit a voucher (e.g. an ERC-20 transfer back to the user). Then follow "
        "execute_voucher_flow: the voucher becomes executable only after its epoch's claim is accepted.\n"
        "4. Verify balances with the verify steps the tools return."
    )


def execute_voucher_flow(application: str = "$APP_ADDRESS", output_index: int = 0) -> str:
    """Execute a voucher (or validate a notice) once its claim is accepted."""
    return (
        f"Help the user execute output {output_index} of application {application}. {_START}\n"
        "1. Find the output: build_jsonrpc_request method='cartesi_listOutputs' (current stack) and check decoded_data; "
        "decode_payload decodes raw_data.\n"
        "2. Call prepare_output_execution with the output index (CLI 1.5: input_index and the voucher index within it).\n"
        "3. Run its steps in one shell: fetch the proof, check the epoch status is CLAIM_ACCEPTED, check wasOutputExecuted is "
        "false, dry-run validateOutput, then executeOutput.\n"
        "4. If siblings are null or the epoch is not accepted yet, wait: on the devnet, epochs close every --epoch-length "
        "blocks (mine blocks with anvil_mine to speed it up)."
    )


def deploy_application(consensus: str = "authority", chain_id: int | None = None) -> str:
    """Deploy an application to a live chain with a standalone rollups-node (Authority, Quorum or PRT)."""
    cur = default_stack()
    chain_id = chain_id or cur.manifest.deploy.default_chain_id
    return (
        f"Plan a {consensus} deployment on chain {chain_id} with rollups-node {cur.manifest.components['rollups_node'].get('tag')}. {_START}\n"
        "1. Read cartesi://stack/{id}/contracts/" + str(chain_id) + " to confirm the factories have code on that chain.\n"
        "2. Ask whether the application needs emergency withdrawal; if so collect the WithdrawalConfig (guardian, "
        "log2_leaves_per_account, log2_max_num_of_accounts, accounts_drive_start_index, withdrawal_output_builder).\n"
        f"3. Call prepare_node_deployment with consensus='{consensus}', chain_id={chain_id} and the config.\n"
        "4. Stress the two separate signers (claimer and PRT), the fresh database, and that `cartesi deploy` is a no-op.\n"
        "5. After deployment, verify with the returned checks and build_jsonrpc_request method='cartesi_getApplication'."
    )


def emergency_withdrawal_flow(application: str = "$APP_ADDRESS") -> str:
    """Foreclose an application and let users withdraw or get refunds."""
    return (
        f"Walk the user through the emergency withdrawal of application {application}. {_START}\n"
        "1. Confirm the application was deployed with a WithdrawalConfig and who the guardian is (prepare_emergency_withdrawal "
        "returns a getWithdrawalConfig call).\n"
        "2. Make clear that foreclosure is irreversible and that a sequencer serving the app must be stopped first.\n"
        "3. Call prepare_emergency_withdrawal with stage='all' (or one stage) and form 'cli' on the devnet, 'node_cli' on a "
        "live chain.\n"
        "4. For deposits that arrived after the last accepted epoch, use the refund stage with their input index."
    )


def sequencer_quickstart(application: str = "$APP_ADDRESS") -> str:
    """Submit user operations through the app-specific sequencer (experimental)."""
    cur = default_stack()
    seq = cur.manifest.sequencer
    version = seq.version if seq else "(not available)"
    return (
        f"Help the user use the app-specific sequencer {version} for application {application}; it is experimental. {_START}\n"
        "1. If they need a local sequencer, call sequencer_devnet_plan (setup, then run, with the gotchas).\n"
        "2. The user must have a fee balance: deposit the fee token through the Erc20Portal first (prepare_cartesi_command "
        "deposit erc20 on the devnet).\n"
        "3. Call sequencer_submission_plan, then sequencer_build_userop with the nonce and suggested_max_fee it reads.\n"
        "4. If a submission fails, call explain_sequencer_error with the HTTP status, code and message."
    )


def build_cartesi_app(language: str = "python") -> str:
    """Write the backend of a Cartesi application (rollup endpoints, deposits, outputs)."""
    return (
        f"Help the user write a Cartesi application backend in {language}. {_START}\n"
        "1. Read cartesi://stack/{id}/app-guide: rollup HTTP endpoints, advance metadata, portal payload layouts, output "
        "encodings and inspect.\n"
        f"2. Create the project with prepare_cartesi_command command='create' (template '{language}' if the CLI offers it), "
        "then 'build' and 'run'.\n"
        "3. Identify deposits by metadata.msg_sender == the portal address and decode them with the layout (decode_payload "
        "checks your parsing).\n"
        "4. Test with prepare_cartesi_command command='send' and prepare_inspect_request."
    )


PROMPTS = (
    deposit_and_withdraw_flow,
    execute_voucher_flow,
    deploy_application,
    emergency_withdrawal_flow,
    sequencer_quickstart,
    build_cartesi_app,
)


def register(server) -> None:
    for fn in PROMPTS:
        server.prompt()(fn)
