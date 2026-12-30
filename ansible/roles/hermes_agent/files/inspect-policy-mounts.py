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


def holds_generation(process, venv):
    """Match the PM lease of the running process, not its shared Python executable."""
    generation = Path(venv).parent
    leases = generation.parent.parent / "leases" / "environments" / generation.name
    for fd in (process / "fd").iterdir():
        try:
            if fd.readlink().parent == leases:
                return True
        except FileNotFoundError:
            continue  # Short-lived descriptors may disappear between listing and reading.
    return False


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
    if bindings.get("user_venv") and not holds_generation(process, bindings["user_venv"]):
        return "stale"
    mounts = {}
    for line in (process / "mountinfo").read_text().splitlines():
        fields = line.split()
        mounts[fields[4]] = fields[5].split(",")
    managed_dir = bindings["managed_dir"]
    environ = (process / "environ").read_bytes().split(b"\0")
    if os.fsencode("HERMES_MANAGED_DIR=" + managed_dir) not in environ:
        return "stale"
    # The user configuration must remain writable, and cannot be a file bind.
    config = bindings["home"] + "/config.yaml"
    if config in mounts:
        return "stale"
    for restricted in bindings["inaccessible_paths"]:
        visible = process / "root" / restricted.lstrip("/")
        if os.path.exists(restricted):
            try:
                if os.path.samefile(restricted, visible):
                    return "stale"
            except FileNotFoundError:
                pass
    for binding in bindings["bindings"]:
        dest, src = binding["destination"], binding["source"]
        if "ro" not in mounts.get(dest, []):
            return "stale"
        if not os.path.samefile(src, process / "root" / dest.lstrip("/")):
            return "stale"
    return "current" if pid == main_pid(unit) else "waiting"


if __name__ == "__main__":
    print(inspect(*sys.argv[1:], json.load(sys.stdin)))
