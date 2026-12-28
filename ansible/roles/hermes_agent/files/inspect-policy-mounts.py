"""Compare the running service generation and mounts with the managed runtime."""

import json
import os
import subprocess
import sys
from pathlib import Path


def main_pid(unit):
    return int(
        subprocess.check_output(
            ["systemctl", "show", unit, "--property=MainPID", "--value"], text=True
        ).strip()
    )


def inspect(unit, user, generation, python, bindings):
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
    return "current" if pid == main_pid(unit) else "waiting"


if __name__ == "__main__":
    print(inspect(*sys.argv[1:], json.load(sys.stdin)))
