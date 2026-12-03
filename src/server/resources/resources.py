from __future__ import annotations

import logging
from collections.abc import Awaitable
from typing import TypeVar

from mcp.server.mcpserver.exceptions import ResourceNotFoundError

from src.core.config import get_settings
from src.domain.resource_service import InvalidIdError, NotFoundError
from src.domain.resource_service import parse_uuid as _parse_uuid
from src.server.catalog import HOSTED_GROUPS
from src.server.server import mcp, resource_service

logger = logging.getLogger(__name__)
settings = get_settings()

T = TypeVar("T")

# Every registered tool belongs to exactly one group (enforced by tests/test_snapshots.py).
TOOL_GROUPS: dict[str, list[str]] = HOSTED_GROUPS

RECOMMENDED_FLOW = [
    "1. summarize_knowledge_base — orientation: counts include skills and articles",
    "2. list_skills — if the skills count is above 0, check for a matching skill FIRST (body is inline)",
    "   get_skill(resource_id) — read body directly; stop here if sufficient",
    "3. [No skill] get_knowledge_taxonomy — discover valid tag and source filter values",
    "4. search_knowledge_resources or search_documentation_routes — find relevant docs/repos",
    "5. get_article_content(resource_id) — article body is inline, no URL fetch needed",
    "6. fetch_resource_content(url) — only for documentation/repository pages needing full body",
    "For Cartesi work: detect_cartesi_stack first, then the prepare_*, build_*, encode/decode and sequencer_* tools.",
]

CONTENT_DELIVERY = {
    "skills": "Body inline — get_skill returns full content directly, zero URL fetches.",
    "articles": "Body inline — get_article_content returns full content directly, zero URL fetches.",
    "documentation": "Metadata + external links — use fetch_resource_content or your web-fetch for body.",
    "repositories": "Metadata + external links — use fetch_resource_content or your web-fetch for body.",
}


async def _lookup(awaitable: Awaitable[T]) -> T:
    """Turn the anticipated lookup failures into a not-found protocol error (-32602) with the reason."""
    try:
        return await awaitable
    except (NotFoundError, InvalidIdError) as exc:
        raise ResourceNotFoundError(str(exc)) from exc


def _parse(value: str, field_name: str = "resource_id"):
    try:
        return _parse_uuid(value, field_name)
    except InvalidIdError as exc:
        raise ResourceNotFoundError(str(exc)) from exc


# -----------------
# MCP resources
# -----------------


@mcp.resource(
    "cartesi://health",
    name="mcp_server_health",
    description="Read server health, capability flags, and content policy for this Cartesi MCP server.",
    mime_type="application/json",
)
async def health_resource() -> dict:
    """Provides basic health and configuration metadata for this Cartesi MCP server."""
    return {
        "server": settings.app_name,
        "environment": settings.app_env,
        "mcp_base_url": settings.mcp_base_url,
        "read_only": True,
        "capabilities": {
            "resources": True,
            "tools": True,
            "prompts": True,
        },
        "content_policy": {
            "inline_bodies": ["skills", "articles"],
            "links_only": ["documentation", "repositories"],
            "agent_instruction": (
                "Skill and article bodies are returned inline. For documentation and repository pages, "
                "fetch canonical_url or the route url (fetch_resource_content or your own web fetch)."
            ),
        },
    }


@mcp.resource(
    "cartesi://resources",
    name="resource_catalog",
    description="Read the catalog of every tool, resource and prompt on this server, with tool groups and the recommended flow.",
    mime_type="application/json",
)
async def resources_catalog() -> dict:
    """Catalog built from the live registry, so it cannot drift from what the server actually serves."""
    group_of = {tool: group for group, tools in TOOL_GROUPS.items() for tool in tools}
    tools = sorted(await mcp.list_tools(), key=lambda t: (list(TOOL_GROUPS).index(group_of.get(t.name, "content")), t.name))
    resources = await mcp.list_resources()
    templates = await mcp.list_resource_templates()
    prompts = await mcp.list_prompts()
    return {
        "resources": [{"method": r.name, "uri": str(r.uri), "use_for": r.description} for r in resources]
        + [{"method": t.name, "uri_template": t.uri_template, "use_for": t.description} for t in templates],
        "tools": [{"method": t.name, "group": group_of.get(t.name), "use_for": t.description} for t in tools],
        "prompts": [{"method": p.name, "use_for": p.description} for p in prompts],
        "tool_groups": TOOL_GROUPS,
        "recommended_flow": RECOMMENDED_FLOW,
        "content_delivery_note": CONTENT_DELIVERY,
        "next_steps": [
            "Start with summarize_knowledge_base to understand counts (especially skills and articles).",
            "Call list_skills next if the skills count is above 0 — skills are purpose-built for agents and have inline bodies.",
            "Use search_knowledge_resources (kind='repository'/'documentation'/'article'/'skill') for broader search.",
            "For Cartesi operations: detect_cartesi_stack, then prepare_cartesi_command (devnet) or prepare_contract_call (live chains).",
            "Stack reference data (addresses, ABIs, OpenRPC, CLI trees): read cartesi://stacks and cartesi://stack/{id}/... resources.",
        ],
    }


