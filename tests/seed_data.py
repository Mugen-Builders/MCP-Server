"""Deterministic knowledge-base fixture for tests.

Creates the schema from the ORM models and inserts a small, realistic data set
that exercises every resource kind, the tag/source filters, doc routes and the
edge cases the knowledge tools must handle (an article flagged only by
`is_article`, a legacy article flagged only by a tag, a repository that was
never synced, a resource with no flags).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.db.base import Base
from src.db.models import Article, DocRoute, Repository, Resource, ResourceTag, Skill, Source, Tag


def _id(n: int) -> uuid.UUID:
    return uuid.UUID(f"00000000-0000-4000-8000-{n:012d}")


ADMIN = _id(999)
T0 = datetime(2026, 1, 5, 12, 0, 0)

SRC_CORE = _id(1)
SRC_COMMUNITY = _id(2)

TAG_DOCS = _id(11)
TAG_TUTORIAL = _id(12)
TAG_SDK = _id(13)
TAG_ROLLUPS = _id(14)
TAG_ARTICLE = _id(15)
TAG_BLOG = _id(16)
TAG_NODE = _id(17)
TAG_DEPOSITS = _id(18)

RES_DOCS = _id(101)
RES_NODE_REPO = _id(102)
RES_CLI_REPO = _id(103)
RES_ARTICLE_TAGGED = _id(104)
RES_ARTICLE_FLAG_ONLY = _id(105)
RES_ARTICLE_LEGACY_TAG_ONLY = _id(106)
RES_SKILL_DEPOSIT = _id(107)
RES_SKILL_DEBUG = _id(108)
RES_DISCORD = _id(109)

ROUTE_INSTALL = _id(201)
ROUTE_CREATE = _id(202)
ROUTE_JSONRPC = _id(203)
ROUTE_INSPECT = _id(204)
ROUTE_DEPLOY = _id(205)
ROUTE_ERC20 = _id(206)

MISSING = _id(777)

SOURCES = [
    Source(id=SRC_CORE, title="core contributors", created_at=T0, created_by=ADMIN),
    Source(id=SRC_COMMUNITY, title="community", created_at=T0, created_by=ADMIN),
]

TAGS = [
    Tag(id=TAG_DOCS, title="docs", created_at=T0, created_by=ADMIN),
    Tag(id=TAG_TUTORIAL, title="tutorial", created_at=T0, created_by=ADMIN),
    Tag(id=TAG_SDK, title="sdk", created_at=T0, created_by=ADMIN),
    Tag(id=TAG_ROLLUPS, title="rollups", created_at=T0, created_by=ADMIN),
    Tag(id=TAG_ARTICLE, title="article", created_at=T0, created_by=ADMIN),
    Tag(id=TAG_BLOG, title="blog", created_at=T0, created_by=ADMIN),
    Tag(id=TAG_NODE, title="node", created_at=T0, created_by=ADMIN),
    Tag(id=TAG_DEPOSITS, title="deposits", created_at=T0, created_by=ADMIN),
]


def _res(rid, title, url, source, minute, description=None, **flags):
    return Resource(
        id=rid,
        title=title,
        description=description,
        url=url,
        source_id=source,
        created_at=T0.replace(minute=minute),
        created_by=ADMIN,
        is_repository=flags.get("repo", False),
        is_documentation=flags.get("docs", False),
        is_article=flags.get("article", False),
        is_skill=flags.get("skill", False),
    )


RESOURCES = [
    _res(
        RES_DOCS,
        "Cartesi Rollups Documentation",
        "https://docs.cartesi.io/cartesi-rollups/2.0/",
        SRC_CORE,
        1,
        "Official documentation for Cartesi Rollups: build, deploy and interact with applications.",
        docs=True,
    ),
    _res(
        RES_NODE_REPO,
        "rollups-node",
        "https://github.com/cartesi/rollups-node",
        SRC_CORE,
        2,
        "Reference implementation of the Cartesi Rollups Node.",
        repo=True,
    ),
    _res(RES_CLI_REPO, "Cartesi CLI", "https://github.com/cartesi/cli", SRC_CORE, 3, None, repo=True),
    _res(
        RES_ARTICLE_TAGGED,
        "Understanding vouchers and notices",
        "https://cartesi.io/blog/vouchers-and-notices",
        SRC_COMMUNITY,
        4,
        "How Cartesi applications produce outputs and how vouchers are executed on the base layer.",
        article=True,
    ),
    _res(
        RES_ARTICLE_FLAG_ONLY,
        "Building a token exchange on Cartesi",
        "https://cartesi.io/blog/token-exchange",
        SRC_COMMUNITY,
        5,
        None,
        article=True,
    ),
    _res(
        RES_ARTICLE_LEGACY_TAG_ONLY,
        "Cartesi devlog 12",
        "https://cartesi.io/blog/devlog-12",
        SRC_CORE,
        6,
        "Monthly development update.",
    ),
    _res(
        RES_SKILL_DEPOSIT,
        "Deposit ERC-20 tokens into a Cartesi application",
        "https://github.com/Mugen-Builders/cartesi-skills/deposit-erc20",
        SRC_CORE,
        7,
        "Step-by-step procedure for depositing ERC-20 tokens through the portal.",
        skill=True,
    ),
    _res(
        RES_SKILL_DEBUG,
        "Debug a Cartesi application",
        "https://github.com/Mugen-Builders/cartesi-skills/debug",
        SRC_CORE,
        8,
        None,
        skill=True,
    ),
    _res(RES_DISCORD, "Cartesi Discord", "https://discord.gg/cartesi", SRC_COMMUNITY, 9, "Community chat."),
]

REPOSITORY_ROWS = [
    Repository(id=_id(301), resource_id=RES_NODE_REPO, last_synced_at=datetime(2026, 2, 1, 9, 30, 0)),
    Repository(id=_id(302), resource_id=RES_CLI_REPO, last_synced_at=None),
]

ARTICLE_ROWS = [
    Article(
        id=_id(401),
        resource_id=RES_ARTICLE_TAGGED,
        body="Vouchers are outputs that the application contract executes after the claim is accepted.",
        year_published=2025,
        last_updated_at=datetime(2026, 3, 1, 0, 0, 0),
    ),
    Article(
        id=_id(402),
        resource_id=RES_ARTICLE_FLAG_ONLY,
        body="This article walks through an order book that settles token deposits and withdrawals.",
        year_published=2026,
        last_updated_at=None,
    ),
]

SKILL_ROWS = [
    Skill(
        id=_id(501),
        resource_id=RES_SKILL_DEPOSIT,
        body="# Deposit ERC-20\n\n1. Approve the ERC20Portal.\n2. Call depositErc20Tokens.\n3. Check the input in the node.",
        last_updated_at=datetime(2026, 4, 1, 0, 0, 0),
    ),
    Skill(
        id=_id(502),
        resource_id=RES_SKILL_DEBUG,
        body="# Debug\n\nRead the node logs, then inspect the application state with the inspect endpoint.",
        last_updated_at=None,
    ),
]

RESOURCE_TAGS = [
    (601, RES_DOCS, TAG_DOCS),
    (602, RES_DOCS, TAG_ROLLUPS),
    (603, RES_NODE_REPO, TAG_NODE),
    (604, RES_NODE_REPO, TAG_ROLLUPS),
    (605, RES_CLI_REPO, TAG_SDK),
    (606, RES_ARTICLE_TAGGED, TAG_ARTICLE),
    (607, RES_ARTICLE_FLAG_ONLY, TAG_TUTORIAL),
    (608, RES_ARTICLE_LEGACY_TAG_ONLY, TAG_BLOG),
    (609, RES_SKILL_DEPOSIT, TAG_DEPOSITS),
    (610, RES_SKILL_DEPOSIT, TAG_TUTORIAL),
    (611, RES_SKILL_DEBUG, TAG_TUTORIAL),
]

DOC_ROUTES = [
    (ROUTE_INSTALL, "Installation", "Getting started", "https://docs.cartesi.io/cartesi-rollups/2.0/development/installation/", "Install the Cartesi CLI and its requirements."),
    (ROUTE_CREATE, "Create an application", "Getting started", "https://docs.cartesi.io/cartesi-rollups/2.0/development/creating-an-application/", "Scaffold an application from a template."),
    (ROUTE_JSONRPC, "JSON-RPC API", "API reference", "https://docs.cartesi.io/cartesi-rollups/2.0/api-reference/jsonrpc/", "Query inputs, outputs and reports from the node."),
    (ROUTE_INSPECT, "Inspect", "API reference", "https://docs.cartesi.io/cartesi-rollups/2.0/api-reference/inspect/", None),
    (ROUTE_DEPLOY, "Deploying an application", "Deployment", "https://docs.cartesi.io/cartesi-rollups/2.0/deployment/", "Deploy an application to a live chain."),
    (ROUTE_ERC20, "ERC-20 deposits", "Assets handling", "https://docs.cartesi.io/cartesi-rollups/2.0/development/asset-handling/", "Deposit ERC-20 tokens through the portal."),
]


async def reset_and_seed(engine: AsyncEngine) -> None:
    """Drop and recreate every table, then insert the fixture rows."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    from sqlalchemy.ext.asyncio import async_sessionmaker

    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        session.add_all(SOURCES + TAGS)
        await session.flush()
        session.add_all(RESOURCES)
        await session.flush()
        session.add_all(REPOSITORY_ROWS + ARTICLE_ROWS + SKILL_ROWS)
        session.add_all(ResourceTag(id=_id(n), resource_id=r, tag_id=t) for n, r, t in RESOURCE_TAGS)
        session.add_all(
            DocRoute(
                id=rid,
                resource_id=RES_DOCS,
                name=name,
                section=section,
                url=url,
                description=desc,
                created_at=T0,
                created_by=ADMIN,
            )
            for rid, name, section, url, desc in DOC_ROUTES
        )
        await session.commit()
    async with engine.connect() as conn:
        await conn.execute(text("ANALYZE"))


