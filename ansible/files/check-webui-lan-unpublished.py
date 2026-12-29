"""Refuse WebUI retirement while the local Caddy configuration routes to it."""

import json
import ipaddress
import struct
import os
from pathlib import Path
import subprocess
import sys
import urllib.request
import urllib.parse


def routes_to_webui(value):
    """Inspect Caddy's loaded JSON for upstreams using the WebUI port."""
    if isinstance(value, dict):
        if value.get("handler") == "reverse_proxy":
            if "dynamic_upstreams" in value or not isinstance(value.get("upstreams"), list):
                raise ValueError("Dynamic or missing Caddy upstreams cannot be verified")
            if any(not isinstance(upstream, dict) or "dial" not in upstream
                   for upstream in value["upstreams"]):
                raise ValueError("Unrecognized Caddy upstream")
        if "dial" in value:
            dial = value["dial"]
            if not isinstance(dial, str) or not dial or any(c in dial for c in "{}%/ "):
                raise ValueError("Unrecognized Caddy upstream")
            try:
                parsed = urllib.parse.urlsplit("tcp://" + dial)
                if not parsed.hostname or parsed.port is None or parsed.username or parsed.password:
                    raise ValueError
                if parsed.port == 8787:
                    return True
            except ValueError as exc:
                raise ValueError("Unrecognized Caddy upstream") from exc
        return any(routes_to_webui(item) for item in value.values())
    if isinstance(value, list):
        return any(routes_to_webui(item) for item in value)
    return False


def network_sockets(net_directory):
    """List TCP listeners and unconnected UDP sockets in a network namespace."""
    listeners = {}
    for name in ("tcp", "tcp6", "udp", "udp6"):
        table = net_directory / name
        if name.endswith("6") and not table.exists():
            continue
        for line in table.read_text().splitlines()[1:]:
            columns = line.split()
            if len(columns) < 10:
                raise ValueError("Cannot interpret TCP listener inventory")
            if columns[3] != ("0A" if name.startswith("tcp") else "07"):
                continue
            address, port = columns[1].split(":")
            if int(port, 16):
                listeners["socket:[" + columns[9] + "]"] = (name, address, int(port, 16))
    return listeners


def socket_address(family, encoded):
    """Decode the native-endian addresses reported by Linux procfs."""
    width = 32 if family.endswith("6") else 8
    if len(encoded) != width:
        raise ValueError("Invalid listener address")
    raw = b"".join(struct.pack("=I", int(encoded[i:i + 8], 16))
                   for i in range(0, width, 8))
    return ipaddress.ip_address(raw)


