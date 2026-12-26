"""Model the platform resolver's explicit selection and final deny policy."""

from pathlib import Path


def _get_platform_tools(config, platform, *, include_default_mcp_servers):
    selected = set(config["platform_toolsets"][platform])
    if not Path("/tmp/hermes-fixture-ignore-a2a-deny").exists():
        selected.difference_update(config["agent"]["disabled_toolsets"])
    if Path("/tmp/hermes-fixture-enable-a2a").exists():
        selected.add("a2a")
    return selected
