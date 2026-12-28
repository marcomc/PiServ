#!/usr/bin/env python3
"""Temporarily allow the Hermes group to publish a PM generation."""

import grp
import hashlib
import os
from pathlib import Path
import sys

from stat import S_ISDIR, S_IMODE


def main():
    home, checkout = map(Path, sys.argv[1:3])
    action, group_id = sys.argv[3], grp.getgrnam(sys.argv[4]).gr_gid
    if not home.is_absolute() or not checkout.is_absolute() or ".." in home.parts:
        raise ValueError("Invalid PM path")
    key = hashlib.sha256(str(checkout).encode()).hexdigest()[:16]
    path = home / "installs" / key / "environments"
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if not S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_gid != group_id:
            raise ValueError("Unsafe PM environments directory")
        mode = S_IMODE(info.st_mode)
        if action == "grant" and mode == 0o750:
            os.fchmod(fd, 0o770)
        elif action == "revoke" and mode in (0o750, 0o770):
            os.fchmod(fd, 0o750)
        else:
            raise ValueError("Unexpected PM access state")
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
