from __future__ import annotations

import asyncio
import importlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import text
from starlette.requests import Request
from starlette.responses import JSONResponse

from src.core.config import Settings, get_settings
from src.db.session import SessionLocal
from src.domain.resource_service import ResourceService
from src.server.catalog import hosted_instructions
from src.stacks.registry import load_stacks

logger = logging.getLogger(__name__)
settings = get_settings()

READY_TIMEOUT_SECONDS = 3

_DEV_ALLOWED_HOSTS = [
    "localhost",
    "127.0.0.1",
    # Browsers and clients send Host with port (e.g. localhost:8008); bare localhost does not match.
    "localhost:*",
    "127.0.0.1:*",
]

_DEV_ALLOWED_ORIGINS = [
    "http://localhost",
    "http://127.0.0.1",
    # MCP Inspector and other local UIs use an explicit port (e.g. :6274).
    "http://localhost:*",
    "http://127.0.0.1:*",
]

def build_transport_security(app_settings: Settings | None = None) -> TransportSecuritySettings:
    """DNS-rebinding protection for the HTTP transport (hosts/origins allowlist).

    In production the localhost entries are dropped: they have no legitimate use there, and
    http://localhost:* in allowed_origins would let any local web page call the production server.
    """
    s = app_settings or settings
    production = s.app_env == "production"
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=([] if production else _DEV_ALLOWED_HOSTS) + s.extra_allowed_hosts,
        allowed_origins=([] if production else _DEV_ALLOWED_ORIGINS) + s.extra_allowed_origins,
    )


# Fails fast if any stack manifest, lock or upstream file is invalid: a broken manifest never reaches users.
load_stacks()

mcp = MCPServer(settings.app_name, instructions=hosted_instructions())

@mcp.custom_route("/health", methods=["GET"])
async def _health(_request: Request) -> JSONResponse:
    """Liveness: the process is serving HTTP. Does not touch the database."""
    return JSONResponse({"status": "ok"})


@mcp.custom_route("/ready", methods=["GET"])
async def _ready(_request: Request) -> JSONResponse:
    """Readiness: the database answers a trivial query within READY_TIMEOUT_SECONDS."""
    try:
        async with asyncio.timeout(READY_TIMEOUT_SECONDS):
            async with SessionLocal() as session:
                await session.execute(text("SELECT 1"))
    except Exception as exc:  # report, never raise: this is a probe
        logger.warning("Readiness check failed: %s", type(exc).__name__)
        return JSONResponse({"status": "unavailable", "database": "unreachable"}, status_code=503)
    return JSONResponse({"status": "ok", "database": "ok"})


@asynccontextmanager
async def resource_service() -> AsyncIterator[ResourceService]:
    async with SessionLocal() as session:
        yield ResourceService(session)


# Registration order is the order clients list tools, resources and prompts in. Knowledge modules register on
# this hosted server when imported; the Cartesi modules are database-free and also serve the local stdio server.
importlib.import_module("src.server.resources.resources")
importlib.import_module("src.server.tools.knowledge")
importlib.import_module("src.server.tools.cartesi").register(mcp)
importlib.import_module("src.server.resources.stack_resources").register(mcp)
importlib.import_module("src.server.prompts.prompts")
importlib.import_module("src.server.prompts.cartesi_prompts").register(mcp)

logger.info("MCP server initialized: %s", settings.app_name)
