"""Shared pieces of the Cartesi tools: the typed response, stack resolution, validation and shell quoting.

Every fact comes from a stack (`src.stacks`): this module and the tool modules hold no addresses, selectors,
signatures, ports or versions of their own (a test scans them for literals).

The hosted server prepares commands; it never executes or signs anything. No tool accepts or returns a
private key: devnet commands use the unlocked anvil accounts (`--unlocked --from`), live-chain commands use a
cast keystore account (`--account "$KEYSTORE_ACCOUNT"`).
"""

from __future__ import annotations

import functools
import inspect
import json
import re
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.server.tools._envelope import error_result
from src.stacks.registry import Stack, StackError, default_stack, get_stack, load_stacks

Support = Literal["supported", "legacy", "unsupported"]

_SHELL_VAR = re.compile(r"^\$[A-Za-z_][A-Za-z0-9_]*$")
_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
_HEX_BYTES = re.compile(r"^0x(?:[0-9a-fA-F]{2})*$")
_UINT = re.compile(r"^(?:0x[0-9a-fA-F]+|[0-9]+)$")
_SEMVER = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z][0-9A-Za-z.-]*))?")
UINT256_MAX = 2**256 - 1
UINT64_MAX = 2**64 - 1

EXECUTION_NOTE = "Run these commands on your own machine. This server only prepares them; it never signs or sends anything."


# ---------------------------------------------------------------------------
# Response model
# ---------------------------------------------------------------------------


class Step(BaseModel):
    title: str
    command: str = Field(description="A POSIX shell command; values you must supply are ${PLACEHOLDER}s.")
    expect: str | None = Field(default=None, description="What success looks like.")


class PreparedPlan(BaseModel):
    """The typed result of every Cartesi tool that prepares commands."""

    stack: str = Field(description="Stack id the facts came from (see cartesi://stacks).")
    support: Support
    summary: str
    preconditions: list[str] = Field(default_factory=list)
    placeholders: dict[str, str] = Field(default_factory=dict, description="NAME -> how to obtain it (never a value).")
    steps: list[Step] = Field(default_factory=list)
    verify: list[Step] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict, description="Tool-specific structured values.")
    sources: list[str] = Field(default_factory=list, description="Upstream references the facts came from.")


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class InvalidInput(ValueError):
    """A tool argument that cannot become a correct command; reported to the caller as a tool error."""

    def __init__(self, message: str, next_steps: list[str] | None = None, data: dict | None = None):
        super().__init__(message)
        self.next_steps = next_steps or []
        self.data = data or {}


