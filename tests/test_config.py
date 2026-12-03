"""Settings and database URL handling."""

from __future__ import annotations

import pytest

from src.core.config import Settings, normalize_database_url_for_async, split_asyncpg_url
from src.main import check_settings
from tests.conftest import TEST_DATABASE_URL, requires_db


def test_scheme_and_sslmode_are_normalized() -> None:
    assert normalize_database_url_for_async("postgres://u:p@h:5432/db?sslmode=require") == (
        "postgresql+asyncpg://u:p@h:5432/db?ssl=require"
    )


def test_libpq_only_options_are_translated() -> None:
    url, args = split_asyncpg_url(
        "postgresql+asyncpg://u:p@h/db?ssl=require&channel_binding=require&connect_timeout=7&application_name=mcp&x=1"
    )
    assert url == "postgresql+asyncpg://u:p@h/db?ssl=require&x=1"
    assert args == {"timeout": 7.0, "server_settings": {"application_name": "mcp"}}


def test_plain_url_is_unchanged() -> None:
    assert split_asyncpg_url("postgresql+asyncpg://u:p@h/db") == ("postgresql+asyncpg://u:p@h/db", {})


@requires_db
@pytest.mark.anyio
async def test_neon_style_url_connects() -> None:
    # Was: "connect() got an unexpected keyword argument 'channel_binding'" on every query.
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    assert TEST_DATABASE_URL
    raw = TEST_DATABASE_URL + ("&" if "?" in TEST_DATABASE_URL else "?")
    raw += "sslmode=disable&channel_binding=disable&connect_timeout=5&application_name=mcp-test"
    url, args = split_asyncpg_url(Settings(DATABASE_URL=raw).database_url)
    engine = create_async_engine(url, connect_args=args)
    try:
        async with engine.connect() as conn:
            name = (await conn.execute(text("SELECT current_setting('application_name')"))).scalar_one()
    finally:
        await engine.dispose()
    assert name == "mcp-test"


def test_production_without_hosts_refuses_to_start() -> None:
    with pytest.raises(SystemExit, match="EXTRA_ALLOWED_HOSTS"):
        check_settings(Settings(APP_ENV="production", EXTRA_ALLOWED_HOSTS=""))
    check_settings(Settings(APP_ENV="production", EXTRA_ALLOWED_HOSTS="mcp.example.org"))
    check_settings(Settings(APP_ENV="development", EXTRA_ALLOWED_HOSTS=""))
