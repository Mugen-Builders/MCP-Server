"""Node-facing tools: build_jsonrpc_request, prepare_inspect_request, prepare_node_deployment."""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import quote

from src.server.tools._envelope import READ_ONLY
from src.server.tools.cartesi._common import (
    EXECUTION_NOTE,
    InvalidInput,
    PreparedPlan,
    Raw,
    Step,
    base_plan,
    check_address,
    check_chain,
    check_int,
    check_url,
    command,
    contract_address,
    dq,
    guarded,
    is_placeholder,
    json_word,
    jsonrpc_curl,
    resolve_stack,
)
from src.stacks import openrpc
from src.stacks.registry import Stack, default_stack

# ---------------------------------------------------------------------------
# build_jsonrpc_request
# ---------------------------------------------------------------------------


def _legacy_graphql_hint(s: Stack) -> InvalidInput:
    gql = s.manifest.node.graphql
    queries = sorted(gql.queries) if gql else []
    return InvalidInput(
        f"{s.id} has no JSON-RPC API: rollups-node 1.5 serves GraphQL.",
        next_steps=[
            f"GraphQL queries known for {s.id}: {', '.join(queries)} (resource cartesi://stack/{s.id}/manifest, node.graphql).",
            "Upgrade to the current stack for the JSON-RPC API.",
        ],
        data={"graphql_url": s.devnet_url(s.manifest.devnet.graphql_url), "queries": gql.queries if gql else {}},
    )


async def build_jsonrpc_request(
    method: str,
    params: dict[str, Any] | None = None,
    node_url: str | None = None,
    stack: str | None = None,
) -> PreparedPlan:
    """Build and validate a rollups-node JSON-RPC request against the node's own OpenRPC spec.

    method: e.g. "cartesi_getOutput" (the "cartesi_" prefix may be omitted). params: by name, e.g.
    {"application": "my-app", "output_index": 3}. Decimal integers for index parameters are converted to the
    0x-hex the node requires. Returns the request JSON, a curl command, the result shape, the method's errors and
    pagination/polling guidance. node_url defaults to the devnet JSON-RPC URL.
    """
    s = resolve_stack(stack)
    if s.is_legacy or s.openrpc is None:
        raise _legacy_graphql_hint(s)
    spec = s.openrpc
    name = method.strip()
    if not name.startswith("cartesi_") and not name.startswith("rpc."):
        name = f"cartesi_{name}"
    m = s.jsonrpc_method(name)
    if m is None:
        names = sorted(x["name"] for x in s.jsonrpc_methods())
        raise InvalidInput(f"{name} is not a method of rollups-node {s.manifest.components['rollups_node']['tag']}.", next_steps=[f"Methods: {', '.join(names)}."])
    try:
        clean, conv_notes = openrpc.coerce_and_validate(spec, m, dict(params or {}))
    except openrpc.ParamError as exc:
        raise InvalidInput(str(exc), data={"params": [{"name": p["name"], "required": bool(p.get("required")), "type": openrpc.describe_schema(spec, p["schema"])} for p in m["params"]]}) from exc
    url = check_url(node_url, "node_url") or s.devnet_url(s.manifest.devnet.jsonrpc_url) or ""
    request = {"jsonrpc": "2.0", "id": 1, "method": name, "params": clean}
    rules = s.manifest.node.jsonrpc
    assert rules is not None
    errors = openrpc.method_errors(spec, m)
    for e in errors:
        note = rules.error_notes.get(str(e["code"]))
        if note:
            e["meaning"] = note
    result_ref = (m.get("result", {}).get("schema", {}).get("$ref") or "").split("/")[-1]
    plan = base_plan(s, f"{name}: {m.get('summary', '')}".strip(), notes=[*conv_notes])
    plan.steps.append(Step(title=f"Call {name}", command=jsonrpc_curl(url, name, clean) + " | jq", expect=rules.returns.get(name) or f"result: {result_ref}"))
    if name.startswith("cartesi_list"):
        plan.notes.append(rules.rules["paging"])
        plan.notes.append("Page with offset += limit until offset >= result.pagination.total_count.")
    if name.startswith("cartesi_get") and any(e["code"] == -31001 for e in errors):
        plan.notes.append(rules.error_notes.get("-31001", ""))
    if name in ("cartesi_listOutputs", "cartesi_getExecutedOutputCount") and rules.executed_outputs_sync:
        plan.notes.append(rules.executed_outputs_sync)
    plan.notes.append(rules.rules["results"])
    plan.data = {
        "request": request,
        "url": url,
        "description": m.get("description", ""),
        "params": [
            {"name": p["name"], "required": bool(p.get("required")), "type": openrpc.describe_schema(spec, p["schema"]), "description": p.get("description", "")}
            for p in m["params"]
        ],
        "result_schema": result_ref,
        "errors": errors,
    }
    plan.sources = [f"cartesi/rollups-node {s.manifest.components['rollups_node']['tag']}: internal/jsonrpc/jsonrpc-discover.json"]
    return plan


