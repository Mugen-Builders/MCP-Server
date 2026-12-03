"""prepare_cartesi_command: one tool for every Cartesi CLI command, validated against the CLI's own help."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from src.server.tools._envelope import READ_ONLY
from src.server.tools.cartesi._common import (
    EXECUTION_NOTE,
    InvalidInput,
    PreparedPlan,
    Raw,
    Step,
    base_plan,
    check_address,
    check_hex,
    check_uint,
    check_url,
    fund_step,
    guarded,
    is_placeholder,
    json_word,
    jsonrpc_curl,
    resolve_stack,
    token_name_for,
)
from src.server.tools.cartesi._common import (
    command as sh,
)
from src.stacks.registry import Stack

_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_DECIMAL = re.compile(r"^\d+(?:\.\d+)?$")
_UINT_LIST = re.compile(r"^\d+(?:\s*,\s*\d+)*$")


# ---------------------------------------------------------------------------
# Value validation
# ---------------------------------------------------------------------------


def _decimal(value: str, field: str) -> str:
    if is_placeholder(value):
        return value
    if not _DECIMAL.match(value):
        raise InvalidInput(f"{field} must be a non-negative decimal number (e.g. 1 or 0.5); got {value!r}.")
    return value


def _uint_list(value: str, field: str) -> str:
    if is_placeholder(value):
        return value
    if not _UINT_LIST.match(value):
        raise InvalidInput(f"{field} must be a comma-separated list of non-negative integers; got {value!r}.")
    return ",".join(x.strip() for x in value.split(","))


def _check_value(kind: str, value: str, field: str) -> str:
    if kind == "address":
        return check_address(value, field) or value
    if kind == "uint":
        return check_uint(value, field) or value
    if kind == "hex":
        return check_hex(value, field) or value
    if kind == "url":
        return check_url(value, field) or value
    if kind == "decimal":
        return _decimal(value, field)
    if kind == "uint_list":
        return _uint_list(value, field)
    if kind == "name":
        if not is_placeholder(value) and not _NAME.match(value):
            raise InvalidInput(f"{field} must use only letters, digits, '.', '_' or '-'; got {value!r}.")
        return value
    if "\x00" in value or "\n" in value:
        raise InvalidInput(f"{field} must be a single line.")
    return value


_PLACEHOLDER_KINDS = {"<address>": "address", "<number>": "uint", "<index>": "uint", "<hex>": "hex", "<url>": "url"}
_FLAG_KINDS = {  # CLI 1.5 (oclif) flags carry a generic <value>; name the important ones
    "--dapp": "address",
    "--token": "address",
    "--rpc-url": "url",
    "--mnemonic-index": "uint",
    "--amount": "decimal",
    "--tokenId": "uint",
    "--block-time": "uint",
    "--epoch-length": "uint",
    "--listen-port": "uint",
}
_ARG_KINDS = {
    "amount": "decimal",
    "token-id": "uint",
    "token-ids": "uint_list",
    "amounts": "uint_list",
    "input-index": "uint",
    "name": "name",
    "service": "name",
    "contract": "name",
}


def _option_kind(opt: dict) -> str:
    if opt.get("long") in _FLAG_KINDS:
        return _FLAG_KINDS[opt["long"]]
    return _PLACEHOLDER_KINDS.get(opt.get("value") or "", "string")


def _norm_flag(name: str) -> str:
    name = name.strip()
    if name.startswith("-"):
        return name
    return f"-{name}" if len(name) == 1 else f"--{name}"


def _find_option(cmd: dict, flag: str) -> dict | None:
    for o in [*cmd.get("options", []), *cmd.get("global_options", [])]:
        if flag in (o.get("long"), o.get("short")):
            return o
    return None


def normalize_command(s: Stack, text: str) -> tuple[str, dict]:
    path = " ".join(text.strip().split())
    path = re.sub(r"^cartesi\s+", "", path)
    cmd = s.command(path)
    if cmd is None or not path:
        top = sorted({p.split(" ")[0] for p in s.command_paths()})
        raise InvalidInput(
            f"`cartesi {path}` is not a command of CLI {s.cli_version} (stack {s.id}).",
            next_steps=[f"Commands: {', '.join(top)}. Subcommands are written with a space, e.g. 'deposit erc20'."],
        )
    if cmd.get("subcommands") and path in ("deposit", "send") and not cmd.get("arguments"):
        subs = ", ".join(f"{path} {x['name']}" for x in cmd["subcommands"])
        raise InvalidInput(f"`cartesi {path}` needs a subcommand: {subs}.")
    return path, cmd


def build_invocation(
    s: Stack, path: str, cmd: dict, arguments: list[str], options: dict[str, Any]
) -> tuple[list[str | Raw], dict[str, Any]]:
    """Validated `cartesi <path> ...` argv and the options actually used."""
    argv: list[str | Raw] = [s.manifest.cli.binary, *path.split(" ")]
    used: dict[str, Any] = {}
    for raw_name, value in options.items():
        flag = _norm_flag(str(raw_name))
        opt = _find_option(cmd, flag)
        if opt is None or opt.get("long") in ("--help", "--version"):
            valid = sorted(o["long"] for o in [*cmd.get("options", []), *cmd.get("global_options", [])] if o.get("long") not in ("--help", "--version"))
            raise InvalidInput(
                f"`cartesi {path}` has no option {flag} (CLI {s.cli_version}).",
                next_steps=[f"Options of `cartesi {path}`: {', '.join(valid) or 'none'}."],
            )
        long = opt["long"]
        if not opt.get("takes_value"):
            if value in (True, "true", None, ""):
                argv.append(long)
                used[long] = True
            elif value in (False, "false"):
                continue
            else:
                raise InvalidInput(f"{long} is a switch and takes no value; pass true or false.")
            continue
        if isinstance(value, bool) or value is None:
            raise InvalidInput(f"{long} needs a value ({opt.get('value')}).")
        values = value if isinstance(value, list) else [value]
        checked = []
        for v in values:
            sv = str(v).strip()
            if opt.get("choices") and not is_placeholder(sv):
                parts = [p.strip() for p in sv.split(",")] if long == "--services" else [sv]
                bad = [p for p in parts if p not in opt["choices"]]
                if bad:
                    raise InvalidInput(f"{long} must be one of {', '.join(opt['choices'])}; got {sv!r}.")
            if long == "--services" and not is_placeholder(sv):
                allowed = s.manifest.devnet.optional_services
                bad = [p for p in (x.strip() for x in sv.split(",")) if p not in allowed]
                if bad:
                    raise InvalidInput(f"--services accepts {', '.join(allowed)}; got {', '.join(bad)}.")
            sv = _check_value(_option_kind(opt), sv, long)
            argv.extend([long, sv])
            checked.append(sv)
        used[long] = checked if isinstance(value, list) else checked[0]

    specs = cmd.get("arguments", [])
    required = [a for a in specs if a.get("required")]
    variadic = any(a.get("variadic") for a in specs)
    if len(arguments) < len(required):
        names = ", ".join(f"<{a['name']}>" for a in required)
        raise InvalidInput(f"`cartesi {path}` needs {len(required)} argument(s): {names}.")
    if not variadic and len(arguments) > len(specs):
        names = " ".join(f"[{a['name']}]" for a in specs) or "none"
        raise InvalidInput(f"`cartesi {path}` takes at most {len(specs)} argument(s): {names}; got {len(arguments)}.")
    if any(str(a).startswith("-") for a in arguments):
        argv.append("--")  # a positional value starting with '-' must not be read as an option
    for i, value in enumerate(arguments):
        spec = specs[min(i, len(specs) - 1)] if specs else {"name": f"arg{i}"}
        kind = _ARG_KINDS.get(spec["name"], "string")
        if path == "send" and spec["name"] == "input":
            enc = used.get("--encoding")
            kind = "hex" if enc == "hex" else "string"
        argv.append(_check_value(kind, str(value), f"<{spec['name']}>"))
    return argv, used


# ---------------------------------------------------------------------------
# Plan enrichment per command
# ---------------------------------------------------------------------------


def _units(amount: str, decimals: int) -> str:
    """Decimal token amount -> base units (exact), or a cast substitution for a placeholder."""
    if is_placeholder(amount):
        return f"$(cast parse-units {amount} {decimals})"
    try:
        value = Decimal(amount) * (Decimal(10) ** decimals)
    except InvalidOperation as exc:  # pragma: no cover - validated earlier
        raise InvalidInput(f"bad amount {amount!r}") from exc
    if value != value.to_integral_value():
        raise InvalidInput(f"{amount} has more than {decimals} decimal places.")
    return str(int(value))


def _units_word(amount: str, decimals: int) -> str | Raw:
    u = _units(amount, decimals)
    return Raw(f'"{u}"') if u.startswith("$(") else u


def _current_send_extras(s: Stack, path: str, arguments: list[str], used: dict, plan: PreparedPlan) -> None:
    devnet = s.manifest.devnet
    rpc = used.get("--rpc-url") or s.devnet_url(devnet.chain_url) or ""
    sender = used.get("--from") or s.account("default_sender").address
    for role in ("node_signer", "prt_signer"):
        acct = devnet.accounts.get(role)
        if acct and isinstance(sender, str) and sender.lower() == acct.address.lower():
            plan.warnings.append(f"--from {sender} is devnet account {acct.index}: {acct.role}. Use the default sender instead.")
    if path.startswith("deposit "):
        kind = path.split(" ", 1)[1]
        token = used.get("--token")
        tname = token_name_for(s, token)
        if kind != "ether" and not token:
            plan.warnings.append("Without --token the CLI asks for the token address interactively.")
        if tname:
            tt = devnet.test_tokens[tname]
            kw: dict[str, Any] = {}
            if kind == "erc20" and arguments and not is_placeholder(arguments[0]):
                kw["amount"] = _units(arguments[0], tt.decimals or 18)
            elif kind == "erc721" and arguments:
                kw["token_id"] = arguments[0]
            elif kind == "erc1155-single" and len(arguments) >= 2:
                kw.update(token_id=arguments[0], amount=arguments[1])
            elif kind == "erc1155-batch" and len(arguments) >= 2:
                ids, amts = arguments[0].split(","), arguments[1].split(",")
                if len(ids) != len(amts):
                    raise InvalidInput("token-ids and amounts must have the same number of entries.")
                kw.update(token_ids=[x.strip() for x in ids], amounts=[x.strip() for x in amts])
            fkind = {"erc1155-single": "erc1155_single", "erc1155-batch": "erc1155_batch"}.get(kind, kind)
            step = fund_step(s, tname, fkind, sender, rpc, **kw) if kw else None
            if step:
                plan.steps.append(step)
    app = used.get("--application") or "$APP_ADDRESS"
    if app == "$APP_ADDRESS":
        plan.placeholders.setdefault("APP_ADDRESS", "The application address or name printed by `cartesi run` (also accepted by JSON-RPC).")
    rpc_url = s.devnet_url(devnet.jsonrpc_url) or ""
    plan.verify.append(
        Step(
            title="The node received the input (newest first)",
            command=jsonrpc_curl(rpc_url, "cartesi_listInputs", {"application": app, "limit": 1, "descending": True}) + " | jq '.result.data[0] | {index, status, sender: .decoded_data.sender}'",
            expect="Your input with status ACCEPTED (NONE while it is still being processed).",
        )
    )


def _legacy_send_extras(s: Stack, path: str, argv: list[str | Raw], used: dict, plan: PreparedPlan) -> None:
    m = s.manifest
    devnet = m.devnet
    rpc = used.get("--rpc-url") or s.devnet_url(devnet.chain_url) or ""
    sender_acct = s.account("default_sender")
    index = used.get("--mnemonic-index")
    sender = sender_acct.address if index in (None, str(sender_acct.index)) else "$SENDER_ADDRESS"
    if index is None:
        argv.extend(["--mnemonic-index", str(sender_acct.index)])
    elif index == str(s.account("node_signer").index):
        plan.warnings.append(f"--mnemonic-index {index} is {s.account('node_signer').role}.")
    if "--dapp" not in used:
        argv.extend(["--dapp", "$APP_ADDRESS"])
        plan.placeholders["APP_ADDRESS"] = "The application address (`cartesi address-book` prints it as CartesiDApp while `cartesi run` is up)."
    if "--chain-id" not in used:
        argv.extend(["--chain-id", str(devnet.chain_id)])
    if "--rpc-url" not in used:
        argv.extend(["--rpc-url", rpc])
    if m.cli.wallet_note:
        plan.notes.append(m.cli.wallet_note)
    sub = path.split(" ", 1)[1] if " " in path else ""
    if sub in ("erc20", "erc721"):
        token = used.get("--token")
        if not token:
            raise InvalidInput(f"`cartesi send {sub}` on CLI 1.5 needs --token here, so the portal approval can be prepared.")
        portal_kind = "erc20" if sub == "erc20" else "erc721"
        ref = m.contracts.portals[portal_kind]
        portal = s.devnet_address(ref.contract)
        tname = token_name_for(s, token)
        if sub == "erc20":
            amount = used.get("--amount")
            if not amount:
                raise InvalidInput("`cartesi send erc20` needs --amount here (the approval must cover it).")
            if m.cli.amount_note:
                plan.notes.append(m.cli.amount_note)
            units = _units_word(amount, 18)  # CLI 1.5 always uses parseEther
            if tname and isinstance(units, str):
                st = fund_step(s, tname, "erc20", sender, rpc, amount=units)
                if st:
                    plan.steps.append(st)
            approve = s.signature("IERC20", "approve")
            plan.steps.append(
                Step(
                    title="Approve the ERC20Portal (CLI 1.5 does not do it)",
                    command=sh(["cast", "send", token, approve, portal, units, "--unlocked", "--from", sender, "--rpc-url", rpc]),
                    expect="status 1 (success)",
                )
            )
        else:
            token_id = used.get("--tokenId")
            if not token_id:
                raise InvalidInput("`cartesi send erc721` needs --tokenId here (the approval names it).")
            if tname:
                st = fund_step(s, tname, "erc721", sender, rpc, token_id=token_id)
                if st:
                    plan.steps.append(st)
            approve = s.signature("IERC721", "approve")
            plan.steps.append(
                Step(
                    title="Approve the ERC721Portal for the token (CLI 1.5 does not do it)",
                    command=sh(["cast", "send", token, approve, portal, token_id, "--unlocked", "--from", sender, "--rpc-url", rpc]),
                    expect="status 1 (success)",
                )
            )
    gql = m.node.graphql
    if gql and devnet.graphql_url:
        body = {"query": " ".join(gql.queries["inputs"].split()), "variables": {"first": 1000}}
        plan.verify.append(
            Step(
                title="The node received the input (GraphQL)",
                command=sh(["curl", "-s", "-X", "POST", s.devnet_url(devnet.graphql_url) or "", "-H", "Content-Type: application/json", "-d", json_word(body)])
                + " | jq '.data.inputs.edges[-1].node'",
                expect="Your input, with status ACCEPTED once processed.",
            )
        )


def _int_option(value: Any, default: int, plan: PreparedPlan, flag: str) -> int:
    """A numeric option value, or the default when it is a $VAR placeholder (noted for the user)."""
    if value is None:
        return default
    text = str(value)
    if text.isascii() and text.isdigit():
        return int(text)
    plan.notes.append(f"{flag} is the placeholder {text}: the URLs below use {default}; replace it with the value you choose.")
    return default


def _run_extras(s: Stack, used: dict, plan: PreparedPlan) -> None:
    devnet = s.manifest.devnet
    if s.is_legacy:
        port = _int_option(used.get("--listen-port"), devnet.port, plan, "--listen-port")
        urls = {"anvil": s.devnet_url(devnet.chain_url), "graphql": s.devnet_url(devnet.graphql_url, port=port), "inspect": s.devnet_url(devnet.inspect_url, port=port, payload="<payload>")}
    else:
        port = _int_option(used.get("--port"), devnet.port, plan, "--port")
        urls = {
            "anvil": s.devnet_url(devnet.chain_url, port=port),
            "jsonrpc": s.devnet_url(devnet.jsonrpc_url, port=port),
            "inspect": s.devnet_url(devnet.inspect_url, port=port, application="<application>"),
        }
        if devnet.port_fallback and "--port" not in used:
            plan.notes.append(f"The CLI prefers port {devnet.port} and falls back within +{devnet.port_fallback} when it is busy; it prints the URLs it uses.")
        services = used.get("--services")
        if services:
            for name in str(services).split(","):
                path = devnet.service_paths.get(name.strip())
                if path:
                    urls[name.strip()] = f"http://{devnet.host}:{port}{path}"
        defaults = {o["long"]: o.get("default") for o in (s.command("run") or {}).get("options", []) if o.get("default") not in (None, "false", "[]")}
        plan.data["defaults"] = defaults
        epoch = _int_option(used.get("--epoch-length") or defaults.get("--epoch-length"), 0, plan, "--epoch-length")
        block_time = used.get("--block-time") or defaults.get("--block-time")
        if epoch >= 100:
            plan.warnings.append(
                f"Epochs close every {epoch} blocks{f' (~{epoch * int(block_time) // 60} min at block time {block_time}s)' if block_time and str(block_time).isdigit() else ''}: "
                f"claims and voucher execution wait for that. For quick tests pass --epoch-length 10, or mine blocks: `cast rpc anvil_mine {epoch} --rpc-url {urls['anvil']}`."
            )
        plan.verify.append(
            Step(
                title="The node answers JSON-RPC",
                command=jsonrpc_curl(urls["jsonrpc"] or "", "cartesi_listApplications", {}) + " | jq '.result.data[] | {name, iapplication_address, enabled, status}'",
                expect="Your application with enabled true and status OK.",
            )
        )
    plan.data["urls"] = urls
    plan.verify.insert(0, Step(title="The devnet chain is up", command=sh(["cast", "block-number", "--rpc-url", urls["anvil"] or ""]), expect="A block number that grows."))


async def prepare_cartesi_command(
    command: str,
    arguments: list[str] | None = None,
    options: dict[str, str | int | bool | list[str]] | None = None,
    project_dir: str | None = None,
    stack: str | None = None,
) -> PreparedPlan:
    """Prepare any Cartesi CLI command (create, build, run, send, deposit ..., withdraw, refund, foreclose, status,
    logs, address-book, doctor, hash, shell, clean), validated against that CLI version's own help.

    command_name: e.g. "run", "send", "deposit erc20" (subcommands with a space).
    arguments: positional arguments in order (e.g. ["10"] for `deposit ether 10`).
    options: flags by name, e.g. {"--block-time": 2, "--epoch-length": 10} or {"token": "0x..."}; switches take true.
    stack: stack id or CLI version (default: the newest supported stack). Adds funding/approval steps the CLI does
    not do, devnet URLs, and verification steps.
    """
    s = resolve_stack(stack)
    path, cmd = normalize_command(s, command)
    note = s.manifest.cli.commands.get(path) or s.manifest.cli.commands.get(path.split(" ")[0])
    argv, used = build_invocation(s, path, cmd, [str(a) for a in (arguments or [])], dict(options or {}))
    plan = base_plan(s, f"`cartesi {path}` for CLI {s.cli_version}.", notes=[EXECUTION_NOTE])
    if note:
        plan.notes.extend(note.notes)
        if note.summary:
            plan.summary = f"`cartesi {path}`: {note.summary}"
    if note and note.requires_project_dir:
        if project_dir:
            if "\n" in project_dir or "\x00" in project_dir:
                raise InvalidInput("project_dir must be a single-line path.")
            plan.steps.append(Step(title="Change into the project directory", command=sh(["cd", project_dir])))
        else:
            plan.preconditions.append("Run it from the project directory (the one with the Dockerfile and cartesi.toml).")
    if note and note.devnet_only:
        plan.preconditions.append("`cartesi run` is running for this project (devnet).")

    top = path.split(" ")[0]
    if top in ("send", "deposit"):
        if s.is_legacy:
            _legacy_send_extras(s, path, argv, used, plan)
        else:
            _current_send_extras(s, path, list(arguments or []), used, plan)
    elif top == "run":
        _run_extras(s, used, plan)
    elif top in ("withdraw", "refund", "foreclose"):
        plan.preconditions.append("The application was deployed with a WithdrawalConfig ([withdrawal] in cartesi.toml); otherwise it cannot be foreclosed.")
        plan.notes.append("For the full flow, its contract-level form and verification, use prepare_emergency_withdrawal.")
    plan.steps.append(Step(title=f"Run `cartesi {path}`", command=sh(argv), expect=None))
    plan.data.update(
        {
            "command": path,
            "options_used": used,
            "available_options": sorted(o["long"] for o in [*cmd.get("options", []), *cmd.get("global_options", [])] if o.get("long") not in ("--help", "--version")),
            "arguments": [a["name"] for a in cmd.get("arguments", [])],
            "subcommands": [x["name"] for x in cmd.get("subcommands", [])],
            "install": s.manifest.cli.install,
        }
    )
    return plan


def register(server) -> None:
    server.add_tool(guarded(prepare_cartesi_command), name="prepare_cartesi_command", annotations=READ_ONLY)
