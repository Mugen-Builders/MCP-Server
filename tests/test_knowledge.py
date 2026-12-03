"""Knowledge tools, resources and prompts against a seeded Postgres (set TEST_DATABASE_URL).

Each test names the defect it guards against where one was found in review.
"""

from __future__ import annotations

import json

import pytest
from mcp import MCPError

from tests import seed_data as S
from tests.conftest import requires_db

pytestmark = [pytest.mark.anyio, requires_db]


async def call(client, tool: str, **args) -> tuple[bool, dict]:
    r = await client.call_tool(tool, args)
    text = r.content[0].text
    try:
        return bool(r.is_error), json.loads(text)
    except json.JSONDecodeError:  # SDK argument-validation errors are plain text
        return bool(r.is_error), {"text": text}


async def read(client, uri: str) -> dict:
    r = await client.read_resource(uri)
    return json.loads(r.contents[0].text)


def titles(body: dict) -> list[str]:
    return [c["title"] for c in body["data"]["cards"]]


# --- search_knowledge_resources -------------------------------------------------------------


async def test_natural_language_query_finds_the_skill(client) -> None:
    # Was: plainto_tsquery required every word, so this returned nothing.
    _, body = await call(client, "search_knowledge_resources", query="how do I deposit erc20 tokens into my cartesi application")
    assert titles(body)[0] == "Deposit ERC-20 tokens into a Cartesi application"


async def test_identifier_query(client) -> None:
    _, body = await call(client, "search_knowledge_resources", query="cartesi/rollups-node")
    assert titles(body)[0] == "rollups-node"


async def test_ranking_prefers_more_matching_terms(client) -> None:
    _, body = await call(client, "search_knowledge_resources", query="vouchers executed base layer")
    assert titles(body)[0] == "Understanding vouchers and notices"


async def test_query_without_usable_terms_matches_nothing(client) -> None:
    _, body = await call(client, "search_knowledge_resources", query="a")
    assert body["data"]["cards"] == []


async def test_like_wildcards_are_literal(client) -> None:
    _, body = await call(client, "search_knowledge_resources", tag="doc_")
    assert body["data"]["cards"] == []
    _, body = await call(client, "search_knowledge_resources", query="100%")
    assert body["data"]["cards"] == []


async def test_nul_byte_in_filter_is_harmless(client) -> None:
    is_error, body = await call(client, "search_knowledge_resources", tag="docs\x00")
    assert is_error is False
    assert body["data"]["cards"]


async def test_kind_article_matches_how_results_are_labelled(client) -> None:
    # Was: tag-based only, so the article flagged only by is_article was missing.
    _, body = await call(client, "search_knowledge_resources", kind="article")
    assert set(titles(body)) == {"Understanding vouchers and notices", "Building a token exchange on Cartesi", "Cartesi devlog 12"}
    assert {c["kind"] for c in body["data"]["cards"]} == {"article"}


async def test_kind_and_tag_combine(client) -> None:
    # Was: the second join to tags was merged with the first, so this always returned nothing.
    _, body = await call(client, "search_knowledge_resources", kind="article", tag="tutorial")
    assert titles(body) == ["Building a token exchange on Cartesi"]


async def test_kind_filters_follow_label_precedence(client) -> None:
    _, repos = await call(client, "search_knowledge_resources", kind="repository")
    assert "machine-emulator" in titles(repos)
    _, docs = await call(client, "search_knowledge_resources", kind="documentation")
    assert titles(docs) == ["Cartesi Rollups Documentation"]
    _, other = await call(client, "search_knowledge_resources", kind="resource")
    assert titles(other) == ["Cartesi Discord"]


async def test_unknown_kind_is_rejected(client) -> None:
    # Was: silently ignored, returning everything.
    is_error, body = await call(client, "search_knowledge_resources", kind="bogus")
    assert is_error is True
    assert "kind" in body["text"]


async def test_has_more_is_exact_and_offset_pages(client) -> None:
    _, full = await call(client, "list_skills", limit=2)
    assert full["data"]["result_count"] == 2
    assert full["data"]["has_more"] is False  # was True whenever the page was exactly full
    _, first = await call(client, "list_skills", limit=1)
    assert first["data"]["has_more"] is True
    assert first["data"]["next_offset"] == 1
    _, second = await call(client, "list_skills", limit=1, offset=1)
    assert second["data"]["has_more"] is False
    assert {first["data"]["skills"][0]["title"], second["data"]["skills"][0]["title"]} == {
        s["title"] for s in full["data"]["skills"]
    }


