#!/usr/bin/env python3
"""Read only the messaging settings of the current systemd main process."""

import json
import pathlib
import socket
import struct
import subprocess
import sys


def main():
    """Reject a missing or changing main process during inspection."""
    def main_pid():
        return subprocess.check_output(
            ["systemctl", "show", sys.argv[1], "--property=MainPID", "--value"],
            text=True,
        ).strip()

    pid = main_pid()
    if not pid.isdecimal() or int(pid) <= 1:
        raise SystemExit("Messaging service has no main process")
    raw = pathlib.Path(f"/proc/{pid}/environ").read_bytes()
    keys = {"FASTMCP_HOST", "FASTMCP_PORT", "FASTMCP_STATELESS_HTTP"}
    values = {}
    for entry in raw.split(b"\0"):
        key, separator, value = entry.partition(b"=")
        name = key.decode("ascii", errors="ignore")
        if separator and name in keys:
            values[name] = value.decode("ascii")
    if sys.argv[2:] == ["--require-listener"]:
        port = values.get("FASTMCP_PORT", "")
        if not port.isdecimal() or values.get("FASTMCP_HOST") != "127.0.0.1":
            raise SystemExit("Invalid messaging listener settings")
        sockets = set()
        for descriptor in pathlib.Path(f"/proc/{pid}/fd").iterdir():
            try:
                sockets.add(descriptor.readlink().as_posix())
            except FileNotFoundError:
                continue
        lines = pathlib.Path("/proc/net/tcp").read_text().splitlines()[1:]
        for line in lines:
            fields = line.split()
            address, port_hex = fields[1].split(":")
            host = socket.inet_ntoa(struct.pack("=I", int(address, 16)))
            if (host == "127.0.0.1" and int(port_hex, 16) == int(port)
                    and fields[3] == "0A" and f"socket:[{fields[9]}]" in sockets):
                break
        else:
            raise SystemExit("Messaging main process does not own the loopback listener")
    if main_pid() != pid:
        raise SystemExit("Messaging service changed during inspection")
    print(json.dumps(values))


if __name__ == "__main__":
    main()
