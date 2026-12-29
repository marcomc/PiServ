"""Verify Network MCP inventory and optional deletion preview without changes."""

import asyncio
import json
import os
import sys


async def call(session, name, arguments):
    """Return structured MCP data and reject tool errors."""
    result = await session.call_tool(name, arguments)
    if result.is_error:
        raise RuntimeError(f"{name} returned a tool error")
    data = result.structured_content
    if data is None:
        data = json.loads(result.content[0].text)
    if not isinstance(data, dict) or data.get("success") is not True:
        raise RuntimeError(f"{name} did not succeed")
    return data


async def verify(session, preview_delete):
    """Read live inventory and optionally request an unconfirmed deletion preview."""
    inventories = {}
    for tool, field, arguments in (
        ("unifi_list_devices", "devices", {}),
        ("unifi_list_clients", "clients", {"limit": 10}),
        ("unifi_list_networks", "networks", {}),
    ):
        response = await call(session, "unifi_read", {"tool": tool, "arguments": arguments})
        inventories[field] = response[field]
        if not isinstance(inventories[field], list):
            raise RuntimeError(f"Invalid {field} inventory")
    if not preview_delete:
        return
    networks = [
        n for n in inventories["networks"]
        if n.get("purpose") in {"corporate", "guest", "vlan-only"} and n.get("_id")
    ]
    if not networks:
        raise RuntimeError("No eligible network for a deletion preview")
    network_id = networks[0]["_id"]
    preview = await call(
        session, "unifi_disrupt",
        {"tool": "unifi_delete_network",
         "arguments": {"network_id": network_id, "confirm": False}},
    )
    if not (
        preview.get("requires_confirmation") is True
        and preview.get("resource_id") == network_id
        and bool(preview.get("preview_token"))
    ):
        raise RuntimeError("Deletion preview did not match the selected network")


async def main():
    """Connect to the installed server and verify the requested policy."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    if len(sys.argv) != 2 or sys.argv[1] not in {"true", "false"}:
        raise ValueError("Expected true or false for deletion preview")
    params = StdioServerParameters(command="/usr/local/bin/unifi-network-mcp")
    with open(os.devnull, "w", encoding="utf-8") as error_log:
        async with stdio_client(params, errlog=error_log) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                await verify(session, sys.argv[1] == "true")
                print("Live inventory verification succeeded")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=120))