# --- search_documentation_routes ------------------------------------------------------------


def route_names(body: dict) -> list[str]:
    return [r["route"]["name"] for r in body["data"]["results"]]


async def test_route_search_ranks_the_relevant_route_first(client) -> None:
    # Was: words matched the parent resource's description too, and results were alphabetical.
    _, body = await call(client, "search_documentation_routes", query="how to deploy an application")
    assert route_names(body)[0] == "Deploying an application"
    assert "Inspect" not in route_names(body)


async def test_route_search_on_skill_without_description(client) -> None:
    # Was: format_card lazy-loaded the skill body and the whole search crashed.
    is_error, body = await call(client, "search_documentation_routes", query="snapshot")
    assert is_error is False
    assert route_names(body) == ["Snapshot tuning"]
    is_error, _ = await call(client, "build_debugging_context", query="snapshot tuning")
    assert is_error is False


async def test_route_search_tag_filter_has_no_duplicate_rows(client) -> None:
    # The docs resource carries both "docs" and "Docs"; joins used to duplicate rows and eat the limit.
    _, body = await call(client, "search_documentation_routes", query="api reference", tag="docs", limit=10)
    names = route_names(body)
    assert len(names) == len(set(names))
    assert {"JSON-RPC API", "Inspect"} <= set(names)


async def test_route_search_section_filter_is_exact(client) -> None:
    _, body = await call(client, "search_documentation_routes", query="api", section="api reference")
    assert set(route_names(body)) == {"JSON-RPC API", "Inspect"}
    _, body = await call(client, "search_documentation_routes", query="api", section="api")
    assert route_names(body) == []


async def test_debugging_context_finds_skills_for_multi_word_queries(client) -> None:
    # Was: the whole query was one ILIKE phrase, so matching_skills was empty.
    _, body = await call(client, "build_debugging_context", query="my token deposit is not showing up")
    assert "Deposit ERC-20 tokens into a Cartesi application" in [s["title"] for s in body["data"]["matching_skills"]]


# --- doc routes listing ---------------------------------------------------------------------


async def test_list_doc_routes_pages_through_everything(client) -> None:
    rid = str(S.RES_EMULATOR)
    _, first = await call(client, "list_resource_doc_routes", resource_id=rid)
    assert len(first["data"]["routes"]) == 25
    assert first["data"]["has_more"] is True
    assert first["data"]["next_offset"] == 25
    _, last = await call(client, "list_resource_doc_routes", resource_id=rid, offset=50, limit=50)
    assert len(last["data"]["routes"]) == 10
    assert last["data"]["has_more"] is False


async def test_list_doc_route_sections(client) -> None:
    _, body = await call(client, "list_doc_route_sections", resource_id=str(S.RES_DOCS))
    assert body["data"]["sections"] == ["API reference", "Assets handling", "Deployment", "Getting started"]


# --- detail, errors -------------------------------------------------------------------------


async def test_lookup_failures_are_error_results(client) -> None:
    for tool, rid, needle in [
        ("get_skill", str(S.RES_DOCS), "is not a skill"),
        ("get_skill", "not-a-uuid", "Invalid resource_id"),
        ("get_article_content", str(S.RES_ARTICLE_LEGACY_TAG_ONLY), "not an article"),
        ("get_resource_detail", str(S.MISSING), "was not found"),
        ("get_repository_sync_status", str(S.RES_DOCS), "is not a repository"),
        ("list_resource_doc_routes", str(S.MISSING), "was not found"),
        ("list_doc_route_sections", "bad", "Invalid resource_id"),
    ]:
        is_error, body = await call(client, tool, resource_id=rid)
        assert is_error is True, tool
        assert body["status"] == "error"
        assert needle in body["summary"], (tool, body["summary"])
        assert body["next_steps"]