def guarded(fn: Callable) -> Callable:
    """Turn InvalidInput into an is_error tool result with a readable message."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            result = fn(*args, **kwargs)
            if inspect.isawaitable(result):
                result = await result
            return result
        except InvalidInput as exc:
            return error_result(str(exc), next_steps=exc.next_steps, data=exc.data)

    return wrapper


# ---------------------------------------------------------------------------
# Stack resolution
# ---------------------------------------------------------------------------


def parse_version(text: str | None) -> tuple[int, int, int, str] | None:
    """Find a semver in `X.Y.Z-alpha.N`, `@cartesi/cli/X.Y.Z linux-x64 node-vN` (oclif) or `^X.Y.Z`."""
    if not text:
        return None
    m = _SEMVER.search(text)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) or ""


def version_string(v: tuple[int, int, int, str]) -> str:
    return f"{v[0]}.{v[1]}.{v[2]}" + (f"-{v[3]}" if v[3] else "")


def match_cli_version(text: str) -> tuple[Stack | None, str]:
    """-> (stack or None, explanation). None means the version is known but unsupported, or unparseable."""
    v = parse_version(text)
    if v is None:
        return None, f"could not find a version number in {text!r}"
    full = version_string(v)
    for s in load_stacks().values():
        if s.status == "unsupported":  # e.g. a scaffolded stack still under review
            continue
        d = s.manifest.detect
        if full in d.cli_versions or f"{v[0]}.{v[1]}" in d.cli_major_minor:
            return s, f"CLI {full} belongs to stack {s.id}"
    return None, f"CLI {full} matches no supported or legacy stack"


def unsupported_help(found: str | None = None) -> tuple[str, list[str]]:
    target = default_stack()
    m = target.manifest
    served = [s for s in load_stacks().values() if s.status != "unsupported"]
    msg = (
        f"{'CLI ' + found + ' is' if found else 'That version is'} not supported. This server supports "
        f"{', '.join(f'{s.id} ({s.status})' for s in served)}. Upgrade to {target.id}."
    )
    known = next((s for s in load_stacks().values() if found and found in s.manifest.detect.cli_versions), None)
    steps = [f"Install the supported CLI: `{m.cli.install}`."]
    same = known is not None and all(
        known.manifest.components.get(k) == m.components.get(k) for k in ("sdk", "rollups_node", "rollups_contracts", "prt_contracts", "machine_emulator")
    )
    if same:
        steps.append(f"{found} uses the same SDK, node and contracts as {target.id}: no rebuild or redeploy is needed.")
    else:
        steps += [
            "Rebuild the application (`cartesi build`): machines built by other emulator versions do not load.",
            "Re-check deployed addresses: contracts and their addresses differ between stacks.",
        ]
    return msg, steps


def resolve_stack(stack: str | None) -> Stack:
    """A stack id, a CLI version (`cartesi --version` output) or None for the default."""
    if stack is None or not str(stack).strip():
        return default_stack()
    value = str(stack).strip()
    stacks = load_stacks()
    if value in stacks and stacks[value].status != "unsupported":
        return stacks[value]
    if value in stacks:  # a known but superseded stack: answer with the upgrade path, never with its facts
        msg, steps = unsupported_help(stacks[value].cli_version)
        raise InvalidInput(msg, next_steps=steps, data={"known_stacks": [s.id for s in stacks.values() if s.status != "unsupported"]})
    found, why = match_cli_version(value)
    if found:
        return found
    v = parse_version(value)
    msg, steps = unsupported_help(version_string(v) if v else None)
    raise InvalidInput(
        f"Unknown stack {value!r} ({why}). {msg}",
        next_steps=[*steps, "Call detect_cartesi_stack with the output of `cartesi --version` to find the stack id."],
        data={"known_stacks": list(stacks)},
    )


def stack_or_default(stack: str | None) -> Stack:
    try:
        return resolve_stack(stack)
    except StackError as exc:  # pragma: no cover - load failures stop the server at startup
        raise InvalidInput(str(exc)) from exc


def base_plan(s: Stack, summary: str, **kwargs: Any) -> PreparedPlan:
    warnings = list(kwargs.pop("warnings", []))
    if s.status == "legacy":
        warnings.insert(
            0,
            f"{s.manifest.title} is a legacy stack: commands work on it, but new projects should use "
            f"{default_stack().id}.",
        )
    sources = list(kwargs.pop("sources", [])) or list(s.manifest.sources)
    return PreparedPlan(stack=s.id, support=s.status, summary=summary, warnings=warnings, sources=sources, **kwargs)  # type: ignore[arg-type]


def get(stack_id: str) -> Stack:
    return get_stack(stack_id)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def is_placeholder(value: str) -> bool:
    return bool(_SHELL_VAR.match(value))


def check_address(value: str | None, field: str, *, allow_placeholder: bool = True) -> str | None:
    """A 20-byte 0x address (or a $VAR placeholder), or None when not given."""
    if value is None or not str(value).strip():
        return None
    v = str(value).strip()
    if allow_placeholder and is_placeholder(v):
        return v
    if not _ADDRESS.match(v):
        raise InvalidInput(f"{field} must be a 0x-prefixed 20-byte hex address (0x + 40 hex digits); got {value!r}.")
    return v


def require_address(value: str | None, field: str, placeholder: str) -> str:
    return check_address(value, field) or placeholder


def check_uint(value: str | int | None, field: str, maximum: int = UINT256_MAX, *, allow_placeholder: bool = True) -> str | None:
    """A non-negative integer (decimal or 0x-hex, or a $VAR placeholder); returned as a decimal string."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise InvalidInput(f"{field} must be an integer; got {value!r}.")
    v = str(value).strip()
    if allow_placeholder and is_placeholder(v):
        return v
    if not _UINT.match(v):
        raise InvalidInput(f"{field} must be a non-negative integer (decimal digits or 0x-hex); got {value!r}.")
    n = int(v, 16) if v.lower().startswith("0x") else int(v)
    if n > maximum:
        raise InvalidInput(f"{field} is too large (maximum {maximum}); got {value!r}.")
    return str(n)


