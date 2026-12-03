"""Knowledge tools: DB-backed skills, articles, documentation routes and repositories."""

from __future__ import annotations

import logging
from typing import Literal

from src.core.config import get_settings
from src.domain.resource_service import InvalidIdError, NotFoundError
from src.domain.resource_service import parse_uuid as _parse_uuid
from src.server.server import mcp, resource_service
from src.server.tools._envelope import READ_ONLY, error_result, success

logger = logging.getLogger(__name__)
settings = get_settings()

ResourceKind = Literal["repository", "documentation", "article", "skill", "resource"]

_ID_HELP = "Use search_knowledge_resources, list_skills or list_articles to discover valid resource IDs."
_TRUNCATED_HINT = "More results exist: call again with offset={next} (limit max {max}) or add filters to narrow results."


def _clamp(limit: int) -> int:
    return min(max(limit, 1), settings.max_page_size)


def _start(offset: int) -> int:
    return max(offset, 0)


def _lookup_failed(exc: NotFoundError | InvalidIdError, *next_steps: str) -> dict:
    return error_result(str(exc), next_steps=[*next_steps, _ID_HELP])


def _paged(data: dict, has_more: bool, offset: int, returned: int) -> dict:
    data["offset"] = offset
    data["has_more"] = has_more
    data["next_offset"] = offset + returned if has_more else None
    if has_more:
        data["hint"] = _TRUNCATED_HINT.format(next=offset + returned, max=settings.max_page_size)
    return data


# --- ORIENTATION ---


@mcp.tool(
    name="summarize_knowledge_base",
    description=(
        "CALL THIS FIRST before any other knowledge retrieval. "
        "Returns coverage counts by type (repositories, documentation, articles, skills) "
        "and a step-by-step skills-first usage guide. "
        "If the skills count is above 0, call list_skills next — skill bodies are inline, no URL fetch needed."
    ),
    annotations=READ_ONLY,
)
async def get_knowledge_base_summary() -> dict:
    """Returns a high-level overview of the knowledge base with skills-first orientation."""
    async with resource_service() as svc:
        summary = await svc.get_knowledge_base_summary()
    counts = summary.get("summary", {})
    skills_count = counts.get("skills", 0)
    articles_count = counts.get("articles", 0)
    return success(
        "Loaded knowledge base summary.",
        {
            **summary,
            "note": "Call get_knowledge_taxonomy for the full list of available tags and sources.",
            "how_to_use": {
                "step_1": "Call summarize_knowledge_base to understand what exists (you are here).",
                "step_2": f"If skills > 0 ({skills_count} available): call list_skills and get_skill — body is inline, no URL fetch required.",
                "step_3": f"If articles > 0 ({articles_count} available): call list_articles and get_article_content — body is inline.",
                "step_4": "Call get_knowledge_taxonomy to discover valid tag and source filter values.",
                "step_5": "Call search_knowledge_resources or search_documentation_routes with query/tag/source filters.",
                "step_6": "Fetch canonical_url or route url with fetch_resource_content when you need doc/repo page contents.",
            },
        },
        [
            "Documentation and repository resources expose metadata and external links only — fetch URLs separately for page body.",
            "Skills and articles have inline body content — no external URL fetch needed.",
        ],
        [
            f"list_skills — check for a skill covering your task ({skills_count} skills available).",
            "get_knowledge_taxonomy — discover valid tag and source names for filtering.",
            "search_knowledge_resources — find resources by query, tag, source, or kind.",
        ],
    )


@mcp.tool(
    name="get_knowledge_taxonomy",
    description="Return the canonical taxonomy of known tag titles and source titles in the knowledge base.",
    annotations=READ_ONLY,
)
async def get_taxonomy() -> dict:
    """Returns available source names and tag names known to the knowledge base."""
    async with resource_service() as svc:
        tags = await svc.get_tag_catalog()
        sources = await svc.get_source_catalog()
    return success(
        "Loaded source and tag taxonomy.",
        {"tags": tags, "sources": sources},
        [],
        [
            "Use the returned tag titles as the tag= parameter in search_knowledge_resources or list_resources_for_tag.",
            "Use the returned source titles as the source= parameter in search_knowledge_resources or list_resources_for_source.",
            "Documentation section names are per resource: call list_doc_route_sections(resource_id) to get them.",
        ],
    )


# --- SKILLS (inline body — check before knowledge search) ---


