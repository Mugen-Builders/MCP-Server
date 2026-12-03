"""Entry point: `cartesi-mcp` serves the hosted HTTP server; `cartesi-mcp --stdio` runs the local stdio server.

The two modes import different modules: stdio mode never loads the database settings or the knowledge tools.
"""

from __future__ import annotations

import argparse
import logging
import sys

from src.core.config import Settings


def check_settings(settings: Settings) -> None:
    """Refuse to start with a configuration that would reject every request."""
    if settings.app_env == "production" and not settings.extra_allowed_hosts:
        raise SystemExit(
            "APP_ENV=production but EXTRA_ALLOWED_HOSTS is empty: every MCP request would be rejected with "
            "421 Invalid Host header. Set EXTRA_ALLOWED_HOSTS (and EXTRA_ALLOWED_ORIGINS) to the public hostname."
        )


def create_app():
    from src.server.server import build_transport_security, mcp

    # Serve the MCPServer's Starlette app directly so its lifespan runs StreamableHTTPSessionManager.run().
    # Nesting this app under another Starlette app skips that lifespan and breaks MCP HTTP.
    # Stateless: every tool is a pure request/response, so no per-client session is kept in memory and
    # any replica can serve any request.
    return mcp.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=build_transport_security(),
    )


def run_stdio() -> None:
    # stdout carries the MCP protocol: every log line must go to stderr.
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    from src.local.server import build_local_server

    build_local_server().run(transport="stdio")


def run_http() -> None:
    import uvicorn

    from src.core.config import get_settings
    from src.core.logging import configure_logging

    settings = get_settings()
    configure_logging()
    check_settings(settings)
    uvicorn.run(create_app(), host=settings.app_host, port=settings.app_port)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="cartesi-mcp", description="Cartesi MCP server")
    parser.add_argument("--stdio", action="store_true", help="run the local stdio server (no database; local_* tools)")
    args = parser.parse_args(argv)
    if args.stdio:
        run_stdio()
    else:
        run_http()


if __name__ == "__main__":
    main()
