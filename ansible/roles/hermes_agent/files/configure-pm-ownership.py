#!/usr/bin/env python3
"""Reconcile PM ownership without following links from runtime-writable state."""

import contextlib
import fcntl
import functools
import grp
import hashlib
import os
import pathlib
import pwd
import re
import secrets
import shutil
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


def require_root_directory(fd):
    """Authenticate a directory before trusting its entries for replacement."""
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("Unsafe PM directory")


def cache_inodes(path):
    """Index only root-controlled regular files in uv's extracted wheel cache."""
    found = set()

    def visit(fd):
        require_root_directory(fd)
        for name in os.listdir(fd):
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child = os.open(name, DIRECTORY_FLAGS, dir_fd=fd)
                try:
                    visit(child)
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022:
                found.add((info.st_dev, info.st_ino))

    try:
        with directory(path) as fd:
            visit(fd)
    except FileNotFoundError:
        return set()
    return found


def detach_file(fd, parent, name, uid, gid, mode, empty=False):
    """Publish a private copy without changing the shared source inode."""
    require_root_directory(parent)
    original = os.fstat(fd)
    temporary = ".pm-copy-" + secrets.token_hex(16)
    output = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=parent)
    try:
        if not empty:
            with os.fdopen(os.dup(fd), "rb") as source, os.fdopen(os.dup(output), "wb") as target:
                shutil.copyfileobj(source, target)
        os.fchown(output, uid, gid)
        os.fchmod(output, mode)
        os.fsync(output)
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if (current.st_dev, current.st_ino) != (original.st_dev, original.st_ino):
            raise ValueError("PM file changed during replacement")
        os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
    finally:
        os.close(output)
        try:
            os.unlink(temporary, dir_fd=parent)
        except FileNotFoundError:
            pass


def reconcile(fd, uid, gid, mode, recursive, apply, cache=None, parent=None, name=None,
              root_child=False, service_uid=None):
    """Inspect or change an already-open inode and optionally its descendants."""
    info = os.fstat(fd)
    is_dir = stat.S_ISDIR(info.st_mode)
    if not is_dir and not stat.S_ISREG(info.st_mode):
        raise ValueError("Unexpected PM artifact type")
    if is_dir and cache is not None:
        if service_uid is None or info.st_uid != service_uid:
            require_root_directory(fd)
        elif info.st_mode & 0o022:
            raise ValueError("Unsafe service-built PM directory")
    if not is_dir and service_uid is not None and info.st_uid == service_uid:
        empty_lock = name == ".lock" and info.st_size == 0 and not info.st_mode & 0o111
        if name == ".lock" and not empty_lock:
            raise ValueError("Unsafe service-built PM lock")
        if parent is None or info.st_nlink != 1 or (info.st_mode & 0o022 and not empty_lock):
            raise ValueError("Unsafe service-built PM file")
        if empty_lock:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        target_mode = 0o750 if info.st_mode & 0o111 else 0o640
        if apply:
            # Do not retain an inode with a writable descriptor held by the service.
            detach_file(fd, parent, name, uid, gid, target_mode, empty=empty_lock)
        return True
    if not is_dir and cache is not None and (info.st_uid != 0 or info.st_mode & 0o022):
        # uv creates an empty, writable lock. Replace it without copying any
        # data so a previously opened writable descriptor cannot alter it.
        if (info.st_uid != 0 or not root_child or name != ".lock" or info.st_nlink != 1
                or info.st_size != 0 or info.st_mode & 0o111 or parent is None):
            raise ValueError("Unsafe PM file")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if apply:
            detach_file(fd, parent, name, uid, gid, 0o640, empty=True)
        return True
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
        if (cache is None or parent is None or info.st_uid != 0 or info.st_mode & 0o022
                or (info.st_dev, info.st_ino) not in cache()):
            raise ValueError("Refusing to change a hard-linked PM file")
        if apply:
            detach_file(fd, parent, name, uid, gid, target_mode)
        return True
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
                changed |= reconcile(child_fd, uid, gid, mode, True, apply, cache, fd, name,
                                     cache is not None and parent is None, service_uid)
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
    # PM's uv subprocess filters UV_LINK_MODE. Only detach selected files
    # authenticated by inode against the root-controlled extracted wheel cache.
    @functools.lru_cache(maxsize=1)
    def trusted_cache():
        return cache_inodes(home / "cache" / "uv" / "archive-v0")

    allow_service_generation = sys.argv[6:] == ["--allow-service-generation"]
    if sys.argv[6:] and not allow_service_generation:
        raise ValueError("Invalid PM ownership options")
    for path in (state / "environments", generation):
        with directory(path) as fd:
            info = os.fstat(fd)
            if path == generation and allow_service_generation and info.st_uid == uid:
                if info.st_mode & 0o022:
                    raise ValueError("Unsafe service-built PM directory")
            else:
                require_root_directory(fd)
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
                changed |= reconcile(
                    fd, owner, group, mode, recursive, apply,
                    trusted_cache if path == selected else None,
                    service_uid=uid if allow_service_generation and path in (generation, selected) else None,
                )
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
