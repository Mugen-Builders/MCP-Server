from __future__ import annotations

from src.server.server import mcp

# -----------------
# MCP prompts
# -----------------


@mcp.prompt()
def debug_cartesi_issue(issue_description: str, prefer_official_only: bool = True) -> str:
    """Creates a reusable prompt for investigating a Cartesi issue using the latest curated knowledge."""
    trust_hint = (
        "only resources from the 'core contributors' source" if prefer_official_only else "all available curated resources"
    )
    return (
        "You are investigating a Cartesi issue. "
        f"Use {trust_hint}. "
        f"Start by calling build_debugging_context with query={issue_description!r} "
        f"and prefer_official_only={prefer_official_only}. "
        "Read any matching skill first with get_skill: skill and article bodies are returned inline. "
        "Documentation and repository results are metadata and links, so fetch the canonical_url or route url "
        "(fetch_resource_content) when you need the page contents. "
        "If the issue involves Cartesi CLI commands, deposits, vouchers or the node API, ask for `cartesi --version` "
        "and call detect_cartesi_stack before preparing commands. "
        "Prefer concise causal reasoning, reference the resource provenance, and distinguish official docs from community material."
    )


@mcp.prompt()
def find_cartesi_docs(topic: str, section: str | None = None) -> str:
    """Creates a prompt that guides an agent to find the best documentation for a Cartesi topic."""
    suffix = (
        f" Limit the route search to the section {section!r}, but first confirm the exact section name with "
        "list_doc_route_sections(resource_id) for the documentation resource (section filters match exactly, "
        "ignoring case)."
        if section
        else ""
    )
    return (
        f"Find the best Cartesi documentation for the topic {topic!r}. "
        "Start by calling summarize_knowledge_base to orient yourself, then check list_skills for a skill on this topic, "
        "then call search_documentation_routes. "
        "For the most relevant route or two, fetch the route url (fetch_resource_content) for the actual contents. "
        f"Focus on official docs (source: 'core contributors') before community material.{suffix}"
    )


@mcp.prompt()
def explain_repository_context(repository_resource_id: str) -> str:
    """Creates a prompt for understanding a tracked repository and its surrounding context."""
    return (
        f"Explain the tracked repository with resource ID {repository_resource_id!r}. "
        "Call get_repository_sync_status and get_resource_detail for this resource ID. "
        "Summarize what the repository is, its source, its tags, and what documentation resources are adjacent. "
        "If stale is true (never synced, or not synced within stale_after_days), warn the user that the repository "
        "metadata may be outdated and suggest fetching the canonical_url for current information. "
        "If you need the repository page contents, fetch the returned canonical_url separately."
    )
