"""Resolve effective CLI toolsets with the installed Hermes implementation."""

import importlib
import json
from pathlib import Path

checkout = Path(__file__).resolve().parent
if (checkout / "hermes_bootstrap.py").is_file():
    importlib.import_module("hermes_bootstrap")

from hermes_cli.config import load_config
from tools.toolsets import _get_platform_tools, get_all_toolsets


def resolve():
    """Return the native selection and names that cannot be resolved."""
    config = load_config()
    platforms = config.get("platform_toolsets") or {}
    agent = config.get("agent") or {}
    if not isinstance(platforms, dict) or not isinstance(agent, dict):
        raise ValueError("Invalid platform_toolsets or agent configuration")
    selected = platforms.get("cli")
    disabled = agent.get("disabled_toolsets") or []
    if isinstance(selected, str):
        from hermes_cli.toolset_validation import parse_platform_toolsets_value
        selected = parse_platform_toolsets_value(selected)
        if selected is None:
            raise ValueError("Invalid CLI toolset list")
    if isinstance(disabled, str):
        from agent.skill_utils import parse_config_string_list
        disabled = parse_config_string_list(disabled)
    if not isinstance(selected, (list, type(None))) or not isinstance(disabled, list):
        raise ValueError("CLI and disabled toolsets must be lists")
    if not all(isinstance(name, str) for name in (selected or []) + disabled):
        raise ValueError("Toolset names must be strings")
    known = set(get_all_toolsets()) | set(config.get("mcp_servers") or {}) | {"hermes"}
    return {
        "tools": sorted(_get_platform_tools(config, "cli", include_default_mcp_servers=True)),
        "unknown": sorted(set((selected or []) + disabled) - known),
    }


if __name__ == "__main__":
    print(json.dumps(resolve()))
