"""Solidity ABI helpers: canonical signatures from ABI JSON, and a small encoder/decoder.

Signatures are always derived from the upstream ABI, so a renamed or re-typed function cannot ship
with a stale signature. The codec covers the types Cartesi inputs and outputs use: uintN, intN,
address, bool, bytesN, bytes, string, fixed and dynamic arrays, and tuples.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from src.stacks.keccak import keccak256

WORD = 32
MAX_FIXED_ARRAY = 4096  # largest T[k] accepted
MAX_DEPTH = 8  # nesting of arrays/tuples
MAX_DECODED_ITEMS = 100_000  # values produced by one decode() call


class AbiError(ValueError):
    """A type string or a value does not fit the ABI."""


# ---------------------------------------------------------------------------
# Signatures from ABI JSON
# ---------------------------------------------------------------------------


def canonical_type(param: dict) -> str:
    """ABI param JSON -> canonical type, expanding tuples: `(uint64,bytes32[])[]`."""
    t = param["type"]
    if t.startswith("tuple"):
        inner = ",".join(canonical_type(c) for c in param.get("components", []))
        return f"({inner}){t[len('tuple'):]}"
    return t


def signature(item: dict) -> str:
    """`{"type":"function","name":"addInput","inputs":[...]}` -> `addInput(address,bytes)`."""
    return f"{item['name']}({','.join(canonical_type(p) for p in item.get('inputs', []))})"


def output_types(item: dict) -> str:
    return ",".join(canonical_type(p) for p in item.get("outputs", []))


def selector_of(item: dict) -> str:
    return "0x" + keccak256(signature(item).encode()).hex()[:8]


def topic_of(item: dict) -> str:
    return "0x" + keccak256(signature(item).encode()).hex()


def human_signature(item: dict) -> str:
    """Signature with parameter names, for display: `addInput(address appContract, bytes payload)`."""

    def one(p: dict) -> str:
        name = p.get("name") or ""
        return f"{canonical_type(p)} {name}".strip()

    return f"{item['name']}({', '.join(one(p) for p in item.get('inputs', []))})"


# ---------------------------------------------------------------------------
# Type parsing
# ---------------------------------------------------------------------------

_ARRAY_SUFFIX = re.compile(r"^(.*)\[(\d*)\]$")
_UINT = re.compile(r"^(u?)int(\d*)$")
_BYTES_N = re.compile(r"^bytes(\d+)$")


def split_types(types: str) -> list[str]:
    """`address,(uint64,bytes32[]),bytes` -> ["address", "(uint64,bytes32[])", "bytes"]."""
    types = types.strip()
    if not types:
        return []
    out, depth, cur = [], 0, []
    for ch in types:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise AbiError(f"unbalanced parentheses in {types!r}")
        if ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if depth:
        raise AbiError(f"unbalanced parentheses in {types!r}")
    out.append("".join(cur).strip())
    if any(not t for t in out):
        raise AbiError(f"empty type in {types!r}")
    return [normalize_type(t) for t in out]


def normalize_type(t: str, _depth: int = 0) -> str:
    if _depth > MAX_DEPTH:
        raise AbiError(f"type nests deeper than {MAX_DEPTH} levels")
    t = t.strip()
    if t.startswith("tuple("):
        t = t[len("tuple") :]
    m = _ARRAY_SUFFIX.match(t)
    if m:
        if m.group(2) and int(m.group(2)) > MAX_FIXED_ARRAY:
            raise AbiError(f"fixed array {t!r} is larger than {MAX_FIXED_ARRAY} items")
        return f"{normalize_type(m.group(1), _depth + 1)}[{m.group(2)}]"
    if t.startswith("("):
        if not t.endswith(")"):
            raise AbiError(f"bad tuple type {t!r}")
        return "(" + ",".join(normalize_type(c, _depth + 1) for c in split_types(t[1:-1])) + ")"
    if t in ("uint", "int"):
        return t + "256"
    m = _UINT.match(t)
    if m:
        bits = int(m.group(2))
        if bits % 8 or not 8 <= bits <= 256:
            raise AbiError(f"bad integer type {t!r}")
        return t
    m = _BYTES_N.match(t)
    if m:
        if not 1 <= int(m.group(1)) <= 32:
            raise AbiError(f"bad fixed bytes type {t!r}")
        return t
    if t in ("address", "bool", "bytes", "string"):
        return t
    raise AbiError(f"unsupported ABI type {t!r}")


def _array_parts(t: str) -> tuple[str, int | None] | None:
    m = _ARRAY_SUFFIX.match(t)
    if not m:
        return None
    return m.group(1), (int(m.group(2)) if m.group(2) else None)


def is_dynamic(t: str) -> bool:
    if t in ("bytes", "string"):
        return True
    arr = _array_parts(t)
    if arr:
        base, n = arr
        return n is None or is_dynamic(base)
    if t.startswith("("):
        return any(is_dynamic(c) for c in split_types(t[1:-1]))
    return False


def _static_size(t: str) -> int:
    arr = _array_parts(t)
    if arr:
        base, n = arr
        assert n is not None
        return n * _static_size(base)
    if t.startswith("("):
        return sum(_static_size(c) for c in split_types(t[1:-1]))
    return WORD


# ---------------------------------------------------------------------------
# Value coercion
# ---------------------------------------------------------------------------


def _to_int(v: Any, t: str) -> int:
    if isinstance(v, bool):
        raise AbiError(f"{t}: expected an integer, got a boolean")
    if isinstance(v, int):
        n = v
    elif isinstance(v, str):
        s = v.strip()
        if not re.fullmatch(r"-?(?:0x[0-9a-fA-F]+|[0-9]+)", s):  # no underscores, signs or unicode digits
            raise AbiError(f"{t}: {v!r} is not an integer (decimal digits or 0x-hex)")
        n = int(s, 16) if s.lower().startswith(("0x", "-0x")) else int(s, 10)
    else:
        raise AbiError(f"{t}: expected an integer, got {type(v).__name__}")
    m = _UINT.match(t)
    assert m
    bits = int(m.group(2))
    if m.group(1) == "u":
        if not 0 <= n < 1 << bits:
            raise AbiError(f"{t}: {n} is out of range")
    elif not -(1 << (bits - 1)) <= n < 1 << (bits - 1):
        raise AbiError(f"{t}: {n} is out of range")
    return n


def _to_bytes(v: Any, t: str) -> bytes:
    if isinstance(v, (bytes, bytearray)):
        return bytes(v)
    if not isinstance(v, str) or not v.startswith("0x"):
        raise AbiError(f"{t}: expected 0x-prefixed hex, got {v!r}")
    body = v[2:]
    if len(body) % 2:
        raise AbiError(f"{t}: odd number of hex digits in {v!r}")
    try:
        return bytes.fromhex(body)
    except ValueError as exc:
        raise AbiError(f"{t}: {v!r} is not hex") from exc


def _to_address(v: Any) -> bytes:
    b = _to_bytes(v, "address")
    if len(b) != 20:
        raise AbiError(f"address: {v!r} is not 20 bytes")
    return b


def _to_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if v in ("true", "false"):
        return v == "true"
    if v in (0, 1):
        return bool(v)
    raise AbiError(f"bool: expected true or false, got {v!r}")


def checksum_address(raw: bytes | str) -> str:
    hex_addr = raw.hex() if isinstance(raw, (bytes, bytearray)) else raw.lower().removeprefix("0x")
    digest = keccak256(hex_addr.encode()).hex()
    return "0x" + "".join(c.upper() if c.isalpha() and int(digest[i], 16) >= 8 else c for i, c in enumerate(hex_addr))


# ---------------------------------------------------------------------------
# Standard encoding
# ---------------------------------------------------------------------------


def _pad_right(b: bytes) -> bytes:
    return b + b"\x00" * (-len(b) % WORD)


def _encode_one(t: str, v: Any) -> bytes:
    arr = _array_parts(t)
    if arr:
        base, n = arr
        if not isinstance(v, (list, tuple)):
            raise AbiError(f"{t}: expected a list, got {type(v).__name__}")
        if n is not None and len(v) != n:
            raise AbiError(f"{t}: expected {n} items, got {len(v)}")
        body = encode([base] * len(v), list(v))
        return body if n is not None else len(v).to_bytes(WORD, "big") + body
    if t.startswith("("):
        comps = split_types(t[1:-1])
        if not isinstance(v, (list, tuple)) or len(v) != len(comps):
            raise AbiError(f"{t}: expected a list of {len(comps)} values")
        return encode(comps, list(v))
    if t == "address":
        return b"\x00" * 12 + _to_address(v)
    if t == "bool":
        return (1 if _to_bool(v) else 0).to_bytes(WORD, "big")
    if t in ("bytes", "string"):
        b = v.encode() if t == "string" and isinstance(v, str) else _to_bytes(v, t)
        return len(b).to_bytes(WORD, "big") + _pad_right(b)
    m = _BYTES_N.match(t)
    if m:
        b = _to_bytes(v, t)
        if len(b) != int(m.group(1)):
            raise AbiError(f"{t}: expected {m.group(1)} bytes, got {len(b)}")
        return _pad_right(b)
    n = _to_int(v, t)
    return n.to_bytes(WORD, "big", signed=t.startswith("int"))


def encode(types: Sequence[str] | str, values: Sequence[Any]) -> bytes:
    """abi.encode(...)."""
    ts = split_types(types) if isinstance(types, str) else [normalize_type(t) for t in types]
    if len(ts) != len(values):
        raise AbiError(f"expected {len(ts)} values, got {len(values)}")
    heads, tails = [], []
    head_size = sum(WORD if is_dynamic(t) else _static_size(t) for t in ts)
    offset = head_size
    for t, v in zip(ts, values, strict=True):
        enc = _encode_one(t, v)
        if is_dynamic(t):
            heads.append(offset.to_bytes(WORD, "big"))
            tails.append(enc)
            offset += len(enc)
        else:
            heads.append(enc)
    return b"".join(heads) + b"".join(tails)


def encode_call(sig: str, values: Sequence[Any]) -> bytes:
    """Selector + abi.encode(args) for `name(types)`."""
    name, _, rest = sig.partition("(")
    if not name or not rest.endswith(")"):
        raise AbiError(f"bad function signature {sig!r}")
    types = split_types(rest[:-1])
    canonical = f"{name}({','.join(types)})"
    return keccak256(canonical.encode())[:4] + encode(types, values)


# ---------------------------------------------------------------------------
# Packed encoding (abi.encodePacked)
# ---------------------------------------------------------------------------


def _packed_one(t: str, v: Any, in_array: bool) -> bytes:
    arr = _array_parts(t)
    if arr:
        base, n = arr
        if base.startswith("(") or is_dynamic(base):
            raise AbiError(f"{t}: packed encoding of nested dynamic arrays or tuples is not supported")
        if not isinstance(v, (list, tuple)) or (n is not None and len(v) != n):
            raise AbiError(f"{t}: expected a list" + (f" of {n} items" if n is not None else ""))
        return b"".join(_packed_one(base, x, True) for x in v)
    if t.startswith("("):
        raise AbiError("packed encoding of tuples is not supported")
    if in_array:
        return _encode_one(t, v)  # array elements are padded to 32 bytes
    if t == "address":
        return _to_address(v)
    if t == "bool":
        return b"\x01" if _to_bool(v) else b"\x00"
    if t == "string":
        return v.encode() if isinstance(v, str) else _to_bytes(v, t)
    if t == "bytes":
        return _to_bytes(v, t)
    m = _BYTES_N.match(t)
    if m:
        b = _to_bytes(v, t)
        if len(b) != int(m.group(1)):
            raise AbiError(f"{t}: expected {m.group(1)} bytes, got {len(b)}")
        return b
    bits = int(_UINT.match(t).group(2))  # type: ignore[union-attr]
    return _to_int(v, t).to_bytes(bits // 8, "big", signed=t.startswith("int"))


def encode_packed(types: Sequence[str] | str, values: Sequence[Any]) -> bytes:
    ts = split_types(types) if isinstance(types, str) else [normalize_type(t) for t in types]
    if len(ts) != len(values):
        raise AbiError(f"expected {len(ts)} values, got {len(values)}")
    return b"".join(_packed_one(t, v, False) for t, v in zip(ts, values, strict=True))


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------


def _word(data: bytes, pos: int) -> bytes:
    if pos < 0 or pos + WORD > len(data):
        raise AbiError(f"data too short: need 32 bytes at offset {pos}, have {len(data)}")
    return data[pos : pos + WORD]


def _uint_at(data: bytes, pos: int, limit: int | None = None) -> int:
    n = int.from_bytes(_word(data, pos), "big")
    if limit is not None and n > limit:
        raise AbiError(f"offset or length {n} at {pos} is past the end of the data ({limit} bytes)")
    return n


class _Budget:
    def __init__(self) -> None:
        self.left = MAX_DECODED_ITEMS

    def take(self, n: int) -> None:
        self.left -= n
        if self.left < 0:
            raise AbiError(f"the data decodes to more than {MAX_DECODED_ITEMS} values")


def _min_size(t: str) -> int:
    """Smallest encoding of one value of type t inside its parent's head."""
    return WORD if is_dynamic(t) else _static_size(t)


