"""Shared test setup.

Settings and the SQLAlchemy engine are created at import time, so the environment is
fixed here before any `src.*` module is imported.

Database-backed tests need a disposable Postgres: set TEST_DATABASE_URL (it is reset and
seeded from tests/seed_data.py). Without it those tests are skipped; everything else runs
with no network and no database.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
# Never let a developer's .env point the tests at a real database.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL or "postgresql+asyncpg://test:test@127.0.0.1:9/unused"
os.environ.setdefault("APP_ENV", "test")
os.environ.pop("EXTRA_ALLOWED_HOSTS", None)
os.environ.pop("EXTRA_ALLOWED_ORIGINS", None)

# Import the hosted server before any test module imports a tool submodule directly: the server registers its
# modules in a fixed order, and a submodule imported first would enter that sequence mid-way.
import src.server.server  # noqa: E402, F401

requires_db = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
async def seeded_db():
    """Reset and seed the test database once per session."""
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    from sqlalchemy.ext.asyncio import create_async_engine

    from tests import seed_data

    engine = create_async_engine(TEST_DATABASE_URL)
    try:
        await seed_data.reset_and_seed(engine)
        await seed_data.seed_edge_cases(engine)
    finally:
        await engine.dispose()
    return seed_data


@pytest.fixture
async def client(seeded_db):
    """In-process MCP client (2026-07-28 era) against the real server and the seeded DB."""
    from mcp.client import Client

    from src.db.session import engine
    from src.server.server import mcp

    await engine.dispose()
    async with Client(mcp) as c:
        yield c
    # Pooled asyncpg connections are bound to the test's event loop.
    await engine.dispose()


@pytest.fixture
async def offline_client():
    """In-process MCP client for tools that need no database."""
    from mcp.client import Client

    from src.server.server import mcp

    async with Client(mcp) as c:
        yield c
