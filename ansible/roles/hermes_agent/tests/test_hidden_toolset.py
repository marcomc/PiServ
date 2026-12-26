"""Tests for the hidden a2a runtime policy probe."""

import copy
import importlib.util
from pathlib import Path
import unittest

HELPER = Path(__file__).resolve().parents[1] / "files/probe-hidden-toolset.py"
SPEC = importlib.util.spec_from_file_location("probe_hidden_toolset", HELPER)
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)


def resolve(config, platform, *, include_default_mcp_servers):
    """Model the final deny step in Hermes' platform resolver."""
    assert not include_default_mcp_servers
    return set(config["platform_toolsets"][platform]) - set(config["agent"]["disabled_toolsets"])


class HiddenToolsetTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "platform_toolsets": {"cli": ["memory", "skills"]},
            "agent": {"disabled_toolsets": ["a2a", "web"]},
        }

    def test_denial_is_effective_and_configuration_is_unchanged(self):
        original = copy.deepcopy(self.config)
        PROBE.verify(self.config, resolve)
        self.assertEqual(self.config, original)

    def test_requires_explicit_deny(self):
        self.config["agent"]["disabled_toolsets"].remove("a2a")
        with self.assertRaisesRegex(ValueError, "Missing explicit"):
            PROBE.verify(self.config, resolve)

    def test_rejects_effective_leak(self):
        with self.assertRaisesRegex(ValueError, "enabled in the effective"):
            PROBE.verify(self.config, lambda *_args, **_kwargs: {"a2a"})

    def test_rejects_ineffective_deny(self):
        def ignore_deny(config, platform, **_kwargs):
            return set(config["platform_toolsets"][platform])

        with self.assertRaisesRegex(ValueError, "does not override"):
            PROBE.verify(self.config, ignore_deny)

    def test_requires_resolver_to_recognize_opt_in(self):
        with self.assertRaisesRegex(ValueError, "Cannot establish"):
            PROBE.verify(self.config, lambda *_args, **_kwargs: set())


if __name__ == "__main__":
    unittest.main()
