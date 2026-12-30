"""Reconcile only existing Hermes runtime directories and empty root locks."""

import argparse
import contextlib
import fcntl
import grp
import os
import pathlib
import pwd
import re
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
                    and (info.st_nlink != 1 or (
                        parts[0] not in ("plugins", "plugin-data", "skills", "cache")
                        and info.st_size != 0
                    ))
                ):
                    raise ValueError(f"Entry changed: {'/'.join(parts)}")
            finally:
                os.close(current)

        # Inspect user state one inode at a time. Large skill/plugin trees must
        # not exhaust the descriptor limit. Reopen and authenticate each target
        # before mutation; never follow links or cross a mount.
        tree_targets = []

        def partial_lock(parts):
            return len(parts) == 4 and parts[:3] == ("cache", "partials", ".locks")

        def inspect_plugin_tree(parts, parent, allow_link=False):
            name = parts[-1]
            try:
                before = os.stat(name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                return
            if stat.S_ISLNK(before.st_mode) and allow_link:
                return
            is_dir = stat.S_ISDIR(before.st_mode)
            if not (is_dir or stat.S_ISREG(before.st_mode)):
                raise ValueError(f"Unsafe plugin entry: {'/'.join(parts)}")
            fd = os.open(name, DIR_FLAGS if is_dir else FILE_FLAGS, dir_fd=parent)
            try:
                info = os.fstat(fd)
                if identity(before) != identity(info) or mount_id(fd) != root_mount:
                    raise ValueError(f"Aliased plugin entry: {'/'.join(parts)}")
                if identity(info) in seen or info.st_uid not in (0, uid):
                    raise ValueError(f"Foreign or duplicate plugin entry: {'/'.join(parts)}")
                if not is_dir and info.st_nlink != 1:
                    raise ValueError(f"Linked plugin file: {'/'.join(parts)}")
                if info.st_uid == 0 and stat.S_IMODE(info.st_mode) & 0o7000:
                    raise ValueError(f"Special permissions on plugin entry: {'/'.join(parts)}")
                if partial_lock(parts) and (is_dir or info.st_size != 0):
                    raise ValueError(f"Invalid cache lock: {'/'.join(parts)}")
                if partial_lock(parts) and stat.S_IMODE(info.st_mode) & 0o7133:
                    raise ValueError(f"Unsafe cache lock permissions: {'/'.join(parts)}")
                if not is_dir and (name.endswith(".lock") or partial_lock(parts)):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.add(identity(info))
                if info.st_uid == 0:
                    mode = stat.S_IMODE(info.st_mode) | (0o700 if is_dir else 0o600)
                    tree_targets.append((parts, identity(info), mode))
                if is_dir:
                    for child in os.listdir(fd):
                        inspect_plugin_tree((*parts, child), fd, allow_link=True)
            finally:
                os.close(fd)

        inspect_plugin_tree(("plugins",), root)
        inspect_plugin_tree(("skills",), root)
        # These are Hermes' private plugin data and specific plugin-manager
        # cache records. The general package cache may contain shared links.
        inspect_plugin_tree(("plugin-data",), root)
        cache = None
        try:
            cache = retain(os.open("cache", DIR_FLAGS, dir_fd=root))
        except FileNotFoundError:
            pass
        if cache is not None:
            cache_info = os.fstat(cache)
            if mount_id(cache) != root_mount or cache_info.st_uid not in (0, uid):
                raise ValueError("Unsafe Hermes cache directory")
            if identity(cache_info) in seen or stat.S_IMODE(cache_info.st_mode) & 0o7000:
                raise ValueError("Aliased or special Hermes cache directory")
            seen.add(identity(cache_info))
            if cache_info.st_uid == 0:
                tree_targets.append((("cache",), identity(cache_info),
                                     stat.S_IMODE(cache_info.st_mode) | 0o700))
            directories[("cache",)] = cache
            for name in ("plugin-selection.json", "plugin-catalog.json",
                         "plugin-catalog-parsed.json", "plugin_toolset_keys.json",
                         "default-plugins.lock", "default-plugins.settled"):
                inspect_plugin_tree(("cache", name), cache)
            inspect(("cache", "partials"), True, 0o700)
            inspect(("cache", "partials", ".locks"), True, 0o700)
            # Scratch may contain user output; UV's disposable package cache
            # may contain hardlinks to installed runtimes and is never touched.
            inspect_plugin_tree(("cache", "scratch"), cache)
            locks = directories.get(("cache", "partials", ".locks"))
            if locks is not None:
                for name in os.listdir(locks):
                    if not re.fullmatch(r"[0-9a-f]{64}", name):
                        raise ValueError("Unexpected Hermes partial lock name")
                    entry = os.stat(name, dir_fd=locks, follow_symlinks=False)
                    if not stat.S_ISREG(entry.st_mode) or entry.st_size != 0:
                        raise ValueError("Invalid Hermes partial lock")
                    inspect_plugin_tree(("cache", "partials", ".locks", name), locks)

        @contextlib.contextmanager
        def reopen_tree_target(parts, expected):
            current = open_home(home)
            try:
                if identity(os.fstat(current)) != identity(root_info):
                    raise ValueError("Home changed during reconciliation")
                for part in parts[:-1]:
                    child = os.open(part, DIR_FLAGS, dir_fd=current)
                    os.close(current)
                    current = child
                    if mount_id(current) != root_mount:
                        raise ValueError("Plugin parent mount changed")
                entry = os.stat(parts[-1], dir_fd=current, follow_symlinks=False)
                flags = DIR_FLAGS if stat.S_ISDIR(entry.st_mode) else FILE_FLAGS
                fd = os.open(parts[-1], flags, dir_fd=current)
                try:
                    info = os.fstat(fd)
                    if (identity(entry) != expected or identity(info) != expected
                            or mount_id(fd) != root_mount or info.st_uid not in (0, uid)
                            or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)
                            or stat.S_IMODE(info.st_mode) & 0o7000):
                        raise ValueError(f"Plugin entry changed: {'/'.join(parts)}")
                    if partial_lock(parts) and info.st_size != 0:
                        raise ValueError("Cache lock changed during reconciliation")
                    if stat.S_ISREG(info.st_mode) and (parts[-1].endswith(".lock") or partial_lock(parts)):
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    yield fd
                finally:
                    os.close(fd)
            finally:
                os.close(current)

        for parts, expected, _ in tree_targets:
            with reopen_tree_target(parts, expected):
                pass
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
        for parts, expected, mode in tree_targets:
            with reopen_tree_target(parts, expected) as fd:
                info = os.fstat(fd)
                if info.st_uid == 0:
                    changed = True
                    if not check:
                        os.fchown(fd, uid, gid)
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
