"""Validate JSON-RPC params against a node's OpenRPC spec.

Covers the JSON Schema subset the rollups-node spec uses ($ref, oneOf, anyOf, allOf, type, enum, pattern,
minimum, maximum, minItems, maxItems, items, format, default). Unknown parameter names are rejected here
even though the node silently ignores them, because an ignored name is almost always a typo that turns into
a confusing -32602 for a missing required parameter.
"""

from __future__ import annotations

import re
from typing import Any

_HEX_UINT = re.compile(r"^\^0x\[a-fA-F0-9\]\{1,\d+\}\$$")


class ParamError(ValueError):
    pass


def _resolve(spec: dict, schema: dict) -> dict:
    seen = 0
    while "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/"):
            raise ParamError(f"unsupported $ref {ref}")
        node: Any = spec
        for part in ref[2:].split("/"):
            node = node[part]
        schema = node
        seen += 1
        if seen > 20:
            raise ParamError("$ref loop")
    return schema


_TYPES = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def _ecma_anchor(pattern: str) -> str:
    """JSON Schema patterns use ECMA semantics, where `$` does not match before a trailing newline (Python's does)."""
    return pattern[:-1] + r"\Z" if pattern.endswith("$") and not pattern.endswith("\\$") else pattern


def validate(spec: dict, schema: dict, value: Any, path: str) -> None:
    schema = _resolve(spec, schema)
    if "oneOf" in schema or "anyOf" in schema:
        options = schema.get("oneOf") or schema.get("anyOf") or []
        errors = []
        matches = 0
        for opt in options:
            try:
                validate(spec, opt, value, path)
                matches += 1
            except ParamError as exc:
                errors.append(str(exc))
        if matches == 0:
            raise ParamError(f"{path}: does not match any allowed form ({'; '.join(errors)})")
        return
    for sub in schema.get("allOf", []):
        validate(spec, sub, value, path)
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_TYPES[x](value) for x in types if x in _TYPES):
            raise ParamError(f"{path}: expected {' or '.join(types)}, got {type(value).__name__} {value!r}")
    if "enum" in schema and value not in schema["enum"]:
        raise ParamError(f"{path}: must be one of {', '.join(map(str, schema['enum']))}; got {value!r}")
    if isinstance(value, str) and "pattern" in schema and not re.search(_ecma_anchor(schema["pattern"]), value):
        raise ParamError(f"{path}: {value!r} does not match {schema['pattern']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ParamError(f"{path}: must be >= {schema['minimum']}; got {value}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ParamError(f"{path}: must be <= {schema['maximum']}; got {value}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise ParamError(f"{path}: needs at least {schema['minItems']} item(s)")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ParamError(f"{path}: allows at most {schema['maxItems']} item(s)")
        if "items" in schema:
            for i, item in enumerate(value):
                validate(spec, schema["items"], item, f"{path}[{i}]")


def is_hex_uint(spec: dict, schema: dict) -> bool:
    """True for the spec's 0x-hex unsigned integer type (where a decimal can be converted for the caller)."""
    s = _resolve(spec, schema)
    return s.get("type") == "string" and bool(_HEX_UINT.match(s.get("pattern", "")))


def coerce_and_validate(spec: dict, method: dict, params: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Validate named params; convert decimal integers given for hex-uint params. -> (params, notes)."""
    notes: list[str] = []
    declared = {p["name"]: p for p in method.get("params", [])}
    unknown = sorted(set(params) - set(declared))
    if unknown:
        raise ParamError(
            f"{method['name']} has no parameter(s) {', '.join(unknown)}. Parameters: {', '.join(declared) or 'none'} "
            "(the node would silently ignore unknown names)."
        )
    out: dict[str, Any] = {}
    for name, p in declared.items():
        if name not in params or params[name] is None:
            if p.get("required"):
                raise ParamError(f"{method['name']} requires `{name}`: {p.get('description', '')}")
            continue
        value = params[name]
        if is_hex_uint(spec, p["schema"]) and (
            (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, str) and value.isascii() and value.isdigit())
        ):
            if int(value) < 0:
                raise ParamError(f"{name}: must be non-negative")
            converted = hex(int(value))
            notes.append(f"{name}: converted {value} to {converted} (the node rejects decimal indexes).")
            value = converted
        validate(spec, p["schema"], value, name)
        out[name] = value
    return out, notes


def describe_schema(spec: dict, schema: dict) -> str:
    """Short human form of a param schema: `hex uint64 string`, `integer >= 1`, `EpochStatus or list`."""
    if "$ref" in schema:
        name = schema["$ref"].split("/")[-1]
        target = _resolve(spec, schema)
        if "enum" in target:
            return f"{name} ({' | '.join(target['enum'])})"
        if target.get("pattern"):
            return f"{name} ({target.get('type', 'string')} matching {target['pattern']})"
        return name
    if "oneOf" in schema:
        return " or ".join(describe_schema(spec, s) for s in schema["oneOf"])
    t = schema.get("type", "any")
    if t == "array":
        return f"list of {describe_schema(spec, schema.get('items', {}))}"
    bits = [str(t)]
    if "minimum" in schema:
        bits.append(f">= {schema['minimum']}")
    if "maximum" in schema:
        bits.append(f"<= {schema['maximum']}")
    if "default" in schema:
        bits.append(f"default {schema['default']}")
    return " ".join(bits)


def method_errors(spec: dict, method: dict) -> list[dict[str, Any]]:
    out = []
    for e in method.get("errors", []):
        r = _resolve(spec, e)
        out.append({"code": r.get("code"), "message": r.get("message")})
    return out
