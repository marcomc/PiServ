"""Model the platform resolver's explicit selection and final deny policy."""

from pathlib import Path


def get_all_toolsets():
    return dict.fromkeys((
        "hermes-cli", "file", "memory", "skills", "terminal", "cronjob", "web",
        "delegation", "browser", "code_execution", "session_search", "a2a",
    ))


def _get_platform_tools(config, platform, *, include_default_mcp_servers):
    selected = set(config.get("platform_toolsets", {}).get(platform, []))
    if "hermes-cli" in selected:
        selected.remove("hermes-cli")
        selected.update(("file", "memory", "skills", "terminal", "cronjob", "web", "delegation"))
    if not Path("/tmp/hermes-fixture-ignore-a2a-deny").exists():
        selected.difference_update(config.get("agent", {}).get("disabled_toolsets", []))
    if Path("/tmp/hermes-fixture-enable-a2a").exists():
        selected.add("a2a")
    return selected
