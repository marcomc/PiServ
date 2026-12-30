"""Preserve user configuration while moving legacy MCP entries out of policy."""

import copy
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

import yaml


def migrate(user, legacy, seed, reseed=False, initial=False):
    """Fill missing legacy connectors once, preserving user-owned values."""
    if not isinstance(user, dict) or not isinstance(legacy, dict):
        raise ValueError("Configuration must be a mapping")
    def fill_missing(base, existing):
        merged = copy.deepcopy(existing)
        for key, value in base.items():
            if key not in merged:
                merged[key] = copy.deepcopy(value)
            elif isinstance(value, dict) and isinstance(merged[key], dict):
                merged[key] = fill_missing(value, merged[key])
        return merged

    result = fill_missing(legacy, user) if legacy else copy.deepcopy(user)
    if reseed and not initial:
        servers = result.setdefault("mcp_servers", {})
        if not isinstance(servers, dict):
            raise ValueError("MCP servers must be a mapping")
        servers[seed["ha_name"]] = copy.deepcopy(seed["ha_server"])
        return result
    result = fill_missing(seed.get("defaults", {}), result)
    servers = result.setdefault("mcp_servers", {})
    old = legacy.get("mcp_servers", {})
    if not isinstance(servers, dict) or not isinstance(old, dict):
        raise ValueError("MCP servers must be a mapping")
    for name, value in {**seed["servers"], **old}.items():
        if not isinstance(value, dict):
            raise ValueError("Invalid legacy MCP server")
        if not servers.get(name):
            servers[name] = copy.deepcopy(value)
    # Managed credentials must not be copied into a new user configuration.
    dashboard = result.get("dashboard")
    if isinstance(dashboard, dict):
        dashboard.pop("basic_auth", None)
        if not dashboard:
            result.pop("dashboard")
    platforms = result.setdefault("platform_toolsets", {})
    if not isinstance(platforms, dict):
        raise ValueError("Invalid platform toolsets")
    cli = platforms.setdefault("cli", list(seed["cli"]))
    if not isinstance(cli, list) or not all(isinstance(item, str) for item in cli):
        raise ValueError("Invalid CLI toolsets")
    # Hermes interprets an explicit MCP name in the CLI list as a selection
    # filter. Remove legacy server names so future enabled servers are included.
    # Built-in toolsets remain in the user's selection.
    if set(servers) & set(seed["cli"]):
        raise ValueError("MCP name collides with a built-in toolset")
    cli[:] = [name for name in cli if name not in servers]
    if reseed:
        servers[seed["ha_name"]] = copy.deepcopy(seed["ha_server"])
    return result


def read_user(path):
    if path.resolve() != path or os.geteuid() == 0:
        raise ValueError("Require a canonical path and unprivileged identity")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return b"", None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and info.st_size <= 16777216
            and stat.S_IMODE(info.st_mode) == 0o600
        ):
            raise ValueError("Unsafe user configuration")
        return stream.read(), info


def write_marker(marker, data, expected):
    """Replace an authenticated marker atomically as the runtime identity."""
    with tempfile.NamedTemporaryFile(
        dir=marker.parent, prefix=".hermes-mcp-marker-", delete=False
    ) as staged:
        try:
            staged.write(data)
            staged.flush()
            os.fsync(staged.fileno())
            current, info = read_user(marker)
            if info is None or current != expected:
                raise ValueError("MCP bootstrap marker changed")
            os.replace(staged.name, marker)
        finally:
            Path(staged.name).unlink(missing_ok=True)