# ---------------------------------------------------------------------------
# prepare_inspect_request
# ---------------------------------------------------------------------------

_PRINTF_LIMIT = 8192


def _printf_bytes(data: bytes) -> str:
    """A POSIX `printf` that writes exactly these bytes (octal escapes work in every printf)."""
    return "printf '" + "".join(f"\\{b:03o}" for b in data) + "'"


async def prepare_inspect_request(
    application: str | None = None,
    payload: str = "",
    payload_encoding: Literal["text", "hex"] = "text",
    node_url: str | None = None,
    stack: str | None = None,
) -> PreparedPlan:
    """Prepare an inspect (read-only query) request to the application and show how to decode the reports.

    application: name or address (current stack). payload: the query as text or 0x-hex. node_url: base URL of the
    inspect server, e.g. http://<node>:10012 (default: the devnet); /inspect/<application> is appended. The current stack takes a raw-body POST; CLI 1.5 a GET with the payload
    in the path.
    """
    s = resolve_stack(stack)
    m = s.manifest
    ins = m.inspect
    if payload_encoding == "hex":
        if not payload.startswith("0x") or len(payload) % 2:
            raise InvalidInput("payload must be 0x-hex with an even number of digits when payload_encoding is 'hex'.")
        try:
            raw = bytes.fromhex(payload[2:])
        except ValueError as exc:
            raise InvalidInput("payload is not valid hex.") from exc
    else:
        raw = payload.encode()
    if ins.max_bytes and len(raw) > ins.max_bytes:
        raise InvalidInput(f"payload is {len(raw)} bytes; inspect accepts at most {ins.max_bytes}.")
    base = check_url(node_url, "node_url")
    plan = base_plan(s, f"Inspect ({ins.method}) with a {len(raw)}-byte payload.", notes=[EXECUTION_NOTE, ins.request, *ins.notes])
    decode = " | jq -r '.reports[].payload'"
    if ins.method == "POST":
        app = (application or "$APP").strip()
        if is_placeholder(app):
            plan.placeholders[app[1:]] = "The application name or address."
        elif app.startswith("0x"):
            check_address(app, "application", allow_placeholder=False)
        elif not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", app):
            raise InvalidInput("application must be an application name (letters, digits, '.', '_', '-') or a 0x address.")
        app_path = quote(app, safe="$")
        if base:
            # node_url is the inspect server's base (e.g. http://<node>:10012); the route is /inspect/<app>
            url = base.rstrip("/") + "/inspect/" + app_path if not is_placeholder(base) else base + "/inspect/" + app_path
        else:
            url = s.devnet_url(m.devnet.inspect_url, application=app_path) or ""
        # URL parts are validated (no quotes, backslashes, backticks or $ other than exact placeholders), so double
        # quotes are safe and let $APP / $NODE_URL expand.
        url_word: str | Raw = dq(url) if "$" in url else url
        if len(raw) <= _PRINTF_LIMIT:
            # printf writes the exact bytes; a text body passed to --data-binary directly would be read as a file
            # name when it starts with @.
            body = _printf_bytes(raw) + " | " + command(["curl", "-s", "-X", "POST", url_word, "--data-binary", "@-"])
        else:
            body = command(["curl", "-s", "-X", "POST", url_word, "--data-binary", "@payload.bin"])
            plan.preconditions.append("Write the payload bytes to payload.bin first (e.g. `echo <hex without 0x> | xxd -r -p > payload.bin`).")
        plan.steps.append(Step(title="Send the inspect request", command=body + " | jq", expect=ins.response))
        plan.steps.append(Step(title="Print the report payloads (hex)", command=body + decode, expect="One 0x-hex line per report."))
        plan.verify.append(Step(title="Decode the first report as text", command="REPORT=$(" + body + " | jq -r '.reports[0].payload'); cast to-ascii \"$REPORT\"", expect="The application's answer as text (if it is text)."))
        if ins.errors:
            plan.notes.append(ins.errors)
        plan.data = {"method": "POST", "url": url, "body_bytes": len(raw), "body_hex": "0x" + raw.hex()}
    else:
        if base:
            prefix = (base.rstrip("/") if not is_placeholder(base) else base) + "/inspect/"
        else:
            prefix = (s.devnet_url(m.devnet.inspect_url, payload="") or "")
        path = quote(raw.decode("utf-8", "surrogateescape") if payload_encoding == "text" else payload, safe="")
        url = prefix + path
        url_word = dq(url) if "$" in url else url
        plan.steps.append(Step(title="Send the inspect request (GET)", command=command(["curl", "-s", url_word]) + " | jq", expect=ins.response))
        plan.steps.append(Step(title="Print the report payloads (hex)", command=command(["curl", "-s", url_word]) + decode, expect="One 0x-hex line per report."))
        plan.data = {"method": "GET", "url": url}
    return plan