def check_hex(value: str | None, field: str, *, allow_placeholder: bool = True) -> str | None:
    """0x-prefixed hex bytes (even digit count), or a $VAR placeholder."""
    if value is None or not str(value).strip():
        return None
    v = str(value).strip()
    if allow_placeholder and is_placeholder(v):
        return v
    if not _HEX_BYTES.match(v):
        raise InvalidInput(f"{field} must be 0x-prefixed hex with an even number of digits; got {value!r}.")
    return v


_URL_FORBIDDEN = set('"\'`$\\<>|;{}^') | {chr(c) for c in range(0, 0x21)} | {chr(0x7F)}


def check_url(value: str | None, field: str) -> str | None:
    """An http(s) URL (or an exact $VAR placeholder), or None when not given.

    Generated commands embed URLs, so shell metacharacters (quotes, $, backticks, backslashes, ;, |, <, >, braces)
    and whitespace are refused outright. `&`, `?`, `=` and `%` are allowed (query strings) and are quoted by
    `command()` wherever a URL is used.
    """
    from urllib.parse import urlsplit

    if value is None or not value.strip():
        return None
    v = value.strip()
    if is_placeholder(v):
        return v
    bad = sorted({ch for ch in v if ch in _URL_FORBIDDEN})
    if bad:
        raise InvalidInput(f"{field} contains characters that are not allowed in a URL here ({' '.join(repr(c) for c in bad)}); got {value!r}.")
    parsed = urlsplit(v)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise InvalidInput(f"{field} must be an http(s) URL or a $VAR placeholder; got {value!r}.")
    return v


