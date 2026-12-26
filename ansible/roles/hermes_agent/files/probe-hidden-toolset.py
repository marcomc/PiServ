#!/usr/bin/env python3
"""Verify the hidden a2a deny rule using the installed Hermes platform resolver."""

import copy
import json


def verify(config, resolve):
    """Check the effective policy and a non-persistent opt-in counterfactual."""
    disabled = config.get("agent", {}).get("disabled_toolsets")
    cli = config.get("platform_toolsets", {}).get("cli")
    if not isinstance(disabled, list) or "a2a" not in disabled or not isinstance(cli, list):
        raise ValueError("Missing explicit a2a deny policy or CLI selection")

    def effective(candidate):
        return resolve(candidate, "cli", include_default_mcp_servers=False)

    if "a2a" in effective(config):
        raise ValueError("a2a is enabled in the effective CLI selection")
    opted_in = copy.deepcopy(config)
    if "a2a" not in opted_in["platform_toolsets"]["cli"]:
        opted_in["platform_toolsets"]["cli"].append("a2a")
    opted_in["agent"]["disabled_toolsets"] = [name for name in disabled if name != "a2a"]
    if "a2a" not in effective(opted_in):
        raise ValueError("Cannot establish a2a resolver behavior")
    denied = copy.deepcopy(opted_in)
    denied["agent"]["disabled_toolsets"] = disabled
    if "a2a" in effective(denied):
        raise ValueError("The a2a deny policy does not override explicit opt-in")


def main():
    """Use the same merged configuration and resolver as the Hermes CLI."""
    from hermes_cli.config import load_config
    from tools.toolsets import _get_platform_tools

    verify(load_config(), _get_platform_tools)
    print(json.dumps({"a2a_disabled": True}))


if __name__ == "__main__":
    main()
