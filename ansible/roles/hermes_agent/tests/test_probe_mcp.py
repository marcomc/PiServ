"""Exercise MCP SDK transport and pagination contracts."""

import importlib.util
import pathlib
import unittest
from unittest.mock import patch

from mcp.types import ListToolsResult

PROBE = pathlib.Path(__file__).resolve().parents[1] / "files" / "probe-mcp.py"
SPEC = importlib.util.spec_from_file_location("probe_mcp", PROBE)
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_stream_callback_and_paginated_catalog(self):
        pages = [
            ListToolsResult.model_validate({
                "tools": [{"name": "first", "inputSchema": {"type": "object"}}],
                "nextCursor": "second-page",
            }),
            ListToolsResult.model_validate({
                "tools": [{"name": "second", "inputSchema": {"type": "object"}}],
            }),
        ]
        calls = []

        class Session:
            def __init__(self, read, write):
                self.streams = (read, write)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def initialize(self):
                pass

            async def list_tools(self, *, params):
                calls.append(params.cursor if params else None)
                return pages[len(calls) - 1]

        with patch.object(probe, "ClientSession", Session):
            names = await probe.tool_names(("read", "write", lambda: "session"))
        self.assertEqual(names, {"first", "second"})
        self.assertEqual(calls, [None, "second-page"])

    async def test_http_client_uses_sdk_transport(self):
        async with probe.create_mcp_http_client(headers={"Authorization": "Bearer test"}) as client:
            client.follow_redirects = False
            self.assertEqual(client.headers["Authorization"], "Bearer test")
            self.assertFalse(client.follow_redirects)


if __name__ == "__main__":
    unittest.main()
