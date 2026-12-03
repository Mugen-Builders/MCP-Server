"""Tool groups and server instructions, shared by the hosted (HTTP) and local (stdio) servers.

The Cartesi part of the instructions is generated from the stack manifests at startup, so supported versions,
ports and deployment facts in the instructions cannot drift from what the tools use.
"""

from __future__ import annotations

from src.stacks.registry import default_stack, load_stacks

KNOWLEDGE_GROUPS: dict[str, list[str]] = {
    "orientation": ["summarize_knowledge_base", "get_knowledge_taxonomy"],
    "skills": ["list_skills", "get_skill"],
    "articles": ["list_articles", "get_article_content"],
    "search": ["search_knowledge_resources", "search_documentation_routes", "build_debugging_context"],
    "detail": [
        "get_resource_detail",
        "list_resource_doc_routes",
        "list_doc_route_sections",
        "list_resources_for_tag",
        "list_resources_for_source",
        "get_repository_sync_status",
    ],
    "content": ["fetch_resource_content"],
}

CARTESI_GROUPS: dict[str, list[str]] = {
    "cartesi_stack": ["detect_cartesi_stack"],
    "cartesi_cli": ["prepare_cartesi_command"],
    "cartesi_contracts": ["prepare_contract_call", "prepare_output_execution", "prepare_emergency_withdrawal"],
    "cartesi_node": ["build_jsonrpc_request", "prepare_inspect_request", "prepare_node_deployment"],
    "cartesi_codec": ["encode_input", "decode_payload"],
    "cartesi_sequencer": ["sequencer_build_userop", "sequencer_submission_plan", "sequencer_devnet_plan", "explain_sequencer_error"],
}

LOCAL_GROUPS: dict[str, list[str]] = {
    "local": [
        "local_detect_stack",
        "local_node_query",
        "local_get_output_proof",
        "local_inspect",
        "local_decode_input",
        "local_sequencer_status",
    ],
}

HOSTED_GROUPS: dict[str, list[str]] = {**KNOWLEDGE_GROUPS, **CARTESI_GROUPS}
LOCAL_SERVER_GROUPS: dict[str, list[str]] = {**CARTESI_GROUPS, **LOCAL_GROUPS}


def cartesi_instructions(local: bool = False) -> str:
    stacks = load_stacks()
    cur = default_stack()
    m = cur.manifest
    devnet = m.devnet
    legacy = [s for s in stacks.values() if s.status == "legacy"]
    with_code = [cur.chain_name(c) for c in cur.chains_with_code("InputBox") if c != devnet.chain_id]
    listed_no_code = [cur.chain_name(c) for c in cur.chains_listed_without_code("InputBox")]
    lines = [
        "## Cartesi stacks",
        f"Default stack: {cur.id} ({m.title}). "
        + (f"Legacy: {', '.join(f'{s.id} ({s.manifest.title})' for s in legacy)}. " if legacy else "")
        + "Any other version is unsupported: tell the user to upgrade "
        f"(`{m.cli.install}`). Ask for `cartesi --version` and call detect_cartesi_stack; pass its stack id as `stack`.",
        f"- Devnet: `cartesi run` serves everything on http://{devnet.host}:{devnet.port} "
        f"({', '.join(p for k, p in devnet.service_paths.items() if k in ('anvil', 'rpc', 'inspect'))}) and deploys the app. "
        "Prefer `cartesi send` / `cartesi deposit` there (prepare_cartesi_command).",
        f"- Live chains: prepare_contract_call builds raw cast commands; contracts of {cur.id} have code on "
        f"{', '.join(with_code) or 'no live chain'}"
        + (f" and none on {', '.join(listed_no_code)} (listed by the release, not deployed)." if listed_no_code else "."),
        f"- Deployment: {m.deploy.live_command} (prepare_node_deployment). " + (m.deprecations[0].what + " is a deprecated no-op." if m.deprecations else ""),
        "- Outputs: prepare_output_execution; node API: build_jsonrpc_request; inspect: prepare_inspect_request; "
        "foreclosure and withdrawals: prepare_emergency_withdrawal; payloads: encode_input / decode_payload.",
        "- Never ask for, accept or repeat a private key. Devnet commands use unlocked anvil accounts; live-chain commands use a "
        f"cast keystore account (`--account`). Devnet account {cur.account('node_signer').index} is the node's claim signer: never send from it.",
    ]
    if m.sequencer:
        lines.append(f"- App-specific sequencer {m.sequencer.version} ({m.sequencer.status}, public routes only): sequencer_* tools.")
    lines.append("- Reference resources: cartesi://stacks, cartesi://stack/{id}/manifest, /jsonrpc, /contracts/{chain_id}, /abi/{contract}, /cli, /app-guide.")
    if local:
        lines += [
            "",
            "## Local mode",
            "This server runs on the developer's machine. local_* tools read the project and query local services "
            "(loopback only by default); they never sign or send transactions and hold no keys. Knowledge tools live on the "
            "hosted server.",
        ]
    return "\n".join(lines)


KNOWLEDGE_INSTRUCTIONS = """# Cartesi MCP Server

## What This Server Does
Provides curated Cartesi developer knowledge (repositories, documentation, articles, skills, blog posts) and prepares
Cartesi commands for the user's machine. Resources have sources (e.g. 'core contributors', 'community') and tags.

IMPORTANT, content delivery model:
- Skills and articles: the body is stored inline. get_skill / get_article_content return it directly.
- Documentation and repositories: metadata and links only. Fetch `canonical_url` or a route `url` with
  fetch_resource_content (or your own web fetch) for the page body.

## Recommended Agent Flow (Skills-First)
1. summarize_knowledge_base: orientation; counts include skills and articles.
2. list_skills: if the skills count is above 0, find a matching skill first; get_skill returns its body.
3. get_knowledge_taxonomy, then search_knowledge_resources or search_documentation_routes with filters.
4. get_article_content for article bodies; fetch_resource_content only for documentation/repository pages.
For debugging, build_debugging_context combines resources and routes in one call.

## Knowledge resources
cartesi://resources (full catalog with tool groups), cartesi://skills, cartesi://skills/{id}, cartesi://articles/{id},
cartesi://resources/{id}, cartesi://docs/{id}, cartesi://docs/routes/{route_id}.
"""


def hosted_instructions() -> str:
    return KNOWLEDGE_INSTRUCTIONS + "\n" + cartesi_instructions()


def local_instructions() -> str:
    return "# Cartesi MCP Server (local mode)\n\n" + cartesi_instructions(local=True)