@mcp.tool(
    name="list_skills",
    description=(
        "List all available skills with title, description, tags, and source. "
        "Skills have their full body stored inline in the database — no external URL fetch required. "
        "Call this BEFORE searching knowledge resources; if a skill covers your task, use get_skill to read its body directly. "
        "Optionally filter by tag or source title (use get_knowledge_taxonomy first for valid values)."
    ),
    annotations=READ_ONLY,
)
async def list_skills(
    tag: str | None = None,
    source: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    """Lists available skills with metadata. Bodies are retrieved via get_skill."""
    limit, offset = _clamp(limit), _start(offset)
    async with resource_service() as svc:
        skills, has_more = await svc.list_skills(tag=tag, source=source, limit=limit, offset=offset)
    return success(
        f"Found {len(skills)} skill(s).",
        _paged({"skills": skills, "result_count": len(skills)}, has_more, offset, len(skills)),
        ["This response contains skill metadata only. Call get_skill(resource_id) for the full body."],
        [
            "Call get_skill(resource_id) with any matching resource_id — body is returned inline, no URL fetch needed.",
            "If no skill covers the task, proceed to search_knowledge_resources.",
        ],
    )


@mcp.tool(
    name="get_skill",
    description=(
        "Retrieve the full body of a skill by resource ID. "
        "Skill bodies are stored inline in the database and returned directly — no external URL fetch required. "
        "Use list_skills first to discover available skills and their resource IDs."
    ),
    annotations=READ_ONLY,
)
async def get_skill(resource_id: str) -> dict:
    """Returns the full inline body of a skill resource."""
    try:
        rid = _parse_uuid(resource_id)
        async with resource_service() as svc:
            payload = await svc.get_skill(rid)
    except (NotFoundError, InvalidIdError) as exc:
        return _lookup_failed(exc, "Call list_skills to see the available skills.")
    return success(
        f"Loaded skill '{payload['title']}'. Body is inline — no URL fetch required.",
        payload,
        [],
        [
            "Apply the skill instructions directly.",
            "If the skill references other resources, use get_resource_detail for context.",
        ],
    )


# --- ARTICLES (inline body — no URL fetch required) ---


@mcp.tool(
    name="list_articles",
    description=(
        "List available articles with title, description, tags, and source. "
        "Article bodies are stored inline in the database — call get_article_content for the full body without any external URL fetch. "
        "Optionally filter by tag or source (use get_knowledge_taxonomy for valid values). "
        "Valid kind value for search_knowledge_resources: 'article'."
    ),
    annotations=READ_ONLY,
)
async def list_articles(
    tag: str | None = None,
    source: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """Lists articles with metadata. Full bodies are retrieved via get_article_content."""
    limit, offset = _clamp(limit), _start(offset)
    async with resource_service() as svc:
        result = await svc.list_articles(tag=tag, source=source, limit=limit, offset=offset)
    data = result.model_dump(mode="json")
    data["result_count"] = len(result.cards)
    return success(
        f"Found {len(result.cards)} article(s).",
        _paged(data, result.has_more, offset, len(result.cards)),
        ["This response contains article metadata only. Call get_article_content(resource_id) for the full body."],
        [
            "Call get_article_content(resource_id) with any matching ID — body is returned inline, no URL fetch needed.",
            "Use the returned canonical_url if you need to link users to the published article.",
        ],
    )


@mcp.tool(
    name="get_article_content",
    description=(
        "Retrieve the full body of an article by resource ID. "
        "Article bodies are stored inline in the database — returned directly with no external URL fetch. "
        "Also includes year_published and last_updated_at when available. "
        "Use list_articles first to discover available articles and their resource IDs."
    ),
    annotations=READ_ONLY,
)
async def get_article_content(resource_id: str) -> dict:
    """Returns the full inline body of an article resource."""
    try:
        rid = _parse_uuid(resource_id)
        async with resource_service() as svc:
            payload = await svc.get_article(rid)
    except (NotFoundError, InvalidIdError) as exc:
        return _lookup_failed(
            exc,
            "Call list_articles to see the articles that have an inline body.",
            "For other resources, call get_resource_detail and fetch canonical_url.",
        )
    title = payload.get("resource", {}).get("title", resource_id)
    return success(
        f"Loaded article '{title}'. Body is inline — no URL fetch required.",
        payload,
        [],
        [
            "Use the canonical_url field if you need to link users to the published article page.",
            "Cross-reference with search_knowledge_resources for related documentation.",
        ],
    )


# --- SEARCH ---


@mcp.tool(
    name="search_knowledge_resources",
    description=(
        "Search curated Cartesi knowledge resources by text query, source, tag, or kind. "
        "Any query word may match; results are ranked by how many words match and where (title first). "
        "Valid kind values: 'repository', 'documentation', 'article', 'skill', 'resource' (anything else). "
        "Use get_knowledge_taxonomy first to get valid tag and source values. "
        "Returns matching resource cards with IDs, URLs, and MCP URIs for follow-up."
    ),
    annotations=READ_ONLY,
)
async def search_resources(
    query: str | None = None,
    tag: str | None = None,
    source: str | None = None,
    kind: ResourceKind | None = None,
    limit: int = 10,
    offset: int = 0,
) -> dict:
    """Searches curated Cartesi resources and returns lightweight result cards with MCP URIs and external links, but not full page body text."""
    limit, offset = _clamp(limit), _start(offset)
    async with resource_service() as svc:
        result = await svc.search_resources(query=query, tag=tag, source=source, kind=kind, limit=limit, offset=offset)
    data = result.model_dump(mode="json")
    data["result_count"] = len(result.cards)
    return success(
        f"Found {len(result.cards)} matching resources.",
        _paged(data, result.has_more, offset, len(result.cards)),
        [
            "Cards are summaries. Skills and articles have inline bodies (get_skill, get_article_content); "
            "documentation and repository pages must be fetched from canonical_url.",
        ],
        [
            "Use get_resource_detail (or read the card's self_uri) for full metadata of one resource.",
            "Use search_documentation_routes for page-level documentation lookup.",
            "If you need a documentation or repository page's contents, fetch canonical_url with fetch_resource_content.",
        ],
    )


@mcp.tool(
    name="search_documentation_routes",
    description=(
        "Search documentation routes (individual doc pages) across resources. Any query word may match the route's "
        "name, section, description or URL; results are ranked by how many words match. "
        "Optional exact (case-insensitive) section, source and tag filters."
    ),
    annotations=READ_ONLY,
)
async def search_doc_routes(
    query: str,
    section: str | None = None,
    source: str | None = None,
    tag: str | None = None,
    limit: int = 10,
    offset: int = 0,
) -> dict:
    """Searches indexed documentation routes across all tracked documentation resources and returns route metadata plus links, not fetched route body text."""
    limit, offset = _clamp(limit), _start(offset)
    async with resource_service() as svc:
        rows, has_more = await svc.search_doc_routes(
            query=query, section=section, source=source, tag=tag, limit=limit, offset=offset
        )
    return success(
        f"Found {len(rows)} matching documentation routes.",
        _paged({"results": rows, "result_count": len(rows)}, has_more, offset, len(rows)),
        ["Search results do not include full documentation page contents."],
        [
            "Read a route's uri (cartesi://docs/routes/{id}) for the route with its parent resource context.",
            "Fetch the selected route url with fetch_resource_content when you need the actual doc page contents.",
        ],
    )


@mcp.tool(
    name="build_debugging_context",
    description=(
        "Build issue-focused context for a debugging query: matching skills, resources and documentation routes in one call. "
        "prefer_official_only limits results to the 'core contributors' source."
    ),
    annotations=READ_ONLY,
)
async def get_debugging_context(query: str, prefer_official_only: bool = False, limit: int = 8) -> dict:
    """Returns the best matching docs and resources for debugging a Cartesi issue or concept, with metadata and links for follow-up fetching."""
    limit = _clamp(limit)
    async with resource_service() as svc:
        payload = await svc.get_debugging_context(query=query, prefer_official_only=prefer_official_only, limit=limit)
    return success(
        "Generated debugging context from curated resources and documentation routes.",
        payload,
        ["The returned matches are curated pointers; fetch the linked external pages when you need full text."],
        [
            "Read matching skills first with get_skill (inline body).",
            "Open the returned MCP URIs for full resource details.",
            "Fetch the canonical_url or route url of the most relevant matches to inspect full contents.",
        ],
    )


# --- DETAIL FETCH ---


@mcp.tool(
    name="get_resource_detail",
    description="Get normalized metadata for a single resource by resource ID, with optional documentation routes.",
    annotations=READ_ONLY,
)
async def get_resource_details(resource_id: str, include_routes: bool = True) -> dict:
    """Fetches a fully normalized resource document by resource ID, including external links and related routes but not fetched page body text."""
    try:
        rid = _parse_uuid(resource_id)
        async with resource_service() as svc:
            detail = await svc.get_resource_details(rid, include_routes=include_routes)
    except (NotFoundError, InvalidIdError) as exc:
        return _lookup_failed(exc)
    return success(
        f"Loaded resource '{detail.title}'.",
        detail.model_dump(mode="json"),
        ["Skill and article bodies are included inline when present; other resources link to external pages."],
        [
            "Use linked URIs to fetch related repository or documentation views.",
            "Fetch data.canonical_url separately when you need the actual page contents.",
        ],
    )


@mcp.tool(
    name="list_resource_doc_routes",
    description="List documentation routes for one documentation resource, optionally filtered by section (exact, case-insensitive).",
    annotations=READ_ONLY,
)
async def list_doc_routes(resource_id: str, section: str | None = None, limit: int = 25, offset: int = 0) -> dict:
    """Lists documentation routes for a documentation resource, optionally filtered by section; results include route links but not fetched route body text."""
    limit, offset = _clamp(limit), _start(offset)
    try:
        rid = _parse_uuid(resource_id)
        async with resource_service() as svc:
            payload = await svc.list_doc_routes(rid, section=section, limit=limit, offset=offset)
    except (NotFoundError, InvalidIdError) as exc:
        return _lookup_failed(exc)
    data = _paged(payload.model_dump(mode="json"), payload.has_more, offset, len(payload.routes))
    return success(
        f"Found {len(payload.routes)} documentation routes for '{payload.resource_title}'.",
        data,
        ["Route entries expose metadata and URLs, not the fetched contents of those URLs."],
        [
            "Call list_doc_route_sections(resource_id) for the valid section names.",
            "Fetch the selected route url with fetch_resource_content when you need the actual doc page contents.",
        ],
    )


@mcp.tool(
    name="list_resources_for_tag",
    description="List resources associated with a specific tag title (exact, case-insensitive).",
    annotations=READ_ONLY,
)
async def list_resources_by_tag(tag_title: str, limit: int = 10, offset: int = 0) -> dict:
    """Lists resources associated with a specific tag."""
    limit, offset = _clamp(limit), _start(offset)
    async with resource_service() as svc:
        result = await svc.list_resources_by_tag(tag_title=tag_title, limit=limit, offset=offset)
    return success(
        f"Found {len(result.cards)} resources tagged '{tag_title}'.",
        _paged(result.model_dump(mode="json"), result.has_more, offset, len(result.cards)),
        ["Tag title must match exactly (case-insensitive). Use get_knowledge_taxonomy first to discover valid tag titles."],
        [
            "If results are empty, verify the tag title via get_knowledge_taxonomy.",
            "Use get_resource_detail with a returned resource ID to see full metadata and routes.",
        ],
    )


@mcp.tool(
    name="list_resources_for_source",
    description="List resources associated with a specific source title (exact, case-insensitive).",
    annotations=READ_ONLY,
)
async def list_resources_by_source(source_title: str, limit: int = 10, offset: int = 0) -> dict:
    """Lists resources associated with a specific source, such as core contributors or community."""
    limit, offset = _clamp(limit), _start(offset)
    async with resource_service() as svc:
        result = await svc.list_resources_by_source(source_title=source_title, limit=limit, offset=offset)
    return success(
        f"Found {len(result.cards)} resources for source '{source_title}'.",
        _paged(result.model_dump(mode="json"), result.has_more, offset, len(result.cards)),
        ["Source title must match exactly (case-insensitive). Use get_knowledge_taxonomy first to discover valid source titles."],
        [
            "If results are empty, verify the source title via get_knowledge_taxonomy.",
            "Use get_resource_detail with a returned resource ID to see full metadata.",
        ],
    )


@mcp.tool(
    name="get_repository_sync_status",
    description="Get synchronization freshness and metadata for a repository-backed resource.",
    annotations=READ_ONLY,
)
async def get_repository_status(resource_id: str) -> dict:
    """Returns sync freshness and metadata for one tracked repository resource."""
    try:
        rid = _parse_uuid(resource_id)
        async with resource_service() as svc:
            payload = await svc.get_repository_status(rid)
    except (NotFoundError, InvalidIdError) as exc:
        return _lookup_failed(exc, "Use search_knowledge_resources(kind='repository') to find repository resources.")
    return success(
        f"Loaded repository status for '{payload.title}'.",
        payload.model_dump(mode="json"),
        [],
        [
            "If last_synced_at is old, the repository metadata may be outdated. Fetch the canonical_url for the latest information.",
            "A null last_synced_at means the repository has never been synced — treat as potentially stale.",
        ],
    )


# --- DETAIL FETCH (ADDITIONAL) ---


@mcp.tool(
    name="list_doc_route_sections",
    description=(
        "List all unique section names for a documentation resource's routes. "
        "Use this before calling list_resource_doc_routes or search_documentation_routes with a section filter."
    ),
    annotations=READ_ONLY,
)
async def list_doc_route_sections(resource_id: str) -> dict:
    """Returns distinct section names for a documentation resource so agents can filter routes precisely."""
    try:
        rid = _parse_uuid(resource_id)
        async with resource_service() as svc:
            sections = await svc.list_doc_route_sections(rid)
    except (NotFoundError, InvalidIdError) as exc:
        return _lookup_failed(exc)
    return success(
        f"Found {len(sections)} unique sections for resource {rid}.",
        {"resource_id": str(rid), "sections": sections},
        [],
        [
            "Use a returned section name as the section= parameter in list_resource_doc_routes or search_documentation_routes.",
            "Section names are case-insensitive when used as filters.",
        ],
    )