async def test_repository_staleness(client) -> None:
    _, never = await call(client, "get_repository_sync_status", resource_id=str(S.RES_CLI_REPO))
    assert never["data"]["last_synced_at"] is None
    assert never["data"]["stale"] is True  # never synced
    _, fresh = await call(client, "get_repository_sync_status", resource_id=str(S.RES_EMULATOR))
    assert fresh["data"]["stale"] is False
    _, docs = await call(client, "get_resource_detail", resource_id=str(S.RES_DOCS))
    assert docs["data"]["freshness"]["stale"] is None  # documentation is never synced


async def test_detail_reports_route_count(client) -> None:
    _, body = await call(client, "get_resource_detail", resource_id=str(S.RES_EMULATOR))
    assert body["data"]["route_count"] == 60
    assert len(body["data"]["routes"]) == 60
    assert body["data"]["routes_truncated"] is False


async def test_counts_add_up_by_displayed_kind(client) -> None:
    # Was: flag counts double-counted multi-flag resources and missed tag-only articles.
    _, body = await call(client, "summarize_knowledge_base")
    counts = body["data"]["summary"]
    assert counts["total_resources"] == 10
    assert (counts["repositories"], counts["documentation"], counts["articles"], counts["skills"], counts["other"]) == (3, 1, 3, 2, 1)
    assert counts["total_doc_routes"] == 6 + 1 + 60


async def test_taxonomy_lists_used_titles_once(client) -> None:
    _, body = await call(client, "get_knowledge_taxonomy")
    tags = body["data"]["tags"]
    assert [t.lower() for t in tags].count("docs") == 1
    assert "doc_s" not in tags  # attached to nothing
    assert body["data"]["sources"] == ["community", "core contributors"]


# --- resources ------------------------------------------------------------------------------


async def test_doc_route_resource(client) -> None:
    # Was: crashed for every route (MissingGreenlet).
    body = await read(client, f"cartesi://docs/routes/{S.ROUTE_JSONRPC}")
    assert body["route"]["name"] == "JSON-RPC API"
    assert body["resource"]["title"] == "Cartesi Rollups Documentation"
    assert body["resource"]["route_count"] == 6


async def test_docs_resource_accepts_every_documentation_resource(client) -> None:
    # Was: refused resources labelled "repository" even though cards advertised the docs URI.
    body = await read(client, f"cartesi://docs/{S.RES_EMULATOR}")
    assert body["title"] == "machine-emulator"
    with pytest.raises(MCPError) as err:
        await read(client, f"cartesi://docs/{S.RES_NODE_REPO}")
    assert err.value.code == -32602
    assert "not a documentation resource" in err.value.message


async def test_resource_not_found_errors_carry_the_reason(client) -> None:
    for uri, needle in [
        (f"cartesi://resources/{S.MISSING}", "was not found"),
        ("cartesi://resources/not-a-uuid", "Invalid resource_id"),
        (f"cartesi://skills/{S.RES_DOCS}", "is not a skill"),
        (f"cartesi://repositories/{S.RES_DOCS}", "is not a repository"),
    ]:
        with pytest.raises(MCPError) as err:
            await read(client, uri)
        assert err.value.code == -32602, uri
        assert needle in err.value.message, (uri, err.value.message)


async def test_collections_decode_percent_encoding(client) -> None:
    # Was: the raw segment "core%20contributors" was matched, so the main source looked empty.
    body = await read(client, "cartesi://collections/source/core%20contributors")
    assert body["source"] == "core contributors"
    assert body["count"] == 7
    body = await read(client, "cartesi://collections/tag/Docs")
    assert [i["title"] for i in body["items"]] == ["Cartesi Rollups Documentation"]


async def test_skills_catalog_and_health(client) -> None:
    body = await read(client, "cartesi://skills")
    assert body["count"] == 2 and body["has_more"] is False
    health = await read(client, "cartesi://health")
    assert health["content_policy"]["inline_bodies"] == ["skills", "articles"]


async def test_skill_and_article_resources(client) -> None:
    skill = await read(client, f"cartesi://skills/{S.RES_SKILL_DEBUG}")
    assert skill["skill_content"]["body"].startswith("# Debug")
    article = await read(client, f"cartesi://articles/{S.RES_ARTICLE_FLAG_ONLY}")
    assert "order book" in article["article_content"]["body"]