def create_marker(marker, data):
    """Create a private receipt without replacing an existing entry."""
    fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def main():
    """Back up exact bytes before replacing the user file, without root writes."""
    path = Path(sys.argv[1])
    marker = path.parent / ".hermes-mcp-bootstrap-v1"
    if sys.argv[2:] == ["--complete-ha-validation"]:
        data, info = read_user(marker)
        if info is None or data != b"ha-validation-pending-v1\n":
            raise ValueError("Expected pending HA validation")
        write_marker(marker, b"completed-v1\n", data)
        print("changed")
        return
    payload = json.load(sys.stdin)
    original, info = read_user(path)
    if info is None and not payload.get("initial", False):
        raise ValueError("Existing user configuration is missing")
    parsed = yaml.safe_load(original)
    if parsed is None and not original.strip():
        user = {}
    elif isinstance(parsed, dict):
        user = parsed
    else:
        raise ValueError("User configuration must be a YAML mapping")
    result = (user if payload.get("verify_only", False) else
              migrate(user, payload["legacy"], payload["seed"], payload.get("reseed", False),
                      initial=payload.get("initial", False)))
    preferences = payload.get("preferences")
    preference_marker = path.parent / ".hermes-user-preferences-v1"
    seed_preferences = False
    if preferences is not None:
        receipt, receipt_info = read_user(preference_marker)
        if receipt_info is not None and receipt != b"completed-v1\n":
            raise ValueError("Interrupted or invalid user preference bootstrap")
        seed_preferences = receipt_info is None
        if seed_preferences:
            result = copy.deepcopy(result)
            for section, values in preferences.items():
                current = result.setdefault(section, {})
                if not isinstance(current, dict):
                    raise ValueError(f"Invalid user preference section: {section}")
                for key, value in values.items():
                    current.setdefault(key, copy.deepcopy(value))
    ha_name = payload["seed"].get("ha_name")
    initially_seeded = (
        not payload.get("verify_only", False)
        and bool(ha_name)
        and bool(payload["seed"].get("servers", {}).get(ha_name))
        and not bool(user.get("mcp_servers", {}).get(ha_name))
        and not bool(payload["legacy"].get("mcp_servers", {}).get(ha_name))
        and bool(result.get("mcp_servers", {}).get(ha_name))
    )
    marker_data, marker_info = read_user(marker)
    if marker_info is not None and marker_data == b"pending-v1\n":
        raise ValueError("Interrupted MCP bootstrap requires recovery")
    if marker_info is not None and marker_data not in (b"completed-v1\n", b"ha-validation-pending-v1\n"):
        raise ValueError("Invalid MCP bootstrap marker")
    if marker_info is None and not payload.get("initial", False) and not payload.get("reseed", False):
        raise ValueError("MCP bootstrap marker missing; restore it or explicitly reseed")
    needs_validation = (
        marker_data == b"ha-validation-pending-v1\n"
        or initially_seeded
        or (payload.get("reseed", False) and bool(result.get("mcp_servers", {}).get(ha_name)))
    )
    pending_data = b"ha-validation-pending-v1\n"
    if result == user and marker_info is not None:
        if seed_preferences:
            if "--check" in sys.argv[2:]:
                print("changed-ha-pending" if needs_validation else "changed")
                return
            create_marker(preference_marker, b"completed-v1\n")
        if needs_validation and marker_data != pending_data:
            if "--check" in sys.argv[2:]:
                print("changed-ha-pending")
            else:
                write_marker(marker, pending_data, marker_data)
                print("changed-ha-pending")
        else:
            print("current-ha-pending" if needs_validation else "changed" if seed_preferences else "current")
        return
    if "--check" in sys.argv[2:]:
        print("changed-ha-pending" if needs_validation else "changed")
        return
    if seed_preferences:
        create_marker(preference_marker, b"pending-v1\n")
    if marker_info is not None and needs_validation and marker_data != pending_data:
        write_marker(marker, pending_data, marker_data)
    if marker_info is None:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(b"pending-v1\n")
            stream.flush()
            os.fsync(stream.fileno())
    if info is not None:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix="config.yaml.pre-overlay-", delete=False
        ) as backup:
            backup.write(original)
            backup.flush()
            os.fsync(backup.fileno())
    data = yaml.safe_dump(result, sort_keys=False).encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staged:
        try:
            staged.write(data)
            staged.flush()
            os.fsync(staged.fileno())
            current, current_info = read_user(path)
            if current != original or (
                info is not None
                and (current_info is None or not os.path.samestat(info, current_info))
            ) or (info is None and current_info is not None):
                raise ValueError("User configuration changed during migration")
            os.replace(staged.name, path)
        finally:
            Path(staged.name).unlink(missing_ok=True)
    if marker_info is None:
        write_marker(marker, pending_data if needs_validation else b"completed-v1\n", b"pending-v1\n")
    if seed_preferences:
        write_marker(preference_marker, b"completed-v1\n", b"pending-v1\n")
    print("changed-ha-pending" if needs_validation else "changed")


if __name__ == "__main__":
    main()
