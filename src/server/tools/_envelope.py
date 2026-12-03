"""Shared response envelope and annotations for every tool.

Success: a plain dict {status: "success", summary, data, warnings, next_steps}.
Anticipated failure (bad input, not found, upstream refused): the same envelope with
status "error", returned as a CallToolResult with is_error=True so clients and models
see it as a failed call while keeping the summary and next steps readable.
Unexpected exceptions are left to the SDK, which hides their text from the client and
logs the traceback.
"""

from __future__ import annotations

from typing import Any

import pydantic_core
from mcp.types import CallToolResult, TextContent, ToolAnnotations

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
READ_ONLY_OPEN_WORLD = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)


def success(summary: str, data: Any, warnings: list[str] | None = None, next_steps: list[str] | None = None) -> dict:
    return {
        "status": "success",
        "summary": summary,
        "data": data,
        "warnings": warnings or [],
        "next_steps": next_steps or [],
    }


def error_result(
    summary: str,
    *,
    data: Any = None,
    warnings: list[str] | None = None,
    next_steps: list[str] | None = None,
) -> Any:
    """An anticipated failure: the error envelope as an is_error=True tool result.

    Typed Any so tools keep their `-> dict` annotation (the SDK passes a returned
    CallToolResult through unchanged, and a CallToolResult union is not allowed).
    """
    envelope = {
        "status": "error",
        "summary": summary,
        "data": data if data is not None else {},
        "warnings": warnings or [],
        "next_steps": next_steps or [],
    }
    text = pydantic_core.to_json(envelope, indent=2).decode()
    return CallToolResult(is_error=True, content=[TextContent(type="text", text=text)])
