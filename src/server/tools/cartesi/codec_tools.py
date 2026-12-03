"""Deterministic encoders and decoders: encode_input and decode_payload (layouts and ABIs from the stack)."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.server.tools._envelope import READ_ONLY
from src.server.tools.cartesi._common import (
    InvalidInput,
    PreparedPlan,
    Step,
    Support,
    base_plan,
    check_address,
    command,
    guarded,
    resolve_stack,
)
from src.server.tools.cartesi.contract_tools import max_payload_bytes
from src.stacks import abi as abi_mod
from src.stacks.registry import Stack

# A JSON value for one ABI parameter: scalars, or (nested) lists for arrays and tuples. Typed, not Any, so every
# client sees a concrete schema.
AbiScalar = str | int | bool
AbiValue = AbiScalar | list[AbiScalar | list[AbiScalar | list[AbiScalar]]]

# Types the Cartesi CLI's `--encoding abi|abi-packed` can parse (it splits the input on commas).
_CLI_ABI_TYPES = re.compile(r"^(?:string|bool|bytes|address|u?int(?:8|16|32|64|128|256)?)$")


def _strip_names(types: str) -> str:
    """`address to, uint256 amount` -> `address,uint256` (top-level names only)."""
    parts, depth, cur = [], 0, ""
    for ch in types:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    out = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if not p.startswith("(") and " " in p:
            p = p.split()[0]
        elif p.startswith("(") and not p.endswith((")", "]")):
            p = p.rsplit(" ", 1)[0]
        out.append(p)
    return ",".join(out)


def _cast_arg(t: str, v: Any) -> str:
    """Render a value the way `cast` parses it: arrays [a,b], tuples (a,b), booleans true/false."""
    t = abi_mod.normalize_type(t)
    if t.endswith("]"):
        base = t[: t.rindex("[")]
        return "[" + ",".join(_cast_arg(base, x) for x in v) + "]"
    if t.startswith("("):
        comps = abi_mod.split_types(t[1:-1])
        return "(" + ",".join(_cast_arg(c, x) for c, x in zip(comps, v, strict=True)) + ")"
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def _positional(args: list[str]) -> list[str]:
    """End option parsing before a positional value that starts with '-' (commander, oclif and cast all accept --)."""
    return ["--", *args] if any(a.startswith("-") for a in args) else args


def _printable(b: bytes) -> str | None:
    try:
        text = b.decode()
    except UnicodeDecodeError:
        return None
    return text if text and all(c.isprintable() or c in "\n\r\t" for c in text) else None


async def encode_input(
    encoding: Literal["hex", "string", "abi", "abi-packed"],
    value: str = "",
    values: list[AbiValue] | None = None,
    abi_types: str | None = None,
    function_signature: str | None = None,
    stack: str | None = None,
) -> PreparedPlan:
    """Encode an input payload exactly like `cartesi send --encoding ...` and report its size against the InputBox limit.

    hex: value is 0x-hex. string: value is UTF-8 text. abi / abi-packed: abi_types such as "address,uint256" (names
    allowed: "address to, uint256 amount") and values as a JSON list (["0x...", "100"]). function_signature
    (abi only, e.g. "transfer(address,uint256)") prepends the 4-byte selector, giving calldata.
    """
    s = resolve_stack(stack)
    cli_cmd: list[str] | None = None
    cast_cmd: list[str] | None = None
    notes: list[str] = []
    if encoding == "hex":
        if not re.fullmatch(r"0x(?:[0-9a-fA-F]{2})*", value):
            raise InvalidInput("hex encoding needs value as 0x-hex with an even number of digits.")
        payload = bytes.fromhex(value[2:])
        cli_cmd = ["cartesi", "send", "--encoding", "hex", value]
    elif encoding == "string":
        payload = value.encode()
        cli_cmd = ["cartesi", "send", "--encoding", "string", *_positional([value])]
        cast_cmd = ["cast", "from-utf8", *_positional([value])]
    else:
        name = ""
        if function_signature:
            if encoding != "abi":
                raise InvalidInput("function_signature works with abi encoding only.")
            name, _, rest = function_signature.strip().partition("(")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or not rest.endswith(")"):
                raise InvalidInput(f"function_signature must look like name(type,...); got {function_signature!r}.")
            types = _strip_names(rest[:-1])
        else:
            if not abi_types:
                raise InvalidInput(f"{encoding} encoding needs abi_types (e.g. 'address,uint256') and values.")
            types = _strip_names(abi_types)
        vals = list(values or [])
        try:
            type_list = abi_mod.split_types(types)
            if function_signature:
                sig = f"{name}({','.join(type_list)})"
                payload = abi_mod.encode_call(sig, vals)
                cast_cmd = ["cast", "calldata", sig, *_positional([_cast_arg(t, v) for t, v in zip(type_list, vals, strict=True)])]
            elif encoding == "abi":
                payload = abi_mod.encode(type_list, vals)
                cast_cmd = ["cast", "abi-encode", f"f({','.join(type_list)})", *_positional([_cast_arg(t, v) for t, v in zip(type_list, vals, strict=True)])]
            else:
                payload = abi_mod.encode_packed(type_list, vals)
        except abi_mod.AbiError as exc:
            raise InvalidInput(str(exc)) from exc
        cli_ok = (
            not function_signature
            and all(_CLI_ABI_TYPES.match(t) for t in type_list)
            and all(not isinstance(v, (list, dict)) and "," not in str(v) for v in vals)
        )
        if cli_ok:
            joined = ",".join(str(v).lower() if isinstance(v, bool) else str(v) for v in vals)
            cli_cmd = ["cartesi", "send", "--encoding", encoding, "--abi-params", ",".join(type_list), *_positional([joined])]
        else:
            notes.append(
                "The Cartesi CLI's --encoding abi/abi-packed splits the input on commas and accepts only string, bool, bytes, "
                "address and (u)int types, so this payload is sent as hex instead."
            )
            cli_cmd = ["cartesi", "send", "--encoding", "hex", "0x" + payload.hex()]
    size = len(payload)
    cap = max_payload_bytes(s)
    plan = base_plan(s, f"{encoding} payload of {size} bytes.", notes=notes)
    if cap is not None and size > cap:
        plan.warnings.append(f"{size} bytes is over the InputBox limit for payloads on {s.id} ({cap} bytes): addInput would revert.")
    cli_word = command(cli_cmd)
    if s.is_legacy:
        # CLI 1.5: `cartesi send generic --input <hex> --input-encoding hex`, with the flags it would otherwise prompt for
        from src.server.tools.cartesi.cli_tools import _legacy_send_extras, build_invocation, normalize_command

        path, spec = normalize_command(s, "send generic")
        argv, used = build_invocation(s, path, spec, [], {"--input": "0x" + payload.hex(), "--input-encoding": "hex"})
        _legacy_send_extras(s, path, argv, used, plan)
        cli_word = command(argv)
    plan.steps.append(Step(title="Send it on the devnet", command=cli_word, expect="The input is added; check it with prepare_cartesi_command or build_jsonrpc_request."))
    if cast_cmd:
        plan.verify.append(Step(title="Cross-check the encoding with cast", command=command(cast_cmd), expect="0x" + payload.hex()))
    plan.data = {"payload": "0x" + payload.hex(), "bytes": size, "max_payload_bytes": cap, "encoding": encoding, "text": _printable(payload) if encoding != "string" else value}
    return plan


# ---------------------------------------------------------------------------
# decode_payload
# ---------------------------------------------------------------------------

Kind = Literal[
    "auto",
    "ether",
    "erc20",
    "erc721",
    "erc1155_single",
    "erc1155_batch",
    "dapp_address",
    "voucher",
    "notice",
    "delegate_call_voucher",
    "evm_advance",
    "abi",
]
_OUTPUT_KINDS = {"voucher": "Voucher", "notice": "Notice", "delegate_call_voucher": "DelegateCallVoucher"}
_PACKED_SIZE = {"address": 20, "uint256": 32, "bool": 1}


class DecodedPayload(BaseModel):
    stack: str
    support: Support
    kind: str
    fields: dict[str, Any]
    inner: dict[str, Any] | None = Field(default=None, description="Decoded nested payload (e.g. a deposit inside an EvmAdvance input).")
    notes: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _selector_index(s: Stack) -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for name in s.abi_names():
        for item in s.abi(name):
            if item.get("type") == "function":
                index.setdefault(abi_mod.selector_of(item), [])
                sig = abi_mod.signature(item)
                if sig not in index[abi_mod.selector_of(item)]:
                    index[abi_mod.selector_of(item)].append(sig)
    return index


def _decode_layout(s: Stack, kind: str, data: bytes) -> dict[str, Any]:
    layout = s.manifest.contracts.payload_layouts.get(kind)
    if layout is None:
        raise InvalidInput(f"{kind} payloads do not exist on {s.id}.")
    out: dict[str, Any] = {}
    pos = 0
    for f in layout.packed:
        size = _PACKED_SIZE.get(f.type)
        if size is None:
            raise InvalidInput(f"unsupported packed type {f.type}")  # pragma: no cover - manifest verified at load
        chunk = data[pos : pos + size]
        if len(chunk) != size:
            raise InvalidInput(f"payload is too short for a {kind} deposit: {f.name} needs {size} bytes at offset {pos}, payload has {len(data)}.")
        if f.type == "address":
            out[f.name] = abi_mod.checksum_address(chunk)
        elif f.type == "bool":
            out[f.name] = bool(chunk[0])
        else:
            out[f.name] = str(int.from_bytes(chunk, "big"))
        pos += size
    rest = data[pos:]
    if layout.rest == "raw":
        out[layout.rest_name or "rest"] = "0x" + rest.hex()
    elif layout.rest == "abi":
        try:
            decoded = abi_mod.decode([f.type for f in layout.rest_types], rest)
        except abi_mod.AbiError as exc:
            raise InvalidInput(f"the ABI-encoded tail of the {kind} payload does not decode: {exc}") from exc
        for f, v in zip(layout.rest_types, decoded, strict=True):
            out[f.name] = v
    elif rest:
        raise InvalidInput(f"{kind} payload has {len(rest)} unexpected trailing bytes.")
    return out


def _portal_kind(s: Stack, sender: str, chain_id: int) -> str | None:
    for kind, layout in s.manifest.contracts.payload_layouts.items():
        if layout.portal:
            addr = s.address(layout.portal, chain_id) or s.listed_address(layout.portal, chain_id)
            if addr and addr.lower() == sender.lower():
                return kind
    return None


async def decode_payload(
    payload: str,
    kind: Kind = "auto",
    msg_sender: str | None = None,
    chain_id: int | None = None,
    abi_types: str | None = None,
    stack: str | None = None,
) -> DecodedPayload:
    """Decode a Cartesi payload: portal deposits (Ether, ERC-20, ERC-721, ERC-1155 single/batch), outputs
    (Voucher, Notice, DelegateCallVoucher), a full EvmAdvance input, or any ABI tuple (kind "abi" + abi_types).

    kind "auto" uses msg_sender (the portal address that sent the input) or the payload's 4-byte selector.
    chain_id selects which chain's portal addresses identify deposits (default: the devnet).
    """
    try:
        return _decode_payload(payload, kind, msg_sender, chain_id, abi_types, stack)
    except abi_mod.AbiError as exc:
        raise InvalidInput(f"the payload does not decode as {kind}: {exc}") from exc


def _decode_payload(payload: str, kind: str, msg_sender: str | None, chain_id: int | None, abi_types: str | None, stack: str | None) -> DecodedPayload:
    s = resolve_stack(stack)
    if not re.fullmatch(r"0x(?:[0-9a-fA-F]{2})*", payload or ""):
        raise InvalidInput("payload must be 0x-hex with an even number of digits.")
    if len(payload) > 2 + 2 * 2_097_152:
        raise InvalidInput("payload is larger than 2 MiB.")
    data = bytes.fromhex(payload[2:])
    cid = chain_id if chain_id is not None else s.manifest.devnet.chain_id
    sender = check_address(msg_sender, "msg_sender", allow_placeholder=False)
    notes: list[str] = []
    m = s.manifest
    outputs_abi = m.contracts.outputs_contract
    selector = "0x" + data[:4].hex() if len(data) >= 4 else ""

    if kind == "auto":
        if sender:
            found = _portal_kind(s, sender, cid)
            if found:
                kind = found  # type: ignore[assignment]
                notes.append(f"msg_sender {sender} is the {m.contracts.payload_layouts[found].portal} on chain {cid}.")
            else:
                raise InvalidInput(
                    f"{sender} is not a portal of {s.id} on chain {cid}: the payload is the application's own format (or pass chain_id).",
                    next_steps=["Use kind='abi' with abi_types if the application ABI-encodes its inputs."],
                )
        elif outputs_abi and selector:
            for k, enc in _OUTPUT_KINDS.items():
                if s.selector(outputs_abi, enc) == selector:
                    kind = k  # type: ignore[assignment]
            if kind == "auto" and "Inputs" in s.abi_names() and s.selector("Inputs", "EvmAdvance") == selector:
                kind = "evm_advance"
        if kind == "auto":
            raise InvalidInput("Could not tell the payload kind: pass msg_sender (for deposits) or kind.", next_steps=[f"Kinds: {', '.join(k for k in Kind.__args__ if k != 'auto')}."])  # type: ignore[attr-defined]

    inner: dict[str, Any] | None = None
    if kind in _OUTPUT_KINDS:
        if not outputs_abi:
            raise InvalidInput(f"{s.id} outputs are not ABI-encoded like this; read vouchers and notices from GraphQL (destination and payload come separately).")
        fn = s.function(outputs_abi, _OUTPUT_KINDS[kind])
        if selector != abi_mod.selector_of(fn):
            raise InvalidInput(f"payload does not start with the {_OUTPUT_KINDS[kind]} selector {abi_mod.selector_of(fn)} (got {selector or 'nothing'}).")
        try:
            values = abi_mod.decode([abi_mod.canonical_type(p) for p in fn["inputs"]], data[4:])
        except abi_mod.AbiError as exc:
            raise InvalidInput(f"{_OUTPUT_KINDS[kind]} does not decode: {exc}") from exc
        fields = {p["name"] or f"arg{i}": v for i, (p, v) in enumerate(zip(fn["inputs"], values, strict=True))}
        call = fields.get("payload")
        if kind != "notice" and isinstance(call, str) and len(call) >= 10:
            matches = _selector_index(s).get(call[:10], [])
            inner = {"selector": call[:10], "known_functions": matches}
            if not matches:
                notes.append("The voucher's call selector matches no ABI of this stack (`cast 4byte <selector>` can look it up).")
        elif kind != "notice" and call == "0x":
            notes.append("Empty payload: a plain Ether transfer of `value` to the destination.")
        if kind == "notice" and isinstance(call, str):
            text = _printable(bytes.fromhex(call[2:]))
            if text:
                fields["payload_text"] = text
    elif kind == "evm_advance":
        if "Inputs" not in s.abi_names():
            raise InvalidInput(f"{s.id} inputs are not wrapped in EvmAdvance.")
        fn = s.function("Inputs", "EvmAdvance")
        if selector != abi_mod.selector_of(fn):
            raise InvalidInput(f"payload does not start with the EvmAdvance selector {abi_mod.selector_of(fn)}.")
        values = abi_mod.decode([abi_mod.canonical_type(p) for p in fn["inputs"]], data[4:])
        fields = {p["name"]: v for p, v in zip(fn["inputs"], values, strict=True)}
        msg = fields.get("msgSender")
        chain = int(fields.get("chainId", cid))
        if isinstance(msg, str) and str(chain) in s.deployments:
            portal = _portal_kind(s, msg, chain)
            if portal:
                inner = {"kind": portal, "fields": _decode_layout(s, portal, bytes.fromhex(fields["payload"][2:]))}
        if inner is None and isinstance(fields.get("payload"), str):
            text = _printable(bytes.fromhex(fields["payload"][2:]))
            if text:
                fields["payload_text"] = text
    elif kind == "abi":
        if not abi_types:
            raise InvalidInput("kind 'abi' needs abi_types, e.g. 'address,uint256'.")
        try:
            types = abi_mod.split_types(_strip_names(abi_types))
            values = abi_mod.decode(types, data)
        except abi_mod.AbiError as exc:
            raise InvalidInput(str(exc)) from exc
        fields = {f"{i}:{t}": v for i, (t, v) in enumerate(zip(types, values, strict=True))}
    else:
        fields = _decode_layout(s, kind, data)
        notes.extend(m.contracts.payload_notes)
    return DecodedPayload(stack=s.id, support=s.status, kind=kind, fields=fields, inner=inner, notes=notes)


def register(server) -> None:
    server.add_tool(guarded(encode_input), name="encode_input", annotations=READ_ONLY)
    server.add_tool(guarded(decode_payload), name="decode_payload", annotations=READ_ONLY)
