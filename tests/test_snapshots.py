"""Snapshot of the MCP surface and golden outputs of the Cartesi tools.

An accidental change to a tool name, description, schema or annotation, or to any generated command,
fails here. After an intended change, regenerate with:

    UPDATE_SNAPSHOTS=1 pytest tests/test_snapshots.py

and review the diff of tests/snapshots/*.json in the pull request.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.cartesi_cases import CASES

pytestmark = pytest.mark.anyio

SNAPSHOTS = Path(__file__).parent / "snapshots"
UPDATE = os.environ.get("UPDATE_SNAPSHOTS") == "1"


def _dump(model) -> dict:
    return model.model_dump(mode="json", by_alias=True, exclude_none=True, exclude={"meta"})


def check(name: str, actual) -> None:
    path = SNAPSHOTS / name
    text = json.dumps(actual, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if UPDATE or not path.exists():
        SNAPSHOTS.mkdir(exist_ok=True)
        path.write_text(text)
        if not UPDATE:
            pytest.fail(f"created missing snapshot {name}; review and commit it")
        return
    expected = json.loads(path.read_text())
    assert actual == expected, f"{name} changed; if intended, regenerate with UPDATE_SNAPSHOTS=1 and review the diff"


async def test_surface_snapshot(offline_client) -> None:
    tools = (await offline_client.list_tools()).tools
    resources = (await offline_client.list_resources()).resources
    templates = (await offline_client.list_resource_templates()).resource_templates
    prompts = (await offline_client.list_prompts()).prompts
    check(
        "surface.json",
        {
            "tools": [_dump(t) for t in tools],
            "resources": [_dump(r) for r in resources],
            "resource_templates": [_dump(r) for r in templates],
            "prompts": [_dump(p) for p in prompts],
        },
    )


async def test_cartesi_golden_outputs(offline_client) -> None:
    results = []
    for tool, args in CASES:
        r = await offline_client.call_tool(tool, args)
        results.append({"tool": tool, "args": args, "is_error": bool(r.is_error), "result": json.loads(r.content[0].text)})
    check("cartesi_golden.json", results)


async def test_catalog_lists_every_tool_once(offline_client) -> None:
    from src.server.resources.resources import TOOL_GROUPS

    registered = {t.name for t in (await offline_client.list_tools()).tools}
    grouped = [name for names in TOOL_GROUPS.values() for name in names]
    assert len(grouped) == len(set(grouped)), "a tool is listed in two groups"
    assert set(grouped) == registered, {"ungrouped": registered - set(grouped), "unknown": set(grouped) - registered}

    r = await offline_client.read_resource("cartesi://resources")
    catalog = json.loads(r.contents[0].text)
    assert {t["method"] for t in catalog["tools"]} == registered
    assert all(t["group"] for t in catalog["tools"])
    assert {p["method"] for p in catalog["prompts"]} == {p.name for p in (await offline_client.list_prompts()).prompts}
    templates = {t["uri_template"] for t in catalog["resources"] if "uri_template" in t}
    assert "cartesi://docs/routes/{route_id}" in templates


# snake_case words in the instructions that are not tool names
_NOT_TOOLS = {"canonical_url", "route_id", "stack_id", "chain_id", "resource_id", "output_index", "input_index"}


def _named(text: str) -> set[str]:
    import re

    return {w for w in re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", text)} - _NOT_TOOLS


async def test_instructions_name_only_real_tools(offline_client) -> None:
    from src.local.server import build_local_server
    from src.server.server import mcp

    registered = {t.name for t in (await offline_client.list_tools()).tools}
    named = _named(mcp.instructions or "")
    assert named <= registered, named - registered
    assert {"detect_cartesi_stack", "prepare_cartesi_command", "decode_payload"} <= named
    local = build_local_server()
    local_registered = {t.name for t in await local.list_tools()}
    assert _named(local.instructions or "") <= local_registered, _named(local.instructions or "") - local_registered


async def test_local_catalog_groups_match_the_local_tools() -> None:
    from src.local.server import build_local_server
    from src.server.catalog import LOCAL_SERVER_GROUPS

    grouped = [n for names in LOCAL_SERVER_GROUPS.values() for n in names]
    assert len(grouped) == len(set(grouped))
    assert set(grouped) == {t.name for t in await build_local_server().list_tools()}