def _decode_one(t: str, data: bytes, pos: int, budget: _Budget) -> Any:
    """Decode type t whose encoding starts at data[pos:]."""
    budget.take(1)
    arr = _array_parts(t)
    if arr:
        base, n = arr
        if n is None:
            n = _uint_at(data, pos, len(data))
            pos += WORD
        if n * _min_size(base) > max(len(data) - pos, 0):
            raise AbiError(f"array of {n} items does not fit in the remaining {max(len(data) - pos, 0)} bytes")
        return _decode_seq([base] * n, data[pos:], budget)
    if t.startswith("("):
        return _decode_seq(split_types(t[1:-1]), data[pos:], budget)
    w = _word(data, pos)
    if t == "address":
        if any(w[:12]):
            raise AbiError("address word has non-zero high bytes")
        return checksum_address(w[12:])
    if t == "bool":
        n = int.from_bytes(w, "big")
        if n > 1:
            raise AbiError("bool word is not 0 or 1")
        return bool(n)
    if t in ("bytes", "string"):
        length = _uint_at(data, pos, len(data))
        start = pos + WORD
        if start + length > len(data):
            raise AbiError(f"{t} of length {length} runs past the end of the data")
        raw = data[start : start + length]
        if t == "string":
            try:
                return raw.decode()
            except UnicodeDecodeError:
                return "0x" + raw.hex()
        return "0x" + raw.hex()
    m = _BYTES_N.match(t)
    if m:
        return "0x" + w[: int(m.group(1))].hex()
    signed = t.startswith("int")
    n = int.from_bytes(w, "big", signed=signed)
    return str(n)


def _decode_seq(ts: list[str], data: bytes, budget: _Budget) -> list[Any]:
    out, pos = [], 0
    for t in ts:
        if is_dynamic(t):
            offset = _uint_at(data, pos, len(data))
            out.append(_decode_one(t, data, offset, budget))
            pos += WORD
        else:
            out.append(_decode_one(t, data, pos, budget))
            pos += _static_size(t)
    return out


def decode(types: Sequence[str] | str, data: bytes) -> list[Any]:
    """abi.decode(data, (types)). Integers come back as decimal strings (JSON-safe for uint256).

    Bounded: array lengths must fit the remaining data and one call produces at most MAX_DECODED_ITEMS values,
    so a small payload cannot make the decoder allocate or loop without limit.
    """
    ts = split_types(types) if isinstance(types, str) else [normalize_type(t) for t in types]
    return _decode_seq(ts, data, _Budget())