# ---------------------------------------------------------------------------
# prepare_node_deployment
# ---------------------------------------------------------------------------


def _node_flag(s: Stack, path: str, flag: str) -> str:
    if s.node_option(path, flag) is None:
        raise InvalidInput(f"`cartesi-rollups-cli {path}` has no {flag} on {s.id}.")  # pragma: no cover - guards drift
    return flag


async def prepare_node_deployment(
    consensus: Literal["authority", "quorum", "prt"] = "authority",
    chain_id: int | None = None,
    application_name: str = "my-app",
    template_path: str | None = None,
    epoch_length: int | None = None,
    claim_staging_period: int | None = None,
    validators: list[str] | None = None,
    withdrawal: dict[str, Any] | None = None,
    application_owner: str | None = None,
    stack: str | None = None,
) -> PreparedPlan:
    """Prepare a live deployment with a standalone rollups-node: build, database, contracts (Authority, Quorum or PRT),
    node environment (claimer and the separate PRT signer) and checks.

    chain_id defaults to the stack's usual testnet. withdrawal: optional WithdrawalConfig to enable emergency withdrawal, keys guardian, log2_leaves_per_account,
    log2_max_num_of_accounts, accounts_drive_start_index, withdrawal_output_builder. validators: Quorum members.
    """
    s = resolve_stack(stack)
    m = s.manifest
    if chain_id is None:
        chain_id = m.deploy.default_chain_id
    if s.is_legacy or not s.node_commands or chain_id is None:
        raise InvalidInput(
            f"{s.id} deployments are not covered by this tool (CLI 1.5 uses its own interactive `cartesi deploy`).",
            next_steps=[f"Upgrade to {default_stack().id} for standalone-node deployment."],
        )
    check_chain(s, chain_id)
    if chain_id == m.devnet.chain_id:
        raise InvalidInput("The devnet needs no deployment: `cartesi run` deploys the application (see prepare_cartesi_command run).")
    if not application_name or not all(c.isalnum() or c in "-_" for c in application_name):
        raise InvalidInput("application_name must use letters, digits, '-' or '_'.")
    check_int(epoch_length, "epoch_length", 1)
    check_int(claim_staging_period, "claim_staging_period", 0)
    tpl = template_path or m.deploy.template_path or ".cartesi/image"
    if "\n" in tpl or "\x00" in tpl:
        raise InvalidInput("template_path must be a single-line path.")
    owner = check_address(application_owner, "application_owner")

    # Contracts this deployment relies on must have code on the chain.
    factories = ["ApplicationFactory", "SelfHostedApplicationFactory", "InputBox"]
    if consensus == "prt":
        factories.append("DaveAppFactory")
    if consensus == "quorum":
        factories.append("QuorumFactory")
    addresses = {name: contract_address(s, name, chain_id) for name in factories}

    plan = base_plan(s, f"Deploy {application_name} ({consensus}) on {s.chain_name(chain_id)} with a standalone rollups-node.", notes=[EXECUTION_NOTE, *m.deploy.notes])
    plan.preconditions += [
        f"rollups-node {m.components['rollups_node']['tag']} installed (`cartesi-rollups-node`, `cartesi-rollups-cli`). {m.node.version_note or ''}".strip(),
        "A PostgreSQL database for this node.",
        f"Funded signer accounts on {s.chain_name(chain_id)}: the claimer and a different PRT signer.",
    ]
    env_lines = [
        f"export CARTESI_BLOCKCHAIN_ID={chain_id}",
        'export CARTESI_BLOCKCHAIN_HTTP_ENDPOINT="$RPC_URL"',
        'export CARTESI_DATABASE_CONNECTION="$DATABASE_URL"',
        "export CARTESI_AUTH_KIND=private_key_file",
        'export CARTESI_AUTH_PRIVATE_KEY_FILE="$CLAIMER_KEY_FILE"',
        "export CARTESI_PRT_AUTH_KIND=private_key_file",
        'export CARTESI_PRT_AUTH_PRIVATE_KEY_FILE="$PRT_KEY_FILE"',
    ]
    plan.placeholders.update(
        {
            "RPC_URL": f"An RPC endpoint for {s.chain_name(chain_id)}.",
            "DATABASE_URL": "postgres://user:password@host:5432/dbname",
            "CLAIMER_KEY_FILE": "Path to a file holding the claimer key (keep it out of shell history).",
            "PRT_KEY_FILE": "Path to a file holding the PRT signer key; a different address from the claimer.",
        }
    )
    # The node CLI has no default contract addresses: export the ones this deployment uses, named as the CLI's own
    # help lists them (CARTESI_CONTRACTS_<NAME>_ADDRESS), with the addresses that have code on this chain.
    paths = ["deploy application"] + (["deploy quorum"] if consensus == "quorum" else [])
    contract_env: dict[str, str] = {}
    for p in paths:
        for e in (s.node_command(p) or {}).get("environment", []):
            m_env = re.fullmatch(r"CARTESI_CONTRACTS_([A-Z0-9_]+)_ADDRESS", e["name"])
            if not m_env:
                continue
            contract = "".join(w.capitalize() for w in m_env.group(1).lower().split("_"))
            if contract in addresses:
                contract_env[e["name"]] = addresses[contract]
    missing = sorted(set(addresses) - {"".join(w.capitalize() for w in n[len("CARTESI_CONTRACTS_") : -len("_ADDRESS")].lower().split("_")) for n in contract_env})
    if missing:
        plan.notes.append(f"Not configurable through the CLI environment on this release: {', '.join(missing)} (taken from the application or the factories).")
    env_lines += [f"export {k}={v}" for k, v in sorted(contract_env.items())]
    plan.steps += [
        Step(title="Build the machine and print its template hash", command="cartesi build && cartesi hash", expect=f"The template is stored at {tpl}."),
        Step(title="Configure the node and CLI environment (signers from files, never inline keys; contract addresses for the CLI)", command="; ".join(env_lines)),
        Step(title="Create the node database schema", command="cartesi-rollups-cli db init", expect="The schema is created (needed once, and after upgrading to this release)."),
    ]
    deploy: list[str | Raw] = ["cartesi-rollups-cli", "deploy", "application", application_name, tpl]
    path = "deploy application"
    if consensus == "quorum":
        vals = [check_address(v, "validators") or v for v in (validators or [])]
        if len(vals) < 1:
            raise InvalidInput("A Quorum needs at least one validator address (validators).")
        quorum = ["cartesi-rollups-cli", "deploy", "quorum"]
        for v in vals:
            quorum += [_node_flag(s, "deploy quorum", "--validator"), v]
        if epoch_length:
            quorum += [_node_flag(s, "deploy quorum", "--epoch-length"), str(epoch_length)]
        if claim_staging_period is not None:
            quorum += [_node_flag(s, "deploy quorum", "--claim-staging-period"), str(claim_staging_period)]
        plan.steps.append(
            Step(
                title="Deploy the Quorum consensus and keep its address",
                command="QUORUM_ADDRESS=$(" + command(quorum) + " | sed -n 's/^Consensus address: *//p'); echo \"$QUORUM_ADDRESS\"",
                expect="The new Quorum address (the CLI prints it as `Consensus address: 0x...`).",
            )
        )
        deploy += [_node_flag(s, path, "--consensus"), "$QUORUM_ADDRESS"]
    elif consensus == "prt":
        deploy.append(_node_flag(s, path, "--prt"))
    if epoch_length and consensus != "quorum":
        deploy += [_node_flag(s, path, "--epoch-length"), str(epoch_length)]
    if claim_staging_period is not None and consensus != "quorum":
        deploy += [_node_flag(s, path, "--claim-staging-period"), str(claim_staging_period)]
    if owner:
        deploy += [_node_flag(s, path, "--application-owner"), owner]
    if withdrawal:
        keys = ["guardian", "log2_leaves_per_account", "log2_max_num_of_accounts", "accounts_drive_start_index", "withdrawal_output_builder"]
        unknown = set(withdrawal) - set(keys)
        if unknown or set(keys) - set(withdrawal):
            raise InvalidInput(f"withdrawal needs exactly these keys: {', '.join(keys)}.")
        # Values become immutable on-chain: accept exact integers only (no floats, booleans or strings).
        wc = {
            "guardian": check_address(str(withdrawal["guardian"]), "withdrawal.guardian", allow_placeholder=False),
            "log2_leaves_per_account": check_int(withdrawal["log2_leaves_per_account"], "withdrawal.log2_leaves_per_account", 0, 255),
            "log2_max_num_of_accounts": check_int(withdrawal["log2_max_num_of_accounts"], "withdrawal.log2_max_num_of_accounts", 0, 255),
            "accounts_drive_start_index": check_int(withdrawal["accounts_drive_start_index"], "withdrawal.accounts_drive_start_index", 0, 2**64 - 1),
            "withdrawal_output_builder": check_address(str(withdrawal["withdrawal_output_builder"]), "withdrawal.withdrawal_output_builder", allow_placeholder=False),
        }
        deploy += [_node_flag(s, path, "--withdrawal-config"), json_word(wc)]
        plan.notes.append(f"WithdrawalConfig {m.contracts.withdrawal_config}")
    else:
        plan.warnings.append("No WithdrawalConfig: this application can never be foreclosed, so users have no emergency withdrawal. Pass `withdrawal` to enable it.")
    plan.steps.append(Step(title="Deploy and register the application", command=command(deploy), expect="The application address, registered and enabled in the node database."))
    plan.steps.append(Step(title="Start the node", command="cartesi-rollups-node", expect="Logs show the application being read; /readyz on :10000 returns 200 (service readiness only)."))
    rpc_local = m.node.jsonrpc_url or ""
    plan.verify += [
        Step(title="The node lists the application", command="cartesi-rollups-cli app list", expect=f'JSON with "name": "{application_name}" and "enabled": true'),
        Step(title="JSON-RPC answers", command=jsonrpc_curl(rpc_local, "cartesi_getApplication", {"application": application_name}) + " | jq '.result.data | {name, iapplication_address, enabled, status}'", expect="enabled true, status OK"),
    ]
    plan.data = {
        "chain_id": chain_id,
        "consensus": consensus,
        "contracts": addresses,
        "required_env": m.deploy.required_env,
        "defaults": m.deploy.defaults,
        "upgrade_note": m.deploy.upgrade_note,
        "not_variables": m.deploy.no_such_variables,
        "deploy_flags": sorted(o["long"] for o in [*(s.node_command(path) or {}).get("options", []), *(s.node_command(path) or {}).get("global_options", [])]),
        "env_from_cli_help": [e["name"] for e in (s.node_command(path) or {}).get("environment", [])],
        "contract_env": contract_env,
    }
    return plan


def register(server) -> None:
    server.add_tool(guarded(build_jsonrpc_request), name="build_jsonrpc_request", annotations=READ_ONLY)
    server.add_tool(guarded(prepare_inspect_request), name="prepare_inspect_request", annotations=READ_ONLY)
    server.add_tool(guarded(prepare_node_deployment), name="prepare_node_deployment", annotations=READ_ONLY)

