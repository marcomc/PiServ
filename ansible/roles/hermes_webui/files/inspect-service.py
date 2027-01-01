"""Verify the effective process and the owner of the private HTTP endpoint."""

import os
import socket
import struct
import subprocess
import sys
from pathlib import Path


def main_pid(unit):
    return int(
        subprocess.check_output(
            ["systemctl", "show", unit, "--property=MainPID", "--value"], text=True
        ).strip()
    )


def owns_listener(process, port):
    sockets = set()
    for fd in (process / "fd").iterdir():
        try:
            sockets.add(os.readlink(fd))
        except FileNotFoundError:
            continue
    for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        columns = line.split()
        host, number = columns[1].split(":")
        if columns[3] != "0A" or int(number, 16) != port:
            continue
        if socket.inet_ntoa(struct.pack("=I", int(host, 16))) == "127.0.0.1":
            return f"socket:[{columns[9]}]" in sockets
    return False


def mounts_current(process, home, managed, workspace):
    """Match both the read-only flag and the source inode across mount namespaces."""
    mounts = {}
    for line in (process / "mountinfo").read_text().splitlines():
        fields = line.split()
        mounts[fields[4]] = fields[5].split(",")
    if managed:
        policy = Path(managed) / "config.yaml"
        if not os.path.samefile(policy, process / "root" / str(policy).lstrip("/")):
            return False
    for source, target in ((workspace, "workspace/AGENTS.md"),):
        if not source:
            continue
        dest = str(home / target)
        if "ro" not in mounts.get(dest, []):
            return False
        if not os.path.samefile(source, process / "root" / dest.lstrip("/")):
            return False
    return True


def inspect(unit, root, port, user, require_listener, home, config, workspace):
    pid = main_pid(unit)
    if pid <= 1:
        return "inactive"
    process = Path("/proc") / str(pid)
    if process.owner() != user:
        raise SystemExit("Unexpected WebUI process identity")
    expected = (root / ".env").read_bytes().splitlines()
    active = (process / "environ").read_bytes().split(b"\0")
    if not expected or any(line not in active for line in expected):
        return "stale"
    if not mounts_current(process, home, config, workspace):
        return "stale"
    if require_listener and not owns_listener(process, port):
        return "waiting"
    if pid != main_pid(unit):
        return "waiting"
    return "current"


if __name__ == "__main__":
    service, directory, bind_port, runtime_user, mode, agent_home, managed, policy = (
        sys.argv[1:]
    )
    print(
        inspect(
            service,
            Path(directory),
            int(bind_port),
            runtime_user,
            mode == "listener",
            Path(agent_home),
            managed,
            policy,
        )
    )