# --- Edge cases found in review (applied by the test suite on top of the base seed) ---

TAG_DOCS_UPPER = _id(19)  # same title as "docs" in another case
TAG_UNUSED = _id(20)  # attached to nothing
RES_EMULATOR = _id(110)  # flagged repository AND documentation
ROUTE_ON_SKILL = _id(207)  # a route whose parent is a skill with no description
EXTRA_ROUTE_IDS = [_id(220 + n) for n in range(60)]


async def seed_edge_cases(engine: AsyncEngine) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        session.add_all(
            [
                Tag(id=TAG_DOCS_UPPER, title="Docs", created_at=T0, created_by=ADMIN),
                Tag(id=TAG_UNUSED, title="doc_s", created_at=T0, created_by=ADMIN),
            ]
        )
        session.add(
            _res(
                RES_EMULATOR,
                "machine-emulator",
                "https://github.com/cartesi/machine-emulator",
                SRC_CORE,
                10,
                "The Cartesi Machine emulator: a RISC-V machine with deterministic execution.",
                repo=True,
                docs=True,
            )
        )
        await session.flush()
        # Synced yesterday relative to the test run, so it is never stale.
        synced = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
        session.add(Repository(id=_id(303), resource_id=RES_EMULATOR, last_synced_at=synced))
        session.add(ResourceTag(id=_id(612), resource_id=RES_DOCS, tag_id=TAG_DOCS_UPPER))
        session.add(
            DocRoute(
                id=ROUTE_ON_SKILL,
                resource_id=RES_SKILL_DEBUG,
                name="Snapshot tuning",
                section="Troubleshooting",
                url="https://github.com/Mugen-Builders/cartesi-skills/debug#snapshots",
                description=None,
                created_at=T0,
                created_by=ADMIN,
            )
        )
        # A large documentation resource for paging: 60 routes in section "Reference".
        session.add_all(
            DocRoute(
                id=rid,
                resource_id=RES_EMULATOR,
                name=f"Machine API {n:02d}",
                section="Reference",
                url=f"https://docs.cartesi.io/machine/api/{n:02d}",
                description=None,
                created_at=T0,
                created_by=ADMIN,
            )
            for n, rid in enumerate(EXTRA_ROUTE_IDS)
        )
        await session.commit()