@mcp.resource(
    "cartesi://resources/{resource_id}",
    name="resource_by_id",
    description="Read a normalized resource payload by resource ID.",
    mime_type="application/json",
)
async def resource_by_id(resource_id: str) -> dict:
    """Returns normalized resource metadata by database resource ID, including external links but not fetched page body text."""
    rid = _parse(resource_id)
    async with resource_service() as svc:
        detail = await _lookup(svc.get_resource_details(rid, include_routes=True))
    return detail.model_dump(mode="json")


@mcp.resource(
    "cartesi://docs/{resource_id}",
    name="documentation_resource",
    description="Read a documentation-focused view of one resource, including indexed routes.",
    mime_type="application/json",
)
async def docs_resource(resource_id: str) -> dict:
    """Returns a documentation-focused view of a resource and its indexed routes, with route links but not fetched route body text."""
    rid = _parse(resource_id)
    async with resource_service() as svc:
        detail = await _lookup(svc.get_resource_details(rid, include_routes=True))
    if detail.uris.documentation_uri is None:
        raise ResourceNotFoundError(f"Resource {resource_id} is not a documentation resource")
    return detail.model_dump(mode="json")


@mcp.resource(
    "cartesi://docs/routes/{route_id}",
    name="documentation_route_by_id",
    description="Read one documentation route with parent resource context.",
    mime_type="application/json",
)
async def doc_route_resource(route_id: str) -> dict:
    """Returns a single documentation route and its parent resource context; fetch the returned route URL separately for full contents."""
    rid = _parse(route_id, "route_id")
    async with resource_service() as svc:
        return await _lookup(svc.get_doc_route_detail(rid))


@mcp.resource(
    "cartesi://repositories/{resource_id}",
    name="repository_status_resource",
    description="Read repository freshness and synchronization metadata for one repository-backed resource.",
    mime_type="application/json",
)
async def repository_resource(resource_id: str) -> dict:
    """Returns repository status and freshness metadata for a tracked repository resource."""
    rid = _parse(resource_id)
    async with resource_service() as svc:
        status = await _lookup(svc.get_repository_status(rid))
    return status.model_dump(mode="json")


@mcp.resource(
    "cartesi://collections/tag/{tag}",
    name="tag_collection",
    description="Read a lightweight collection of resources grouped by tag (exact, case-insensitive).",
    mime_type="application/json",
)
async def collection_by_tag(tag: str) -> dict:
    """Returns a lightweight collection of resources belonging to a given tag."""
    async with resource_service() as svc:
        result = await svc.list_resources_by_tag(tag_title=tag, limit=settings.max_page_size)
    return {
        "tag": tag,
        "count": len(result.cards),
        "has_more": result.has_more,
        "items": [card.model_dump(mode="json") for card in result.cards],
    }


@mcp.resource(
    "cartesi://collections/source/{source}",
    name="source_collection",
    description="Read a lightweight collection of resources grouped by source (exact, case-insensitive).",
    mime_type="application/json",
)
async def collection_by_source(source: str) -> dict:
    """Returns a lightweight collection of resources belonging to a given source."""
    async with resource_service() as svc:
        result = await svc.list_resources_by_source(source_title=source, limit=settings.max_page_size)
    return {
        "source": source,
        "count": len(result.cards),
        "has_more": result.has_more,
        "items": [card.model_dump(mode="json") for card in result.cards],
    }


@mcp.resource(
    "cartesi://skills",
    name="skills_catalog",
    description="Read a catalog of all available skills. Skill bodies are inline — no external URL fetch required. Use cartesi://skills/{resource_id} for the full body.",
    mime_type="application/json",
)
async def skills_catalog() -> dict:
    """Returns a list of all skill titles and IDs for discovery. Fetch body via cartesi://skills/{resource_id}."""
    async with resource_service() as svc:
        skills, has_more = await svc.list_skills(limit=settings.max_page_size)
    return {
        "count": len(skills),
        "has_more": has_more,
        "note": "Skill bodies are stored inline in the database. Read cartesi://skills/{resource_id} for the full body — no external URL fetch needed."
        + (" More skills exist than are listed here: use the list_skills tool with tag/source filters." if has_more else ""),
        "skills": skills,
    }


@mcp.resource(
    "cartesi://skills/{resource_id}",
    name="skill_by_id",
    description="Read the full inline body of a skill resource. Body is stored in the database — no external URL fetch required.",
    mime_type="application/json",
)
async def skill_by_id(resource_id: str) -> dict:
    """Returns the full skill body inline. No external URL fetch needed."""
    rid = _parse(resource_id)
    async with resource_service() as svc:
        return await _lookup(svc.get_skill(rid))


@mcp.resource(
    "cartesi://articles/{resource_id}",
    name="article_by_id",
    description="Read the full inline body of an article resource. Body is stored in the database — no external URL fetch required.",
    mime_type="application/json",
)
async def article_by_id(resource_id: str) -> dict:
    """Returns the full article body inline. No external URL fetch needed."""
    rid = _parse(resource_id)
    async with resource_service() as svc:
        return await _lookup(svc.get_article(rid))
