"""Read-only MCP discovery using the installed Hermes SDK."""

import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.types import PaginatedRequestParams


async def tool_names(streams):
    """Read every page of the tool catalog, rejecting repeated cursors."""
    # Older HTTP transports also return a session-ID callback.
    async with ClientSession(*streams[:2]) as session:
        await session.initialize()
        names, seen, cursor = set(), set(), None
        while True:
            params = PaginatedRequestParams(cursor=cursor) if cursor else None
            result = await session.list_tools(params=params)
            names.update(tool.name for tool in result.tools)
            # The SDK exposes this as nextCursor or next_cursor by version.
            cursor = result.model_dump(by_alias=True).get("nextCursor")
            if not cursor:
                return names
            if cursor in seen:
                raise RuntimeError("Repeated MCP cursor")
            seen.add(cursor)


async def main():
    """Discover the requested endpoint without calling any tools."""
    if sys.argv[1] == "unifi":
        params = StdioServerParameters(command="/usr/local/bin/unifi-network-mcp", args=[])
        async with stdio_client(params) as streams:
            names = await tool_names(streams)
        if not {"unifi_tool_index", "unifi_read"} <= names:
            raise RuntimeError("Incomplete UniFi Network MCP catalog")
    elif sys.argv[1] == "bridge":
        # The SDK builds a restricted child environment. Hermes needs its
        # runtime home to select the installed package manager environment.
        child_env = {key: os.environ[key] for key in ("HOME", "HERMES_HOME") if key in os.environ}
        params = StdioServerParameters(command=sys.argv[2], args=["mcp-serve"], env=child_env)
        async with stdio_client(params) as streams:
            names = await tool_names(streams)
        required = {
            "conversations_list", "conversation_get", "messages_read",
            "events_poll", "events_wait", "messages_send", "channels_list",
            "permissions_list_open", "permissions_respond",
        }
        if not required <= names:
            raise RuntimeError("Incomplete messaging MCP catalog")
    elif sys.argv[1] in {"http", "bridge-http"}:
        headers = {}
        if sys.argv[1] == "http":
            headers["Authorization"] = f"Bearer {os.environ[sys.argv[3]]}"
        async with create_mcp_http_client(headers=headers) as client:
            client.follow_redirects = False
            async with streamable_http_client(sys.argv[2], http_client=client) as streams:
                names = await tool_names(streams)
        if not names:
            raise RuntimeError("Empty HTTP MCP catalog")
        if sys.argv[1] == "bridge-http" and not {
            "conversations_list", "messages_read", "messages_send",
            "events_poll", "events_wait", "permissions_respond",
        } <= names:
            raise RuntimeError("Incomplete HTTP messaging catalog")
    else:
        raise ValueError("Unknown probe mode")
    print(f"MCP discovery succeeded: {len(names)} tools")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=60))
