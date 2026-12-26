#!/usr/bin/env python3
"""Reconcile PM ownership without following links from runtime-writable state."""

import contextlib
import grp
import hashlib
import os
import pathlib
import pwd
import re
import stat
import sys

DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


@contextlib.contextmanager
def directory(path):
    """Open every absolute path component without following symbolic links."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Invalid absolute directory: {path}")
    fd = os.open("/", DIRECTORY_FLAGS)
    try:
        for component in path.parts[1:]:
            next_fd = os.open(component, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


def reconcile(fd, uid, gid, mode, recursive, apply):
    """Inspect or change an already-open inode and optionally its descendants."""
    info = os.fstat(fd)
    is_dir = stat.S_ISDIR(info.st_mode)
    if not is_dir and not stat.S_ISREG(info.st_mode):
        raise ValueError("Unexpected PM artifact type")
    if is_dir:
        target_mode = mode
    elif mode == 0o700:
        target_mode = 0o700 if info.st_mode & 0o111 else 0o600
    else:
        target_mode = 0o750 if info.st_mode & 0o111 else 0o640
    needs_change = (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
        uid, gid, target_mode
    )
    if not is_dir and info.st_nlink != 1 and needs_change:
        raise ValueError("Refusing to change a hard-linked PM file")
    changed = needs_change
    if needs_change and apply:
        os.fchown(fd, uid, gid)
        os.fchmod(fd, target_mode)
    if recursive and is_dir:
        for name in os.listdir(fd):
            child = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(child.st_mode):
                continue
            flags = DIRECTORY_FLAGS if stat.S_ISDIR(child.st_mode) else FILE_FLAGS
            child_fd = os.open(name, flags, dir_fd=fd)
            try:
                changed |= reconcile(child_fd, uid, gid, mode, True, apply)
            finally:
                os.close(child_fd)
    return changed


def main():
    """Validate the selected generation and apply only its managed ownership."""
    home, checkout, selected = map(pathlib.Path, sys.argv[1:4])
    uid = pwd.getpwnam(sys.argv[4]).pw_uid
    gid = grp.getgrnam(sys.argv[5]).gr_gid
    key = hashlib.sha256(str(checkout).encode()).hexdigest()[:16]
    state = home / "installs" / key
    generation = selected.parent
    if (selected.name != "venv" or generation.parent != state / "environments"
            or not re.fullmatch(r"[a-f0-9]{32}", generation.name)):
        raise ValueError("Invalid selected PM generation")

    # The installer creates these directories before ownership reconciliation.
    targets = [
        (home / "installs", 0, gid, 0o750, False),
        (state / "environments", 0, gid, 0o750, False),
        (generation, 0, gid, 0o750, False),
        (selected, 0, gid, 0o750, True),
        (state, uid, gid, 0o700, False),
    ]
    tools = home / "tools"
    if tools.exists() or tools.is_symlink():
        targets.append((tools, 0, gid, 0o750, True))
    for name in ("locks", "leases"):
        path = state / name
        if path.exists() or path.is_symlink():
            targets.append((path, uid, gid, 0o700, True))

    # Preflight the complete tree before changing any inode.
    changed = False
    for apply in (False, True):
        for path, owner, group, mode, recursive in targets:
            with directory(path) as fd:
                changed |= reconcile(fd, owner, group, mode, recursive, apply)
        for name in ("facts.json", ".install.lock", ".recovery.lock", "declined-packages.json"):
            with directory(state) as parent:
                try:
                    fd = os.open(name, FILE_FLAGS, dir_fd=parent)
                except FileNotFoundError:
                    continue
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError("Unsafe PM coordination file")
                    needs_change = (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
                        uid, gid, 0o600
                    )
                    changed |= needs_change
                    if apply and needs_change:
                        os.fchown(fd, uid, gid)
                        os.fchmod(fd, 0o600)
                finally:
                    os.close(fd)
    print("changed" if changed else "unchanged")


if __name__ == "__main__":
    main()
