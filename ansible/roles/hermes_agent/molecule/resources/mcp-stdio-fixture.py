#!/usr/bin/env python3
"""Minimal stdio MCP server that checks the child environment."""

import json
import os
import sys

if (
    sys.argv[1:] != ["mcp-serve"]
    or os.environ.get("HOME") != "/var/tmp/hermes-mcp-stdio-fixture"
    or os.environ.get("HERMES_HOME") != "/var/tmp/hermes-mcp-stdio-fixture/hermes"
    or "MCP_FIXTURE_SECRET" in os.environ
):
    sys.exit(1)

TOOLS = (
    "conversations_list", "conversation_get", "messages_read", "events_poll",
    "events_wait", "messages_send", "channels_list", "permissions_list_open",
    "permissions_respond",
)

for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    if request["method"] == "initialize":
        result = {
            "protocolVersion": request["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fixture", "version": "1"},
        }
    elif request["method"] == "tools/list":
        result = {"tools": [{"name": name, "inputSchema": {"type": "object"}} for name in TOOLS]}
    else:
        raise ValueError("Unexpected MCP method")
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
