"""Select one host-local credential and publish its matching systemd environment."""

import fcntl
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import time
from pathlib import Path


def private(path):
    """Refuse to replace aliases and credentials outside administrator control."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != 0
        or info.st_gid != 0
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        raise ValueError(
            f"{path.name} must be a private root-owned regular file (0600)"
        )
    return path.read_bytes()


def publish(path, content, directory):
    """Publish without ever exposing staging content to the runtime user."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staged:
        temp = Path(staged.name)
        try:
            staged.write(content)
            staged.flush()
            os.fsync(staged.fileno())
            temp.replace(path)
            os.fsync(directory)
        finally:
            temp.unlink(missing_ok=True)


def lock(directory, timeout=5.0):
    """Bound contention without unlinking or stealing another process's lock."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError("WebUI credential writer is busy") from None
            time.sleep(0.05)


def reconcile(root, *, check, rotate, password, environment):
    """Serialize competing first installs and rotations under one exclusive lock."""
    if root.resolve(strict=True) != root:
        raise ValueError("Noncanonical credential directory")
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid or info.st_mode & 0o022:
            raise ValueError("Unsafe credential directory")
        lock(directory)
        target, env = root / ".hermes-webui-password", root / ".env"
        previous, current = private(target), private(env)
        if previous is None and current is not None and not rotate:
            raise ValueError(
                "Missing WebUI password state. Explicit recovery is required."
            )
        if previous is not None and not rotate:
            selected = previous.removesuffix(b"\n")
        else:
            selected = (password or secrets.token_urlsafe(33)).encode()
        if not re.fullmatch(rb"[A-Za-z0-9._~+/=-]+", selected):
            raise ValueError(
                "An empty or invalid WebUI password requires explicit rotation."
            )
        rendered = (
            (environment.rstrip() + "\nHERMES_WEBUI_PASSWORD=").encode()
            + selected
            + b"\n"
        )
        replace = previous is None or (
            rotate and previous.removesuffix(b"\n") != selected
        )
        if not check:
            if replace:
                publish(target, selected + b"\n", directory)
            if rendered != current:
                publish(env, rendered, directory)
        return replace or rendered != current
    finally:
        os.close(directory)


if __name__ == "__main__":
    try:
        changed = reconcile(Path(sys.argv[1]), **json.load(sys.stdin))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    print("changed" if changed else "current")
