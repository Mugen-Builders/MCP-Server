"""The local (stdio) server: the Cartesi tools, stack resources and prompts, plus local_* tools. No database.

Start it with `cartesi-mcp --stdio` (or `uvx --from <package> cartesi-mcp --stdio`). Knowledge tools stay on the
hosted server: connect both.
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from src.local import tools as local_tools
from src.server.catalog import local_instructions
from src.server.prompts import cartesi_prompts
from src.server.resources import stack_resources
from src.server.tools import cartesi as cartesi_tools
from src.stacks.registry import load_stacks

NAME = "Cartesi MCP Server (local)"


def build_local_server() -> MCPServer:
    load_stacks()  # fail fast on a broken manifest
    server = MCPServer(NAME, instructions=local_instructions())
    cartesi_tools.register(server)
    local_tools.register(server)
    stack_resources.register(server)
    cartesi_prompts.register(server)
    return server