def tailscale_listener_sockets(proc_root):
    """Find listeners owned by tailscaled on its verified Tailscale interface."""
    try:
        info = subprocess.run(
            ["/usr/bin/systemctl", "show", "tailscaled.service",
             "--property=ActiveState,MainPID,ControlGroup"],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if info.returncode:
        return set()
    unit = dict(line.split("=", 1) for line in info.stdout.splitlines() if "=" in line)
    if unit.get("ActiveState") != "active" or not unit.get("ControlGroup"):
        return set()
    try:
        pid = int(unit.get("MainPID", "0"))
        if pid <= 1:
            return set()
        process = proc_root / str(pid)
        executable = process / "exe"
        approved_paths = ("/usr/sbin/tailscaled", "/usr/bin/tailscaled",
                          "/usr/local/sbin/tailscaled", "/usr/local/bin/tailscaled")
        if not any(Path(path).exists() and os.path.samefile(executable, path) for path in approved_paths):
            return set()
        info = executable.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            return set()
        if "0::" + unit["ControlGroup"] not in (process / "cgroup").read_text().splitlines():
            return set()
        link = subprocess.run(
            ["/usr/sbin/ip", "-json", "address", "show", "dev", "tailscale0"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        if link.returncode:
            return set()
        devices = json.loads(link.stdout)
        if (not isinstance(devices, list) or len(devices) != 1
                or devices[0].get("ifname") != "tailscale0" or "UP" not in devices[0].get("flags", [])):
            return set()
        addresses = {ipaddress.ip_address(item["local"]) for item in devices[0].get("addr_info", [])}
        sockets = set()
        for fd in (process / "fd").iterdir():
            try:
                sockets.add(os.readlink(fd))
            except FileNotFoundError:
                continue
        return {inode for inode, (family, host, port) in network_sockets(process / "net").items()
                if inode in sockets and port == 443
                and socket_address(family, host) in addresses
                and not socket_address(family, host).is_unspecified}
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return set()


def check_caddy_listeners(primary, proc_root=Path("/proc")):
    """Reject other Caddy listeners and authenticate the managed admin socket."""
    listeners = network_sockets(proc_root / "net")
    active = primary.get("ActiveState") == "active"
    try:
        pid = int(primary.get("MainPID", "0")) if active else 0
    except ValueError as exc:
        raise ValueError("Invalid Caddy process identity") from exc
    if active and (pid <= 1 or not primary.get("ControlGroup")):
        raise ValueError("Missing Caddy process identity")
    managed_sockets = set()
    found_managed = False
    for process in proc_root.iterdir():
        if not process.name.isdecimal():
            continue
        try:
            comm = (process / "comm").read_text().strip()
        except FileNotFoundError:
            continue
        try:
            executable = os.readlink(process / "exe")
        except FileNotFoundError:
            if comm == "caddy":
                raise ValueError("Cannot inspect Caddy executable")
            continue
        except PermissionError:
            if comm == "caddy":
                raise ValueError("Cannot inspect Caddy executable")
            continue
        if comm != "caddy" and Path(executable.removesuffix(" (deleted)")).name != "caddy":
            continue
        try:
            sockets = set()
            for fd in (process / "fd").iterdir():
                try:
                    sockets.add(os.readlink(fd))
                except FileNotFoundError:
                    continue
            process_listeners = network_sockets(process / "net")
            owned = sockets.intersection(process_listeners)
            if int(process.name) != pid:
                if owned:
                    raise ValueError("An unrelated Caddy process owns a network listener")
                continue
            if not os.path.samefile(process / "exe", "/usr/bin/caddy"):
                raise ValueError("The Caddy service executable is unrecognized")
            cgroup = "0::" + primary["ControlGroup"]
            if cgroup not in (process / "cgroup").read_text().splitlines():
                raise ValueError("The Caddy process is outside its service cgroup")
            managed_sockets = owned
            found_managed = True
        except FileNotFoundError as exc:
            raise ValueError("Caddy process changed during listener inspection") from exc
    if active:
        admin = {inode for inode, (family, host, port) in listeners.items()
                 if family == "tcp" and host == "0100007F" and port == 2019}
        if not found_managed or len(admin) != 1 or not admin.issubset(managed_sockets):
            raise ValueError("The Caddy service does not own its loopback admin listener")

    # Only non-loopback HTTPS sockets can expose the LAN endpoint. A wildcard
    # includes LAN even when tailscaled happens to own it.
    candidates = set()
    for inode, (family, host, port) in listeners.items():
        address = socket_address(family, host)
        mapped = getattr(address, "ipv4_mapped", None)
        if port == 443 and not (address.is_loopback or (mapped and mapped.is_loopback)):
            candidates.add(inode)
    unrecognized = candidates - managed_sockets
    if unrecognized:
        unrecognized -= tailscale_listener_sockets(proc_root)
    if unrecognized:
        raise ValueError("An unrecognized process owns a LAN HTTPS listener on port 443")


def current_main_pid():
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", "caddy.service", "--property=MainPID", "--value"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    if result.returncode:
        raise ValueError("Cannot recheck Caddy process identity")
    return result.stdout.strip()


def require_unpublished():
    """Check the packaged Caddy service and its live configuration."""
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", "caddy.service", "caddy-api.service",
         "--property=Id,LoadState,ActiveState,UnitFileState,FragmentPath,DropInPaths,ExecStart,ExecStartPre,ExecStartPost,MainPID,ControlGroup"],
        capture_output=True, text=True, timeout=10, check=False,
    )
    if result.returncode:
        raise ValueError("Cannot inspect Caddy service state")
    records = {}
    for block in result.stdout.strip().split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        records[fields.get("Id")] = fields
    if set(records) != {"caddy.service", "caddy-api.service"}:
        raise ValueError("Cannot identify Caddy services")
    alternate = records["caddy-api.service"]
    if (alternate.get("ActiveState") != "inactive"
            or (alternate.get("LoadState") == "not-found" and alternate.get("UnitFileState") != "")
            or (alternate.get("LoadState") in ("loaded", "masked")
                and alternate.get("UnitFileState") not in ("disabled", "masked"))
            or alternate.get("LoadState") not in ("loaded", "not-found", "masked")):
        raise ValueError("The alternate Caddy service must be inactive and disabled or masked")
    primary = records["caddy.service"]
    if primary.get("LoadState") == "not-found":
        if primary.get("ActiveState") != "inactive" or primary.get("UnitFileState"):
            raise ValueError("Caddy service state is inconsistent")
        check_caddy_listeners(primary)
        return
    if (primary.get("LoadState") != "loaded"
            or primary.get("FragmentPath") not in (
                "/usr/lib/systemd/system/caddy.service", "/lib/systemd/system/caddy.service")
            or primary.get("DropInPaths") != ""
            or primary.get("ExecStartPre") != "" or primary.get("ExecStartPost") != ""):
        raise ValueError("The effective Caddy unit is not the supported packaged service")
    start = primary.get("ExecStart", "")
    allowed = (
        "{ path=/usr/bin/caddy ; argv[]=/usr/bin/caddy run --environ --config /etc/caddy/Caddyfile ; ",
        "{ path=/usr/bin/caddy ; argv[]=/usr/bin/caddy run --environ --config /etc/caddy/Caddyfile --adapter caddyfile ; ",
    )
    if not any(start.startswith(command) for command in allowed) or start.count("{ path=") != 1:
        raise ValueError("The effective Caddy command or configuration path is unsupported")
    # Check the on-disk configuration as well as the running configuration.
    # An inactive service may otherwise republish the listener on its next start.
    config_file = Path("/etc/caddy/Caddyfile")
    if not config_file.is_file():
        raise ValueError("The effective Caddy configuration is unavailable")
    if config_file.exists():
        adapted = subprocess.run(
            ["/usr/sbin/runuser", "-u", "caddy", "--", "/usr/bin/caddy", "adapt",
             "--adapter", "caddyfile", "--config", str(config_file)],
            capture_output=True, text=True, timeout=10, check=False,
        )
        if adapted.returncode or routes_to_webui(json.loads(adapted.stdout)):
            raise ValueError("Withdraw the persisted LAN WebUI route before stopping the listener")
    state = primary.get("ActiveState")
    if state not in ("active", "inactive"):
        raise ValueError("Caddy service state is not stable")
    check_caddy_listeners(primary)
    if state == "inactive":
        return
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open("http://127.0.0.1:2019/config/", timeout=5) as response:
        data = response.read(1048577)
    if len(data) > 1048576:
        raise ValueError("Caddy configuration exceeds the supported size")
    config = json.loads(data)
    if not isinstance(config, dict):
        raise ValueError("Invalid Caddy configuration")
    if routes_to_webui(config):
        raise ValueError("Withdraw the LAN WebUI route with hermes-desktop-https.yml first")
    check_caddy_listeners(primary)
    if current_main_pid() != primary["MainPID"]:
        raise ValueError("Caddy service changed during retirement inspection")


if __name__ == "__main__":
    try:
        require_unpublished()
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
