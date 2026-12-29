#!/usr/bin/env python3
"""Exercise the UniFi probe without a controller or MCP installation."""

import asyncio
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

PROBE = Path(__file__).resolve().parents[1] / "roles/unifi_network_mcp/files/probe-network.py"
SPEC = importlib.util.spec_from_file_location("unifi_probe", PROBE)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class ProbeTests(unittest.TestCase):
    """Check read-only and deletion-preview paths."""

    def test_inventory_and_optional_preview(self):
        for preview in (False, True):
            with self.subTest(preview=preview):
                calls = []

                async def fake_call(_session, name, arguments):
                    calls.append((name, arguments))
                    if name == "unifi_disrupt":
                        return {
                            "requires_confirmation": True,
                            "resource_id": "test-network",
                            "preview_token": "fixture",
                        }
                    return {
                        "devices": [],
                        "clients": [],
                        "networks": [{"purpose": "corporate", "_id": "test-network"}],
                    }

                with patch.object(MODULE, "call", fake_call):
                    asyncio.run(MODULE.verify(None, preview))
                self.assertEqual(len(calls), 4 if preview else 3)
                self.assertTrue(all(name == "unifi_read" for name, _ in calls[:3]))
                if preview:
                    self.assertIs(calls[-1][1]["arguments"]["confirm"], False)
                    self.assertEqual(calls[-1][1]["arguments"]["network_id"], "test-network")

    def test_invalid_inventory_and_preview_fail(self):
        async def invalid_inventory(_session, _name, _arguments):
            return {"devices": None}

        with patch.object(MODULE, "call", invalid_inventory):
            with self.assertRaises(RuntimeError):
                asyncio.run(MODULE.verify(None, False))

        async def invalid_preview(_session, name, _arguments):
            if name == "unifi_disrupt":
                return {"requires_confirmation": True, "resource_id": "other"}
            return {
                "devices": [],
                "clients": [],
                "networks": [{"purpose": "corporate", "_id": "test-network"}],
            }

        with patch.object(MODULE, "call", invalid_preview):
            with self.assertRaises(RuntimeError):
                asyncio.run(MODULE.verify(None, True))


if __name__ == "__main__":
    unittest.main()
