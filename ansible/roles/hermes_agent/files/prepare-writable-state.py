"""Reconcile only existing Hermes runtime directories and empty root locks."""

import argparse
import contextlib
import fcntl
import grp
import os
import pathlib
import pwd
import stat

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def identity(info):
    """Return the filesystem identity of an open or inspected entry."""
    return info.st_dev, info.st_ino


def open_home(path):
    """Open an absolute canonical path without following any component."""
    if (
        path.anchor != "/"
        or str(path) != os.path.normpath(str(path))
        or ".." in path.parts
    ):
        raise ValueError("Home must be a canonical absolute path")
    if len(path.parts) < 3 or str(path) in ("/var/lib", "/usr/local"):
        raise ValueError("Home must be a dedicated directory")
    fd = os.open("/", DIR_FLAGS)
    try:
        for part in path.parts[1:]:
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def mount_id(fd):
    """Reject bind mounts within the managed home, including same-device mounts."""
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        return next(line.split()[1] for line in info if line.startswith("mnt_id:"))


def reconcile(home, uid, gid, check):
    """Preflight every target before changing any pinned inode."""
    if uid == 0 or gid == 0:
        raise ValueError("A non-root runtime identity is required")
    with contextlib.ExitStack() as stack:

        def retain(fd):
            stack.callback(os.close, fd)
            return fd

        root = retain(open_home(home))
        root_info = os.fstat(root)
        if (
            root_info.st_uid != uid
            or root_info.st_gid != gid
            or stat.S_IMODE(root_info.st_mode) != 0o700
        ):
            raise ValueError("Home must be private and owned by the runtime identity")
        root_mount = mount_id(root)
        seen = {identity(root_info)}
        directories = {(): root}
        targets = []

        def inspect(parts, is_dir, mode):
            parent = directories.get(parts[:-1])
            if parent is None:
                return
            name = parts[-1]
            try:
                before = os.stat(name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                return
            predicate = stat.S_ISDIR if is_dir else stat.S_ISREG
            if not predicate(before.st_mode):
                raise ValueError(f"Unsafe entry type: {'/'.join(parts)}")
            fd = retain(
                os.open(name, DIR_FLAGS if is_dir else FILE_FLAGS, dir_fd=parent)
            )
            info = os.fstat(fd)
            if identity(before) != identity(info) or not predicate(info.st_mode):
                raise ValueError(f"Entry changed: {'/'.join(parts)}")
            if identity(info) in seen or mount_id(fd) != root_mount:
                raise ValueError(f"Aliased entry: {'/'.join(parts)}")
            seen.add(identity(info))
            if info.st_uid not in (0, uid):
                raise ValueError(f"Foreign owner: {'/'.join(parts)}")
            if not is_dir and info.st_nlink != 1:
                raise ValueError(f"Linked lock: {'/'.join(parts)}")
            if is_dir:
                directories[parts] = fd
                targets.append((parts, parent, fd, uid, gid, mode))
            elif info.st_uid == 0 and info.st_size == 0:
                if stat.S_IMODE(info.st_mode) & 0o7133:
                    raise ValueError(f"Unsafe root lock permissions: {'/'.join(parts)}")
                # A held lock may be in active use. Keep the lock until completion.
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                targets.append((parts, parent, fd, uid, gid, mode))

        for parts in (
            ("runtime",),
            ("runtime", "provider-plugins"),
            ("backups",),
            ("backups", "config"),
        ):
            inspect(parts, True, 0o700)
        for parts, mode in (
            (("runtime", "provider-plugins", ".setup.lock"), 0o600),
            (("config.yaml.lock",), 0o644),
            ((".env.lock",), 0o644),
            (("spawn-ledger.json.lock",), 0o644),
        ):
            inspect(parts, False, mode)

        def verify(parts, parent, fd):
            # Verify the full path still resolves to the pinned inode.
            current = open_home(home)
            try:
                if identity(os.fstat(current)) != identity(root_info):
                    raise ValueError("Home changed during reconciliation")
                for part in parts[:-1]:
                    child = os.open(part, DIR_FLAGS, dir_fd=current)
                    os.close(current)
                    current = child
                if identity(os.fstat(current)) != identity(os.fstat(parent)):
                    raise ValueError("Parent changed during reconciliation")
                entry = os.stat(parts[-1], dir_fd=current, follow_symlinks=False)
                info = os.fstat(fd)
                if identity(entry) != identity(info) or (
                    stat.S_ISREG(info.st_mode)
                    and (info.st_nlink != 1 or info.st_size != 0)
                ):
                    raise ValueError(f"Entry changed: {'/'.join(parts)}")
            finally:
                os.close(current)

        for parts, parent, fd, _, _, _ in targets:
            verify(parts, parent, fd)
        changed = False
        for parts, parent, fd, owner, group, mode in targets:
            verify(parts, parent, fd)
            info = os.fstat(fd)
            if info.st_uid not in (0, uid):
                raise ValueError(f"Owner changed: {'/'.join(parts)}")
            if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
                owner,
                group,
                mode,
            ):
                changed = True
                if not check:
                    os.fchown(fd, owner, group)
                    os.fchmod(fd, mode)
        return changed


def main():
    """Run the bounded reconciliation or its read-only preview."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("home", type=pathlib.Path)
    parser.add_argument("user")
    parser.add_argument("group")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    uid = pwd.getpwnam(args.user).pw_uid
    gid = grp.getgrnam(args.group).gr_gid
    print("changed" if reconcile(args.home, uid, gid, args.check) else "unchanged")


if __name__ == "__main__":
    main()