def check_int(value: int | None, field: str, low: int, high: int | None = None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidInput(f"{field} must be an integer; got {value!r}.")
    if value < low or (high is not None and value > high):
        bound = f"between {low} and {high}" if high is not None else f"at least {low}"
        raise InvalidInput(f"{field} must be {bound}; got {value}.")
    return value


def check_chain(s: Stack, chain_id: int) -> int:
    if str(chain_id) not in s.deployments:
        raise InvalidInput(
            f"Stack {s.id} lists no deployments for chain {chain_id}.",
            next_steps=[f"Chains with deployments: {', '.join(f'{c} ({s.chain_name(c)})' for c in s.chain_ids())}."],
        )
    return chain_id


def contract_address(s: Stack, contract: str, chain_id: int) -> str:
    """The contract's address on chain_id, refusing chains where the address has no code."""
    check_chain(s, chain_id)
    addr = s.address(contract, chain_id)
    if addr:
        return addr
    with_code = s.chains_with_code(contract)
    listed = s.listed_address(contract, chain_id)
    why = (
        f"{contract} is listed at {listed} on {s.chain_name(chain_id)} ({chain_id}) but no code was found there"
        if listed
        else f"{contract} is not deployed on {s.chain_name(chain_id)} ({chain_id})"
    )
    check = s.chain_check(chain_id)
    raise InvalidInput(
        f"{why} (stack {s.id}{', checked at block ' + str(check['checked_at_block']) if check.get('checked_at_block') else ''}).",
        next_steps=[
            "Chains where it has code: " + (", ".join(f"{c} ({s.chain_name(c)})" for c in with_code) or "none") + "."
        ],
    )


# ---------------------------------------------------------------------------
# Shell
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Raw:
    """A shell token emitted verbatim (already quoted by the caller)."""

    text: str


def command(parts: Sequence[str | Raw]) -> str:
    """Join a command for a POSIX shell. `$VAR` tokens are double-quoted so they still expand."""
    out: list[str] = []
    for part in parts:
        if isinstance(part, Raw):
            out.append(part.text)
        elif is_placeholder(part):
            out.append(f'"{part}"')
        else:
            out.append(shlex.quote(part))
    return " ".join(out)


def json_word(payload: Any) -> Raw:
    """Compact JSON as one single-quoted shell word.

    A string value that is exactly `$VAR` (a whole JSON string token, not part of a longer string) is re-opened so
    the shell expands it; everything else stays literal.
    """
    text = json.dumps(payload, separators=(",", ":"))
    quoted = "'" + text.replace("'", "'\\''") + "'"
    return Raw(re.sub(r'(?<=[:\[,])"(\$[A-Za-z_][A-Za-z0-9_]*)"(?=[,\]}])', lambda m: "\"'\"" + m.group(1) + "\"'\"", quoted))


_SAFE_ARRAY_ITEM = re.compile(r"^(?:0x[0-9a-fA-F]+|[0-9]+|true|false)$")


def array_word(items: Sequence[str]) -> str | Raw:
    """A cast array argument `[a,b]`. Items must be validated literals (hex, decimal, true/false) or exact $VAR
    placeholders; the word is double-quoted only when it holds placeholders, so they expand and nothing else can."""
    for item in items:
        if not (_SAFE_ARRAY_ITEM.match(item) or is_placeholder(item)):
            raise InvalidInput(f"array item {item!r} is not a validated value")
    text = "[" + ",".join(items) + "]"
    if any(is_placeholder(item) for item in items):
        return Raw(f'"{text}"')
    return text


def dq(value: str) -> Raw:
    """Double-quote a value that is already validated to hold no shell metacharacters except exact $VAR parts."""
    if any(ch in value for ch in '"`\\') or "$(" in value:
        raise InvalidInput(f"refusing to quote {value!r}")
    return Raw(f'"{value}"')


def jsonrpc_curl(url: str, method: str, params: dict[str, Any]) -> str:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return command(["curl", "-s", "-X", "POST", url, "-H", "Content-Type: application/json", "-d", json_word(body)])


# ---------------------------------------------------------------------------
# Devnet / signer context
# ---------------------------------------------------------------------------

Network = Literal["devnet", "live"]


@dataclass
class ChainContext:
    network: Network
    chain_id: int
    rpc: str
    sender: str
    signer: list[str | Raw]
    placeholders: dict[str, str]
    notes: list[str]


def chain_context(s: Stack, chain_id: int | None, rpc_url: str | None, sender: str | None, field: str = "sender") -> ChainContext:
    """RPC, signer flags and notes for a cast command on the devnet or a live chain."""
    devnet = s.manifest.devnet
    cid = devnet.chain_id if chain_id is None else chain_id
    rpc_url = check_url(rpc_url, "rpc_url")
    sender = check_address(sender, field)
    if cid == devnet.chain_id:
        default = s.account("default_sender")
        who = sender or default.address
        notes = [devnet.signing_note]
        for role in ("node_signer", "prt_signer"):
            acct = devnet.accounts.get(role)
            if acct and who.lower() == acct.address.lower():
                notes.append(f"WARNING: {who} is devnet account {acct.index}, {acct.role}. Use account {default.index} ({default.address}) instead.")
        return ChainContext(
            "devnet",
            cid,
            rpc_url or s.devnet_url(devnet.chain_url) or "$RPC_URL",
            who,
            ["--unlocked", "--from", who],
            {},
            notes,
        )
    check_chain(s, cid)
    who = sender or "$SENDER_ADDRESS"
    placeholders = {
        "KEYSTORE_ACCOUNT": "Name of a cast keystore account (`cast wallet import <name> --interactive`); never paste a private key.",
    }
    if not rpc_url:
        placeholders["RPC_URL"] = f"An RPC endpoint for {s.chain_name(cid)} (chain id {cid})."
    if who == "$SENDER_ADDRESS":
        placeholders["SENDER_ADDRESS"] = "The address of KEYSTORE_ACCOUNT (`cast wallet address --account $KEYSTORE_ACCOUNT`)."
    return ChainContext(
        "live",
        cid,
        rpc_url or "$RPC_URL",
        who,
        ["--account", "$KEYSTORE_ACCOUNT"],
        placeholders,
        [
            f"Live chain {s.chain_name(cid)} ({cid}): transactions cost real gas (or testnet gas). Check the chain id of your RPC with `cast chain-id --rpc-url <rpc>`.",
        ],
    )


def app_ref(application: str | None, placeholder: str = "$APP_ADDRESS") -> tuple[str, dict[str, str]]:
    app = check_address(application, "application_address")
    if app:
        return app, {}
    return placeholder, {placeholder[1:]: "The application contract address (printed by `cartesi run` / `cartesi address-book` on the devnet)."}


def fund_step(
    s: Stack,
    token_name: str,
    kind: str,
    to: str,
    rpc: str,
    *,
    amount: str | None = None,
    token_id: str | None = None,
    token_ids: list[str] | None = None,
    amounts: list[str] | None = None,
) -> Step | None:
    """Devnet test-token funding step built from the funding function's ABI, or None when it cannot be built.

    Current devnets have an open `mint`; CLI 1.5 devnets need the owner (account 0) to transfer or mint.
    """
    tt = s.manifest.devnet.test_tokens.get(token_name)
    if not tt:
        return None
    sig = (tt.mint_batch if kind == "erc1155_batch" else None) or tt.mint or tt.setup
    if not sig:
        return None
    fn = s.function(tt.deployment, sig)
    scalars = {"erc20": [amount], "erc721": [token_id], "erc1155_single": [token_id, amount]}.get(kind, [])
    arrays = {"erc1155_single": [[token_id], [amount]], "erc1155_batch": [token_ids, amounts]}.get(kind, [])
    args: list[str | Raw] = []
    for p in fn["inputs"][1:]:  # the first input is the recipient
        t = p["type"]
        if t.startswith("uint") and not t.endswith("]"):
            if not scalars or scalars[0] is None:
                return None
            v = scalars.pop(0)
            if v is None or is_placeholder(v):
                return None
            args.append(v)
        elif t.endswith("[]"):
            if not arrays or not arrays[0] or any(x is None or is_placeholder(x) for x in arrays[0]):
                return None
            args.append(array_word(arrays.pop(0)))  # type: ignore[arg-type]
        elif t == "string":
            args.append("")
        elif t == "bytes":
            args.append("0x")
        else:
            return None
    signer = s.account(tt.setup_from).address if tt.setup_from else to
    who = f"devnet account {s.account(tt.setup_from).index} (the token owner)" if tt.setup_from else "the depositor (open mint)"
    unique = " Token ids are unique: minting an id that already exists reverts with ERC721InvalidSender(0x0), so pick an unused id." if kind == "erc721" else ""
    return Step(
        title=f"Fund the depositor with {token_name} from {who}",
        command=command(["cast", "send", s.devnet_address(token_name), sig, to, *args, "--unlocked", "--from", signer, "--rpc-url", rpc]),
        expect="status 1 (success)." + unique,
    )


def token_name_for(s: Stack, address: str | None) -> str | None:
    """The devnet test-token name for an address, if it is one."""
    if not address or is_placeholder(address):
        return None
    for name in s.manifest.devnet.test_tokens:
        try:
            if s.devnet_address(name).lower() == address.lower():
                return name
        except StackError:
            continue
    return None
