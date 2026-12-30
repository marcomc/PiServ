"""Fail closed before starting a service if native managed policy is unavailable."""

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path


SYSTEM_YAML = Path("/usr/lib/python3/dist-packages/yaml")


def validate_system_yaml(package):
    """Require a root-controlled Debian PyYAML package."""
    for path in (*reversed(package.parents), package, *package.rglob("*")):
        info = path.lstat()
        if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
            raise ValueError("Untrusted system PyYAML")
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ValueError("Invalid system PyYAML package")
        if path in package.parents or path == package:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("Invalid system PyYAML directory")
    if not (package / "__init__.py").is_file():
        raise ValueError("Missing system PyYAML package")


def load_system_yaml():
    """Load only Debian's PyYAML, without adding dist-packages to sys.path."""
    package = SYSTEM_YAML
    validate_system_yaml(package)
    spec = importlib.util.spec_from_file_location(
        "yaml", package / "__init__.py", submodule_search_locations=[str(package)]
    )
    if spec is None or spec.loader is None:
        raise ValueError("Cannot load system PyYAML")
    module = importlib.util.module_from_spec(spec)
    sys.modules["yaml"] = module
    spec.loader.exec_module(module)
    return module


def trusted_policy(directory, group, name="config.yaml"):
    """Authenticate root-owned ancestors and the private policy file."""
    if directory.resolve() != directory:
        raise ValueError("Noncanonical managed directory")
    for path in (directory, *directory.parents):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("Untrusted managed directory")
    fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and info.st_gid == group
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o640
        ):
            raise ValueError("Untrusted managed configuration")
        return stream.read()


def contains(actual, expected):
    """Require each managed leaf, including exact list values."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and contains(actual[key], value) for key, value in expected.items()
        )
    return type(actual) is type(expected) and actual == expected


def check_selection(config, allowed, denied, plugin_toolsets=()):
    """Keep built-in restrictions while allowing independently configured MCPs."""
    cli = config.get("platform_toolsets", {}).get("cli")
    servers = config.get("mcp_servers", {})
    if not isinstance(cli, list) or not all(isinstance(item, str) for item in cli):
        raise ValueError("Invalid CLI toolset selection")
    if not isinstance(servers, dict) or set(cli) & set(denied):
        raise ValueError("Denied toolset selected")
    if any(not isinstance(name, str) for name in plugin_toolsets) or (
        set(plugin_toolsets) & (set(allowed) | set(servers))
    ):
        raise ValueError("Plugin toolset collides with a managed toolset or MCP server")
    if set(servers) & (set(allowed) | set(denied)):
        raise ValueError("MCP name collides with a built-in toolset")
    if set(cli) & set(servers):
        raise ValueError("Remove MCP names from platform_toolsets.cli")
    if set(cli) - set(allowed) - set(plugin_toolsets) - {"no_mcp"}:
        raise ValueError("Unknown toolset selected")


def check_user_config(home):
    """Reject unreadable or malformed user configuration before Hermes can fall back."""
    import yaml

    path = home / "config.yaml"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or (
            info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 16777216
        ):
            raise ValueError("Invalid writable configuration")
        data = yaml.safe_load(stream)
    if not isinstance(data, dict):
        raise ValueError("User configuration must be a mapping")


def main():
    """Verify the installed Hermes loader actually applies the managed layer."""
    import grp

    yaml = load_system_yaml()

    directory = Path(sys.argv[1])
    if os.environ.get("HERMES_MANAGED_DIR") != str(directory):
        raise ValueError("Managed directory environment mismatch")
    check_user_config(Path(os.environ["HERMES_HOME"]))
    raw = trusted_policy(directory, grp.getgrnam(sys.argv[2]).gr_gid)
    policy = yaml.safe_load(raw)
    if not isinstance(policy, dict) or not all(
        key in policy for key in ("agent", "memory", "skills")
    ) or "platform_toolsets" in policy:
        raise ValueError("Incomplete managed policy")
    # The script lives in the root-owned checkout, alongside hermes_cli.
    from hermes_cli.config import load_config
    from hermes_cli.managed_scope import apply_managed_overlay, load_managed_config

    if load_managed_config(strict=True) != policy:
        raise ValueError("Native managed policy was not loaded")
    expected = apply_managed_overlay({}, strict=True)
    effective = load_config()
    if not expected or not contains(effective, expected):
        raise ValueError("Native managed policy is not effective")
    # Explicit selection is reserved for built-ins. An empty MCP selection
    # lets Hermes include every enabled configured server by default.
    selection = json.loads(trusted_policy(directory, grp.getgrnam(sys.argv[2]).gr_gid, "tool-policy.json"))
    allowed, denied = selection["allowed"], selection["denied"]
    auth_required = selection.get("dashboard_auth_required")
    if not isinstance(auth_required, bool):
        raise ValueError("Invalid managed dashboard authentication policy")
    if auth_required:
        auth = policy.get("dashboard", {}).get("basic_auth", {})
        if not isinstance(auth, dict) or not all(
            isinstance(auth.get(key), str) and auth[key] for key in ("username", "password_hash", "secret")
        ) or not isinstance(auth.get("session_ttl_seconds"), int) or not 60 <= auth["session_ttl_seconds"] <= 86400:
            raise ValueError("Required dashboard authentication is incomplete")
    if any(policy.get(section, {}).get(field) is not True for section, field in (
        ("memory", "write_approval"), ("skills", "write_approval"), ("skills", "guard_agent_created")
    )):
        raise ValueError("Required managed security settings are incomplete")
    if not isinstance(allowed, list) or not isinstance(denied, list) or (
        not all(isinstance(item, str) for item in allowed + denied)
        or set(allowed) & set(denied)
        or policy.get("agent", {}).get("disabled_toolsets") != denied
    ):
        raise ValueError("Invalid managed tool policy")
    from hermes_cli.plugins import discover_plugins, get_plugin_toolsets

    discover_plugins()
    plugin_toolsets = [entry[0] for entry in get_plugin_toolsets()]
    check_selection(effective, allowed, denied, plugin_toolsets)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Never print config values, which can include dashboard credentials.
        sys.exit(
            "Hermes managed policy validation failed. Check policy permissions, "
            "native overlay support and platform_toolsets.cli. Remove MCP names "
            "from the CLI list to allow all enabled servers."
        )
