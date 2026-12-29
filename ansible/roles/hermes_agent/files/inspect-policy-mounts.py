"""Compare the running service generation and mounts with the managed runtime."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path


def main_pid(unit):
    return int(
        subprocess.check_output(
            ["systemctl", "show", unit, "--property=MainPID", "--value"], text=True
        ).strip()
    )


def unifi_access(process, mode):
    """Compare the live mount view and check access without reading secrets."""
    directory = Path("/etc/unifi-network-mcp")
    visible = process / "root/etc/unifi-network-mcp"
    if mode == "disabled":
        return not directory.exists() or not directory.samefile(visible)
    if mode != "enabled":
        raise ValueError("Invalid UniFi credential policy")
    if not directory.samefile(visible):
        return False
    launcher = Path("/usr/local/bin/unifi-network-mcp")
    info = launcher.lstat()
    if not (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == 0
        and stat.S_IMODE(info.st_mode) == 0o755
        and info.st_nlink == 1
        and os.path.samestat(
            info, (process / "root/usr/local/bin" / launcher.name).lstat()
        )
        and b"# Credential probe v1" in launcher.read_bytes().splitlines()[:3]
    ):
        raise SystemExit(
            "Reinstall the managed UniFi launcher before starting the Gateway"
        )

    # The UniFi integration requires Debian 13. Enter only the mount namespace,
    # then switch to the service identity before executing the launcher.
    status = (process / "status").read_text().splitlines()
    identity = {line.split(":")[0]: line.split()[1:] for line in status if ":" in line}
    uid, gid = (int(identity[field][1]) for field in ("Uid", "Gid"))
    groups = [int(value) for value in identity["Groups"]]

    def enter_gateway():
        with (process / "ns/mnt").open("rb") as namespace:
            os.setns(namespace.fileno(), os.CLONE_NEWNS)
        os.setgroups(groups)
        os.setgid(gid)
        os.setuid(uid)

    probe = subprocess.run(
        [launcher, "--check-credentials"],
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        preexec_fn=enter_gateway,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=False,
    )
    if probe.returncode or probe.stdout != b"credentials-ok\n":
        raise SystemExit("Gateway cannot read a required UniFi credential")
    return True


def inspect(unit, user, generation, python, unifi, bindings):
    pid = main_pid(unit)
    if pid <= 1:
        return "inactive"
    process = Path("/proc") / str(pid)
    if process.owner() != user:
        raise SystemExit("Unexpected Hermes service identity")
    expected = f"HERMES_AGENT_RUNTIME_GENERATION={generation}".encode()
    if expected not in (process / "environ").read_bytes().split(b"\0"):
        return "stale"
    if python and (process / "cmdline").read_bytes().split(b"\0", 1)[0] != os.fsencode(
        python
    ):
        return "stale"
    mounts = {}
    for line in (process / "mountinfo").read_text().splitlines():
        fields = line.split()
        mounts[fields[4]] = fields[5].split(",")
    for binding in bindings:
        dest, src = binding["destination"], binding["source"]
        if "ro" not in mounts.get(dest, []):
            return "stale"
        if not os.path.samefile(src, process / "root" / dest.lstrip("/")):
            return "stale"
    if unifi and not unifi_access(process, unifi):
        return "stale"
    return "current" if pid == main_pid(unit) else "waiting"


if __name__ == "__main__":
    print(inspect(*sys.argv[1:], json.load(sys.stdin)))
