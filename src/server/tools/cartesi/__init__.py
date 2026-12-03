"""Cartesi tools: prepare commands, requests and payloads for the user's machine; never execute or sign.

Every fact comes from the stack manifests (`src.stacks`). This package does not touch the database, so the local
stdio server registers it too.
"""

from __future__ import annotations

from src.server.tools.cartesi import (
    cli_tools,
    codec_tools,
    contract_tools,
    node_tools,
    output_tools,
    sequencer_tools,
    stack_tools,
    withdrawal_tools,
)

_MODULES = (stack_tools, cli_tools, contract_tools, output_tools, withdrawal_tools, node_tools, codec_tools, sequencer_tools)


def register(server) -> None:
    for module in _MODULES:
        module.register(server)
