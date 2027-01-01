#!/usr/bin/env python3
"""Verify the isolated Hermes runtime before changing either SSH endpoint."""

import sys
from pathlib import Path

# Use the same native dependency bootstrap as the MCP adapter.
checkout = Path(sys.argv[1])
if (checkout / "hermes_bootstrap.py").is_file():
    sys.path.insert(0, str(checkout))
    import hermes_bootstrap

from hermes_cli.gateway_runtime import discover_gateway_endpoint
from hermes_cli.gateway_client import connect_gateway
from hermes_cli.gateway_chat_view import GatewayChatView
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

if not all(callable(item) for item in (
    discover_gateway_endpoint, connect_gateway,
    GatewayChatView, MCPServer, ToolError,
)):
    raise SystemExit("Required Hermes Gateway interfaces are unavailable")
