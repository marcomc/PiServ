"""Create and verify a private Hermes state archive."""

import argparse
import contextlib
import datetime
import fcntl
import grp
import hashlib
import json
import os
import pwd
import re
import stat
import secrets
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote


MANIFEST = ".hermes-backup-manifest.json"
RECOVERY = ".hermes-pm-recovery.json"
OVERLAY = ".hermes-managed-overlay"
OVERLAY_MANIFEST = ".hermes-overlay-stage.json"
EXTERNAL = ".hermes-external-files"
EXTERNAL_MANIFEST = ".hermes-external-stage.json"
ARTIFACTS = ".hermes-external-artifacts"
ARCHIVE = re.compile(r"hermes-backup-\d{8}T\d{12}Z\.zip")
# Only the active PM build inputs are admitted separately, never the generated environments.
# Runtime backup snapshots are excluded to avoid recursively archiving backups.
ROOT_EXCLUDED = {"installs", "backups"}
# Standard uvx and Hermes PM package caches are disposable. Other caches may contain user data.
UV_CACHE = ".cache/uv"
PROFILE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")


def uv_cache_directory(name):
    """Match only the configured home or direct named-profile uv cache."""
    parts = name.split("/")
    return name in (UV_CACHE, "cache/uv") or (
        len(parts) == 4 and parts[0] == "profiles"
        and PROFILE_ID.fullmatch(parts[1]) is not None
        and parts[2:] == [".cache", "uv"]
    )

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
CHUNK = 1024 * 1024
PRIVATE_FILES = (
    "spawn-ledger.json.corrupt",
    "plugins/.install-metadata.json",
    "plugin-data/hermes-mobile-push/preview_key",
    "plugin-data/hermes-mobile-push/preview_key.lock",
)
RECEIPTS = "logs/update_receipts"


def private_record(name):
    """Recognize only installer records at a home or profile root."""
    parts = name.split("/")
    if len(parts) >= 3 and parts[0] == "profiles":
        if parts[1] in ("", ".", ".."):
            return False
        parts = parts[2:]
    relative = "/".join(parts)
    return relative in PRIVATE_FILES or (
        len(parts) == 3 and parts[:2] == RECEIPTS.split("/")
        and parts[2].endswith(".json")
    )


def private_candidates(root):
    """Enumerate fixed record locations without following profile links."""
    prefixes = [""]
    try:
        profiles = open_directory(root, ["profiles"])
    except FileNotFoundError:
        profiles = None
    if profiles is not None:
        try:
            for name in os.listdir(profiles):
                info = os.stat(name, dir_fd=profiles, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    prefixes.append("profiles/" + name + "/")
        finally:
            os.close(profiles)
    for prefix in prefixes:
        yield from (prefix + name for name in PRIVATE_FILES)
        try:
            receipts = open_directory(root, (prefix + RECEIPTS).split("/"))
        except FileNotFoundError:
            continue
        try:
            for name in os.listdir(receipts):
                if name.endswith(".json"):
                    yield prefix + RECEIPTS + "/" + name
        finally:
            os.close(receipts)


def private_stage(home):
    """Derive a root-controlled, per-home staging directory under /run."""
    digest = hashlib.sha256(os.fsencode(home)).hexdigest()[:16]
    return Path("/run") / ("hermes-backup-private-" + digest)


def open_directory(root, parts):
    """Walk directories without following links from a pinned descriptor."""
    fd = os.dup(root)
    try:
        for part in parts:
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def stage_private(home, stage, managed_dir=None, guard=None, external=()):
    """Copy only installer records the runtime cannot read, without changing them."""
    if os.geteuid() != 0 or not home.is_absolute() or home.resolve() != home:
        raise ValueError("Staging requires root and a canonical home")
    info = stage.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or (
        stat.S_IMODE(info.st_mode) != 0o750 or info.st_gid != os.getegid()
    ) or any(stage.iterdir()):
        raise ValueError("Require an empty systemd-owned private staging directory")
    validate_external_sources(home, external)
    try:
        root = os.open(home, DIR_FLAGS)
        try:
            records = {}
            for name in sorted(private_candidates(root)):
                parts = name.split("/")
                try:
                    parent = open_directory(root, parts[:-1])
                except FileNotFoundError:
                    continue
                try:
                    try:
                        info = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if info.st_uid != 0 or not stat.S_ISREG(info.st_mode):
                        continue
                    if stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
                        raise ValueError(f"Unexpected private record permissions: {name}")
                    fd = os.open(parts[-1], FILE_FLAGS, dir_fd=parent)
                    with os.fdopen(fd, "rb") as source:
                        before = os.fstat(source.fileno())
                        if identity(before) != identity(info) or (
                            before.st_uid != 0 or before.st_nlink != 1
                            or stat.S_IMODE(before.st_mode) != 0o600
                        ):
                            raise ValueError(f"Private record changed: {name}")
                        target = stage / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        for directory in target.parents:
                            if directory == stage:
                                break
                            os.chmod(directory, 0o750)
                        with target.open("xb") as output:
                            shutil.copyfileobj(source, output, CHUNK)
                        os.chmod(target, 0o640)
                        after = os.fstat(source.fileno())
                        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                            after.st_size, after.st_mtime_ns, after.st_ctime_ns
                        ):
                            raise ValueError(f"Private record changed: {name}")
                        checked_stat(parent, parts[-1], before)
                        records[name] = metadata(before, "file")
                finally:
                    os.close(parent)
            if (managed_dir is None) != (guard is None):
                raise ValueError("Both managed overlay paths are required")
            if managed_dir is not None:
                stage_overlay(stage, managed_dir, guard)
            stage_external(stage, home, external)
            manifest = stage / MANIFEST
            manifest.write_text(json.dumps(records, sort_keys=True), encoding="utf-8")
            os.chmod(manifest, 0o640)
        finally:
            os.close(root)
    except BaseException:
        # systemd removes RuntimeDirectory when this unit fails or stops.
        raise


def stage_overlay(stage, managed_dir, guard):
    """Stage only authenticated root-owned policy and guard files."""
    if not managed_dir.is_absolute() or managed_dir.name != ".hermes-managed" or (
        guard != managed_dir.parent / ".hermes-managed-guard.py"
    ):
        raise ValueError("Unexpected managed overlay paths")
    for path in (managed_dir, *managed_dir.parents):
        info = path.lstat()
        if path.resolve() != path or not stat.S_ISDIR(info.st_mode) or (
            info.st_uid != 0 or info.st_mode & 0o022
        ):
            raise ValueError("Untrusted managed overlay directory")
    target = stage / OVERLAY
    target.mkdir(mode=0o750)
    records = {OVERLAY: dict(metadata(managed_dir.stat(), "directory"), uid=0, gid=0, mode=0o700)}
    for source, name, mode in (
        (managed_dir / "config.yaml", "config.yaml", 0o640),
        (managed_dir / "tool-policy.json", "tool-policy.json", 0o640),
        (guard, "guard.py", 0o644),
        (managed_dir.parent / ".hermes-venv-managed.yml", "venv-state.yml", 0o600),
    ):
        fd = os.open(source, FILE_FLAGS)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            expected_gid = os.getegid() if name in ("config.yaml", "tool-policy.json") else 0
            if not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or (
                before.st_gid != expected_gid or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) != mode
            ):
                raise ValueError("Untrusted managed overlay file")
            with (target / name).open("xb") as output:
                shutil.copyfileobj(stream, output, CHUNK)
            os.chmod(target / name, 0o640)
            after = os.fstat(stream.fileno())
            if identity(before) != identity(source.lstat()) or (
                before.st_size, before.st_mtime_ns, before.st_ctime_ns
            ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("Managed overlay changed during staging")
            records[OVERLAY + "/" + name] = metadata(before, "file")
    manifest = stage / OVERLAY_MANIFEST
    manifest.write_text(json.dumps(records, sort_keys=True), encoding="utf-8")
    os.chmod(manifest, 0o640)


def validate_external_sources(home, paths):
    """Authenticate the entire exact-file inventory before staging mutations."""
    if len(paths) > 64 or len(set(paths)) != len(paths):
        raise ValueError("Invalid external credential inventory")
    identities = set()
    for source in paths:
        if not source.is_absolute() or source.resolve() != source or (
            source == home or home in source.parents or source in home.parents
        ):
            raise ValueError("External credential path must be canonical and outside the home")
        for parent in (source.parent, *source.parent.parents):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError("Untrusted external credential ancestor")
        fd = os.open(source, FILE_FLAGS)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or (
                info.st_nlink != 1 or info.st_mode & 0o137 or info.st_size > 1048576
            ) or identity(info) != identity(source.lstat()):
                raise ValueError("External credential must be a private root-owned regular file")
            if identity(info) in identities:
                raise ValueError("External credential paths must have distinct inodes")
            identities.add(identity(info))



def validate_external_artifacts(home, paths, runtime_uid):
    """Authenticate explicitly registered artifacts without opening as root."""
    if len(paths) > 64 or len(set(paths)) != len(paths):
        raise ValueError("Invalid external artifact inventory")
    identities = set()
    for source in paths:
        if not source.is_absolute() or source.resolve() != source or (
            source == home or home in source.parents or source in home.parents
        ):
            raise ValueError("External artifact must be canonical and outside the home")
        for parent in (source.parent, *source.parent.parents):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError("Untrusted external artifact ancestor")
        info = source.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, runtime_uid) or (
            info.st_nlink != 1 or info.st_mode & 0o022
        ):
            raise ValueError("External artifact must be a protected regular file")
        if identity(info) in identities:
            raise ValueError("External artifact paths must have distinct inodes")
        identities.add(identity(info))


def check_planned_artifacts(home, paths, user, primary, backup):
    """Use exactly the groups runtime-user.yml will assign, including on upgrades."""
    if os.geteuid() != 0:
        raise ValueError("Planned service access requires root preflight")
    backup_gid = grp.getgrnam(backup).gr_gid
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        uid = None
    if uid is not None:
        gid = grp.getgrnam(primary).gr_gid
        if not uid or not gid:
            raise ValueError("Require an unprivileged runtime account")
        # This short-lived preflight process never regains installer privileges.
        os.setgroups([backup_gid])
        os.setgid(gid)
        os.setuid(uid)
        check_readable_artifacts(home, paths)
        return

    # A new account has no UID yet. Only protected root-owned files qualify.
    validate_external_artifacts(home, paths, 0)
    gids = {backup_gid}
    try:
        gids.add(grp.getgrnam(primary).gr_gid)
    except KeyError:
        pass  # The primary group may be created with the account.
    for source in paths:
        for path, group_bit, other_bit in (
            (source, 0o040, 0o004),
            *((parent, 0o010, 0o001) for parent in source.parents),
        ):
            info = path.lstat()
            bit = group_bit if info.st_gid in gids else other_bit
            if not info.st_mode & bit:
                raise ValueError("External artifact is inaccessible to the future service identity")


def check_readable_artifacts(home, paths):
    """Open the validated files only under the service identity."""
    validate_external_artifacts(home, paths, os.geteuid())
    for path in paths:
        descriptor = os.open(path, FILE_FLAGS)
        os.close(descriptor)


def write_artifacts(archive, home, paths, entries):
    """Stream registered artifacts as the unprivileged archive writer."""
    if not paths:
        return
    validate_external_artifacts(home, paths, os.geteuid())
    if ARTIFACTS in entries:
        raise ValueError("Home conflicts with external artifact archive path")
    info = home.stat()
    entries[ARTIFACTS] = dict(metadata(info, "directory"), mode=0o700)
    mapping = []
    for number, source in enumerate(paths):
        name = f"{number:04d}"
        dest = ARTIFACTS + "/" + name
        before_path = source.lstat()
        fd = os.open(source, FILE_FLAGS)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if identity(before) != identity(before_path) or before.st_uid not in (0, os.geteuid()) or (
                not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_mode & 0o022
            ):
                raise ValueError("External artifact changed before reading")
            digest = hashlib.sha256()
            size = copy_payload(archive, dest, stream, digest)
            after = os.fstat(stream.fileno())
            if identity(after) != identity(source.lstat()) or (
                before.st_size, before.st_mtime_ns, before.st_ctime_ns
            ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("External artifact changed while reading")
            entries[dest] = dict(metadata(before, "file"), size=size, sha256=digest.hexdigest())
        mapping.append({"entry": name, "source": str(source)})
    data = json.dumps(mapping, sort_keys=True).encode()
    name = ARTIFACTS + "/inventory.json"
    archive.writestr(name, data)
    entries[name] = dict(metadata(info, "file"), mode=0o600, size=len(data),
                         sha256=hashlib.sha256(data).hexdigest())


def stage_external(stage, home, paths):
    """Copy credentials while holding shared locks on their parent directories.

    Cooperating credential publishers lock the same directory exclusively
    across multi-file publication. A busy publisher aborts this backup.
    """
    validate_external_sources(home, paths)
    with contextlib.ExitStack() as locks:
        for parent in sorted({path.parent for path in paths}):
            fd = os.open(parent, DIR_FLAGS)
            locks.callback(os.close, fd)
            if identity(os.fstat(fd)) != identity(parent.lstat()):
                raise ValueError("External credential directory changed")
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("External credential publication is busy") from exc
        validate_external_sources(home, paths)
        stage_locked_external(stage, home, paths)


def stage_locked_external(stage, home, paths):
    """Stage credentials after all parent directory locks have been acquired."""
    root = stage / EXTERNAL
    root.mkdir(mode=0o750)
    records = {}
    inventory = []
    for number, source in enumerate(paths):
        if not source.is_absolute() or source.resolve() != source or (
            source == home or home in source.parents or source in home.parents
        ):
            raise ValueError("External credential path must be canonical and outside the home")
        for parent in (source.parent, *source.parent.parents):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError("Untrusted external credential ancestor")
        fd = os.open(source, FILE_FLAGS)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or (
                before.st_nlink != 1 or before.st_mode & 0o137 or before.st_size > 1048576
            ):
                raise ValueError("External credential must be a private root-owned regular file")
            name = f"{number:04d}"
            target = root / name
            with target.open("xb") as output:
                shutil.copyfileobj(stream, output, CHUNK)
            os.chmod(target, 0o640)
            after = os.fstat(stream.fileno())
            if identity(before) != identity(source.lstat()) or (
                before.st_size, before.st_mtime_ns, before.st_ctime_ns
            ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("External credential changed during staging")
            records[EXTERNAL + "/" + name] = metadata(before, "file")
            inventory.append({"entry": name, "source": str(source)})
    mapping = root / "inventory.json"
    mapping.write_text(json.dumps(inventory, sort_keys=True), encoding="utf-8")
    os.chmod(mapping, 0o640)
    records[EXTERNAL] = {"kind": "directory", "uid": 0, "gid": 0, "mode": 0o700,
                         "mtime_ns": root.stat().st_mtime_ns}
    records[EXTERNAL + "/inventory.json"] = dict(metadata(mapping.stat(), "file"), mode=0o600)
    manifest = stage / EXTERNAL_MANIFEST
    manifest.write_text(json.dumps(records, sort_keys=True), encoding="utf-8")
    os.chmod(manifest, 0o640)


def write_external(archive, stage, entries):
    """Write staged credential payloads into a reserved isolated restore directory."""
    records = json.loads((stage / EXTERNAL_MANIFEST).read_text(encoding="utf-8"))
    if EXTERNAL not in records or EXTERNAL + "/inventory.json" not in records:
        raise ValueError("Missing external inventory")
    for name in sorted(records):
        record = records[name]
        if name in entries or record.get("uid") != 0:
            raise ValueError("Invalid external archive record")
        if name == EXTERNAL:
            if record.get("kind") != "directory" or record.get("mode") != 0o700:
                raise ValueError("Invalid external archive directory")
            entries[name] = record
            continue
        leaf = name.removeprefix(EXTERNAL + "/")
        if not (leaf == "inventory.json" or re.fullmatch(r"[0-9]{4}", leaf)) or (
            record.get("kind") != "file" or record.get("mode", 0) & 0o137
        ):
            raise ValueError("Invalid external archive file")
        fd = os.open(stage / name, FILE_FLAGS)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1:
                raise ValueError("Invalid staged external credential")
            digest = hashlib.sha256()
            size = copy_payload(archive, name, source, digest)
            entries[name] = dict(record, size=size, sha256=digest.hexdigest())


def write_overlay(archive, stage, entries):
    """Archive the staged overlay separately from the writable home tree."""
    records = json.loads((stage / OVERLAY_MANIFEST).read_text(encoding="utf-8"))
    expected = {OVERLAY, OVERLAY + "/config.yaml", OVERLAY + "/tool-policy.json",
                OVERLAY + "/guard.py", OVERLAY + "/venv-state.yml"}
    if set(records) != expected or records[OVERLAY]["kind"] != "directory":
        raise ValueError("Invalid managed overlay inventory")
    for name in sorted(expected):
        if name in entries:
            raise ValueError("Home conflicts with managed overlay archive path")
        record = records[name]
        if record["uid"] != 0 or (name == OVERLAY and record["mode"] != 0o700):
            raise ValueError("Invalid managed overlay ownership")
        if name == OVERLAY:
            entries[name] = record
            continue
        mode = (0o644 if name.endswith("/guard.py") else
                0o600 if name.endswith("/venv-state.yml") else 0o640)
        if record["kind"] != "file" or record["mode"] != mode:
            raise ValueError("Invalid managed overlay file metadata")
        fd = os.open(stage / name, FILE_FLAGS)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1:
                raise ValueError("Invalid staged overlay file")
            digest = hashlib.sha256()
            size = copy_payload(archive, name, source, digest)
            entries[name] = dict(record, size=size, sha256=digest.hexdigest())


def excluded(name):
    """Exclude package-manager installations, backup snapshots and transient files."""
    parts = name.split("/")
    root = parts[2:] if len(parts) > 2 and parts[0] == "profiles" else parts
    return (
        bool(root) and root[0] in ROOT_EXCLUDED
        or parts[-1] in {".backup.lock", "gateway.pid", "cron.pid"}
        or name.endswith((".db-wal", ".db-shm", ".db-journal"))
    )


def identity(info):
    """Identify a filesystem object without following links."""
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)


def metadata(info, kind):
    """Record the ownership and permissions that ZIP extraction omits."""
    return {
        "kind": kind, "uid": info.st_uid, "gid": info.st_gid,
        "mode": stat.S_IMODE(info.st_mode), "mtime_ns": info.st_mtime_ns,
    }


def checked_stat(parent, name, expected):
    """Reject replacement of a source entry while it is being archived."""
    actual = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if identity(actual) != identity(expected):
        raise ValueError(f"Source entry changed: {name}")


def snapshot_database(home, relative, output):
    """Take a bounded SQLite online snapshot, including committed WAL data."""
    path = home / relative
    sidecars = [Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    standalone = not any(sidecar.exists() for sidecar in sidecars)
    before = path.stat()
    uri = "file:" + quote(str(path), safe="/") + "?mode=ro"
    if standalone:
        # A dormant WAL-mode database cannot create its sidecars on a read-only
        # mount. Immutable reads are safe only while the file remains unchanged.
        uri += "&immutable=1"
    deadline = time.monotonic() + 60

    def progress(_status, _remaining, _total):
        if time.monotonic() > deadline:
            raise TimeoutError(f"SQLite snapshot timed out: {relative}")

    try:
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=5)) as source:
            with contextlib.closing(sqlite3.connect(output)) as target:
                # Keep the same read snapshot across batches. Reopening the WAL
                # view on a read-only mount can restart every batch at page one.
                source.execute("BEGIN")
                source.execute("SELECT COUNT(*) FROM sqlite_schema").fetchone()
                source.backup(target, pages=128, progress=progress, sleep=0.1)
                source.rollback()
                if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError(f"SQLite integrity check failed: {relative}")
    except sqlite3.Error as exc:
        raise ValueError(f"SQLite snapshot failed: {relative}") from exc
    if standalone:
        after = path.stat()
        if identity(before) != identity(after) or (
            before.st_size, before.st_mtime_ns, before.st_ctime_ns
        ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns) or any(
            sidecar.exists() for sidecar in sidecars
        ):
            raise ValueError(f"SQLite source changed during snapshot: {relative}")


def write_entry(archive, parent, name, relative, entries, stage, private, home, output, artifacts=()):
    """Archive an entry using directory descriptors and no-follow opens."""
    recovery = relative.startswith("installs/")
    if not recovery and excluded(relative):
        return
    if relative in (MANIFEST, RECOVERY, OVERLAY, EXTERNAL, ARTIFACTS):
        raise ValueError("Source conflicts with reserved archive name")
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if recovery and not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise ValueError(f"Unexpected entry in the locked PM workspace: {relative}")
    if (uv_cache_directory(relative) or relative in {
        "cache/pnpm", "cache/partials/.locks",
    }) and stat.S_ISDIR(info.st_mode):
        return  # Package managers recreate caches and download coordination locks.
    if stat.S_ISSOCK(info.st_mode):
        return  # Live Unix sockets cannot be restored.
    if stat.S_ISDIR(info.st_mode):
        fd = os.open(name, DIR_FLAGS, dir_fd=parent)
        try:
            if identity(os.fstat(fd)) != identity(info):
                raise ValueError(f"Source directory changed: {relative}")
            entries[relative] = metadata(info, "directory")
            for child in sorted(os.listdir(fd)):
                write_entry(
                    archive, fd, child, relative + "/" + child, entries,
                    stage, private, home, output, artifacts,
                )
        finally:
            os.close(fd)
    elif stat.S_ISREG(info.st_mode):
        if info.st_uid == 0 and info.st_nlink != 1:
            raise ValueError(f"Refusing a multiply linked root file: {relative}")
        if relative in private:
            if metadata(info, "file") != private[relative]:
                raise ValueError(f"Staged private record changed: {relative}")
            fd = os.open(stage / relative, FILE_FLAGS)
        else:
            fd = os.open(name, FILE_FLAGS, dir_fd=parent)
        with os.fdopen(fd, "rb") as source:
            before = os.fstat(source.fileno())
            if relative not in private and identity(before) != identity(info):
                raise ValueError(f"Source file changed: {relative}")
            record = private.get(relative, metadata(before, "file"))
            digest = hashlib.sha256()
            if not recovery and relative.endswith(".db") and relative not in private:
                with tempfile.TemporaryDirectory(prefix=".sqlite-", dir=output) as temp:
                    snapshot = Path(temp) / "snapshot.db"
                    snapshot_database(home, relative, snapshot)
                    with snapshot.open("rb") as database:
                        size = copy_payload(archive, relative, database, digest)
                entries[relative] = dict(record, size=size, sha256=digest.hexdigest())
                checked_stat(parent, name, info)
                return
            size = copy_payload(archive, relative, source, digest)
            after = os.fstat(source.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns
            ):
                raise ValueError(f"Source file changed while reading: {relative}")
            record = dict(record, size=size, sha256=digest.hexdigest())
            entries[relative] = record
    elif stat.S_ISLNK(info.st_mode):
        target = os.fsencode(os.readlink(name, dir_fd=parent))
        parts = relative.split("/")
        managed = parts[2:] if len(parts) > 2 and parts[0] == "profiles" else parts
        resolved = (home / relative).parent.joinpath(os.fsdecode(target)).resolve(strict=False)
        if managed and managed[0] in {"plugins", "skills", "cron"} and (
            resolved != home and home not in resolved.parents and resolved not in artifacts
        ):
            raise ValueError(f"User resource points outside the backup home: {relative}")
        archive.writestr(relative, target)
        record = metadata(info, "symlink")
        record.update(size=len(target), sha256=hashlib.sha256(target).hexdigest())
        entries[relative] = record
    else:
        raise ValueError(f"Unsupported source entry: {relative}")
    checked_stat(parent, name, info)


def copy_payload(archive, name, source, digest):
    """Stream a payload while recording its actual size and digest."""
    size = 0
    with archive.open(name, "w", force_zip64=True) as target:
        while chunk := source.read(CHUNK):
            target.write(chunk)
            digest.update(chunk)
            size += len(chunk)
    return size


def valid_name(name):
    """Accept only canonical relative ZIP member names."""
    path = PurePosixPath(name)
    return (
        isinstance(name, str) and name not in (MANIFEST, "", ".")
        and not path.is_absolute() and str(path) == name
        and all(part not in (".", "..") for part in path.parts)
        and "\\" not in name and "\x00" not in name
    )


def verify_archive(archive):
    """Verify every archived payload against the complete recorded inventory."""
    names = archive.namelist()
    if len(names) != len(set(names)) or names.count(MANIFEST) != 1:
        raise ValueError("Missing or duplicate archive entries")
    manifest = json.loads(archive.read(MANIFEST))
    if manifest.get("version") != 1:
        raise ValueError("Unsupported backup manifest")
    entries = manifest["entries"]
    expected = {MANIFEST}
    for name, record in entries.items():
        if not valid_name(name):
            raise ValueError("Invalid archive path")
        for parent in PurePosixPath(name).parents:
            if str(parent) != "." and entries.get(str(parent), {}).get("kind") != "directory":
                raise ValueError(f"Invalid archive parent: {name}")
        kind = record["kind"]
        if kind == "directory":
            continue
        if kind not in ("file", "symlink"):
            raise ValueError(f"Invalid archive entry type: {name}")
        expected.add(name)
        digest = hashlib.sha256()
        size = 0
        with archive.open(name) as source:
            while chunk := source.read(CHUNK):
                digest.update(chunk)
                size += len(chunk)
        if size != record["size"] or digest.hexdigest() != record["sha256"]:
            raise ValueError(f"Archive payload mismatch: {name}")
    if set(names) != expected:
        raise ValueError("Archive inventory mismatch")
    return manifest


def private_directory(path):
    """Require a canonical, private directory owned by the invoking identity."""
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("Directory must be an absolute canonical path")
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or (
        stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("Directory must be private and owned by the invoking identity")


def prune(directory, keep, days):
    """Remove only this helper's old archives after successful publication."""
    cutoff = time.time() - days * 86400
    for name in os.listdir(directory):
        if name == keep or not ARCHIVE.fullmatch(name):
            continue
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_mtime < cutoff:
            os.unlink(name, dir_fd=directory)


def pm_state(checkout):
    """Use the same canonical checkout key as native Hermes."""
    if not checkout.is_absolute() or checkout.resolve() != checkout:
        raise ValueError("Noncanonical Hermes checkout")
    return "installs/" + hashlib.sha256(os.fsencode(checkout)).hexdigest()[:16]


def selection_inputs(home, state, read):
    """Validate native frozen replay paths and ignore only the generated UUID."""
    facts = json.loads(read(f"{state}/facts.json"))
    selection = facts["packages"]["venv"]
    environment = selection.pop("environment")
    generation = Path(environment).parent
    workspace = generation / "workspace"
    if (environment != str(generation / "venv") or generation.parent != home / state / "environments"
            or not re.fullmatch(r"[a-f0-9]{32}", generation.name)
            or selection.pop("resolved_lock") != str(workspace / "uv.lock")
            or not isinstance(selection.get("extras"), list) or not selection.get("stamp")):
        raise ValueError("Invalid native Hermes dependency selection")
    return facts, str(workspace.relative_to(home))


def plugin_input(name):
    """Select dependency declarations and plugin settings for all local profiles."""
    return re.fullmatch(
        r"(?:profiles/[^/]+/)?(?:config\.yaml|plugins/(?:\.install-metadata\.json|"
        r"(?:model-providers/)?[^/]+/(?:plugin\.ya?ml|pyproject\.toml|setup\.(?:cfg|py)|requirements[^/]*\.txt)))",
        name,
    )


def recovery_binding(home, checkout, revision, read, entries):
    """Record a replay contract without copying secrets or pinning a generation UUID."""
    import yaml

    state = pm_state(checkout)
    facts, workspace = selection_inputs(home, state, read)
    inputs = {}
    for name, record in entries.items():
        if name.startswith(workspace + "/"):
            name = name[len(workspace):]
        elif plugin_input(name):
            if name.split("/")[-1] == "config.yaml":
                config = yaml.safe_load(read(name)) or {}
                memory = config.get("memory")
                inputs[name] = {
                    "plugins": config.get("plugins"),
                    "memory.provider": memory.get("provider") if isinstance(memory, dict) else memory,
                }
                continue
        elif name not in (f"{state}/declined-extras.json", f"{state}/declined-packages.json"):
            continue
        if record["kind"] == "file":
            inputs[name] = record["sha256"]
    digest = hashlib.sha256(json.dumps([facts, inputs], sort_keys=True).encode()).hexdigest()
    return {"version": 1, "home": str(home), "checkout": str(checkout),
            "revision": revision, "inputs": digest}


def service_can_read(path, fd, owner):
    """Check access using the service identity without reading content."""
    try:
        account = pwd.getpwuid(owner)
    except KeyError as exc:
        raise ValueError("Hermes service identity does not exist") from exc
    group = account.pw_gid
    groups = os.getgrouplist(account.pw_name, group)
    pid = os.fork()
    if pid == 0:
        try:
            os.setgroups(groups)
            os.setgid(group)
            os.setuid(owner)
            mode = os.R_OK | (os.X_OK if stat.S_ISDIR(os.fstat(fd).st_mode) else 0)
            readable = os.access(f"/proc/self/fd/{fd}", mode, effective_ids=True)
            traversable = os.access(path.parent, os.X_OK, effective_ids=True)
            os._exit(0 if readable and traversable else 1)
        except OSError:
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status) == 0


def check_recovery(home, checkout, revision, owner=None):
    """Check a pending restore without running PM or modifying any files."""
    if owner is None:
        private_directory(home)
        owner = os.geteuid()
    else:
        info = home.lstat()
        if (os.geteuid() != 0 or owner == 0 or not home.is_absolute() or home.resolve() != home
                or not stat.S_ISDIR(info.st_mode) or info.st_uid != owner
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError("Require a private service-owned recovery home")

    checked_directories = set()

    def read(name):
        parts = name.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise ValueError("Invalid Hermes recovery path")
        root = os.open(home, DIR_FLAGS)
        try:
            if owner != os.geteuid():
                for index in range(len(parts)):
                    directory = tuple(parts[:index])
                    if directory in checked_directories:
                        continue
                    fd = open_directory(root, directory)
                    try:
                        if not service_can_read(home.joinpath(*directory), fd, owner):
                            raise ValueError("Hermes service cannot list a recovery directory")
                    finally:
                        os.close(fd)
                    checked_directories.add(directory)
            parent = open_directory(root, parts[:-1])
            try:
                fd = os.open(parts[-1], FILE_FLAGS, dir_fd=parent)
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    private_root = (private_record(name) and info.st_uid == 0
                                    and stat.S_IMODE(info.st_mode) == 0o600)
                    readable_root = (owner != os.geteuid() and info.st_uid == 0
                                     and plugin_input(name) and not private_record(name))
                    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                            or not (info.st_uid == owner or private_root or readable_root)):
                        raise ValueError("Invalid Hermes recovery input")
                    if (owner != os.geteuid() and not private_root
                            and not service_can_read(home / name, fd, owner)):
                        raise ValueError("Hermes service cannot read a recovery input")
                    return stream.read()
            finally:
                os.close(parent)
        finally:
            os.close(root)

    marker = json.loads(read(RECOVERY))
    if (marker["home"], marker["checkout"], marker["revision"]) != (str(home), str(checkout), revision):
        raise ValueError("Restore the original Hermes home and checkout at the archived revision")
    state = pm_state(checkout)
    _, workspace = selection_inputs(home, state, read)
    entries = {}
    roots = [home / workspace, home / "plugins", home / "profiles"]
    paths = [home / "config.yaml", home / state / "declined-extras.json", home / state / "declined-packages.json"]
    for root in roots:
        paths.extend(path for path in root.rglob("*")
                     if root == home / workspace or plugin_input(str(path.relative_to(home))))
    for path in paths:
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("Linked Hermes recovery input")
        if path.exists() and not path.is_dir():
            name = str(path.relative_to(home))
            entries[name] = {"kind": "file", "sha256": hashlib.sha256(read(name)).hexdigest()}
    if recovery_binding(home, checkout, revision, read, entries) != marker:
        raise ValueError("Restored Hermes dependency inputs changed before replay")
    return "verified"


@contextlib.contextmanager
def pm_snapshot(archive, source, home, checkout, entries, output):
    """Copy the selected PM workspace under the same ordered locks as native publication."""
    state = pm_state(checkout)
    with contextlib.ExitStack() as stack:
        def directory(name):
            fd = open_directory(source, name.split("/"))
            stack.callback(os.close, fd)
            entries[name] = metadata(os.fstat(fd), "directory")
            return fd

        def control(parent, name):
            fd = os.open(name, FILE_FLAGS, dir_fd=parent)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or info.st_size > CHUNK):
                raise ValueError(f"Expected a private PM record: {name}")
            return fd

        directory("installs")
        root = directory(state)
        locks = open_directory(root, ["locks"])
        stack.callback(os.close, locks)
        # Match hermes_cli.runtime_state.install_lock_paths and pm.filesystem.moved_lock.
        held = []
        for parent, name in ((root, ".install.lock"), (locks, "install.lock")):
            fd = control(parent, name)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held.append((parent, name, os.fstat(fd)))
        names = set(os.listdir(root))
        if "publication.json" in names:
            raise ValueError("Hermes has an unfinished package publication")

        revision = os.read(control(root, ".bootstrap-revision"), 42).decode("ascii").strip()
        if not re.fullmatch(r"[a-f0-9]{40}", revision):
            raise ValueError("Missing or invalid Hermes package bootstrap revision")
        raw = os.read(control(root, "facts.json"), CHUNK + 1)
        _, workspace = selection_inputs(home, state, lambda _: raw)
        base = str(PurePosixPath(workspace).parent)
        directory(f"{state}/environments")
        selected = directory(base)
        for name in sorted(names & {"facts.json", "declined-extras.json", "declined-packages.json"}):
            if name != "facts.json":
                control(root, name)
            write_entry(archive, root, name, f"{state}/{name}", entries, None, {}, home, output)
        if entries[f"{state}/facts.json"].get("sha256") != hashlib.sha256(raw).hexdigest():
            raise ValueError("Hermes dependency selection changed during backup")
        write_entry(archive, selected, "workspace", workspace, entries, None, {}, home, output)
        for name in ("uv.lock", "pyproject.toml", "core-uv.lock"):
            if not entries.get(f"{workspace}/{name}", {}).get("size"):
                raise ValueError(f"Incomplete PM replay inputs: {name}")
        yield revision
        for parent, name, expected in held:
            checked_stat(parent, name, expected)
        if "publication.json" in os.listdir(root):
            raise ValueError("Hermes package publication interrupted the snapshot")


def backup(home, output, days, stage=None, require_overlay=False, artifacts=(), pm_checkout=None):
    """Create, verify and atomically publish a private backup."""
    if days < 1:
        raise ValueError("Retention must be at least one day")
    if not home.is_absolute() or home.resolve() != home or (
        home == output or home in output.parents or output in home.parents
    ):
        raise ValueError("Source and destination must be canonical, separate paths")
    private_directory(output)
    private = {}
    if stage is not None:
        info = stage.lstat()
        if stage != private_stage(home) or not stat.S_ISDIR(info.st_mode) or (
            info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o750
        ):
            raise ValueError("Invalid private staging directory")
        private = json.loads((stage / MANIFEST).read_text(encoding="utf-8"))
        for name in private:
            if not valid_name(name) or not private_record(name):
                raise ValueError("Unexpected staged record")
    directory = os.open(output, DIR_FLAGS)
    source = os.open(home, DIR_FLAGS)
    temporary = None
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("Backup directory changed")
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root_info = os.fstat(source)
        temporary = ".partial-" + secrets.token_hex(16)
        fd = os.open(
            temporary, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600, dir_fd=directory,
        )
        with os.fdopen(fd, "w+b") as staged, contextlib.ExitStack() as snapshot:
            entries = {}
            with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
                if pm_checkout is not None:
                    revision = snapshot.enter_context(
                        pm_snapshot(archive, source, home, pm_checkout, entries, output)
                    )
                for name in sorted(os.listdir(source)):
                    write_entry(
                        archive, source, name, name, entries, stage, private, home, output, artifacts,
                    )
                write_artifacts(archive, home, artifacts, entries)
                if require_overlay:
                    if stage is None:
                        raise ValueError("Managed overlay requires private staging")
                    write_overlay(archive, stage, entries)
                    write_external(archive, stage, entries)
                if not private.keys() <= entries.keys():
                    raise ValueError("A staged private record is missing from the source")
                if entries.get("config.yaml", {}).get("kind") != "file":
                    raise ValueError("Required config.yaml is missing or is not a regular file")
                if pm_checkout is not None:
                    binding = recovery_binding(home, pm_checkout, revision, archive.read, entries)
                    payload = json.dumps(binding, sort_keys=True).encode()
                    archive.writestr(RECOVERY, payload)
                    entries[RECOVERY] = dict(metadata(root_info, "file"), mode=0o600,
                                             size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
                manifest = {"version": 1, "root": metadata(root_info, "directory"), "entries": entries}
                archive.writestr(MANIFEST, json.dumps(manifest, sort_keys=True))
            staged.flush()
            os.fsync(staged.fileno())
            staged.seek(0)
            with zipfile.ZipFile(staged) as archive:
                verify_archive(archive)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        name = f"hermes-backup-{stamp}.zip"
        os.link(
            temporary, name, src_dir_fd=directory, dst_dir_fd=directory,
            follow_symlinks=False,
        )
        os.unlink(temporary, dir_fd=directory)
        temporary = None
        os.fsync(directory)
        prune(directory, name, days)
        os.fsync(directory)
        return name, len(entries)
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
        os.close(source)
        os.close(directory)


def apply_metadata(path, record, symlink=False):
    """Restore ownership before mode and timestamps."""
    os.chown(path, record["uid"], record["gid"], follow_symlinks=False)
    if not symlink:
        os.chmod(path, record["mode"])
    os.utime(path, ns=(record["mtime_ns"], record["mtime_ns"]), follow_symlinks=False)


def restore(archive_path, destination):
    """Restore into an existing empty private directory for isolated testing."""
    private_directory(destination)
    if any(destination.iterdir()):
        raise ValueError("Restore destination must be empty")
    with zipfile.ZipFile(archive_path) as archive:
        manifest = verify_archive(archive)
        entries = manifest["entries"]
        ordered = sorted(entries, key=lambda name: (name.count("/"), name))
        for name in ordered:
            record = entries[name]
            path = destination / name
            if record["kind"] == "directory":
                path.mkdir(mode=0o700)
            elif record["kind"] == "file":
                with archive.open(name) as source, path.open("xb") as output:
                    while chunk := source.read(CHUNK):
                        output.write(chunk)
                apply_metadata(path, record)
        for name in ordered:
            if entries[name]["kind"] == "symlink":
                path = destination / name
                os.symlink(os.fsdecode(archive.read(name)), path)
                apply_metadata(path, entries[name], symlink=True)
        for name in reversed(ordered):
            if entries[name]["kind"] == "directory":
                apply_metadata(destination / name, entries[name])
        apply_metadata(destination, manifest["root"])


def main():
    """Run the scheduled backup or an explicit isolated restore."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("backup")
    create.add_argument("home", type=Path)
    create.add_argument("output", type=Path)
    create.add_argument("--retention-days", type=int, required=True)
    create.add_argument("--pm-checkout", type=Path)
    create.add_argument("--private-stage", action="store_true")
    create.add_argument("--managed-overlay-stage", action="store_true")
    create.add_argument("--external-artifact", type=Path, action="append", default=[])
    stage = commands.add_parser("stage")
    stage.add_argument("home", type=Path)
    stage.add_argument("directory", type=Path)
    stage.add_argument("--managed-dir", type=Path)
    stage.add_argument("--guard", type=Path)
    stage.add_argument("--external", type=Path, action="append", default=[])
    check_sources = commands.add_parser("check-sources")
    check_sources.add_argument("home", type=Path)
    check_sources.add_argument("kind", choices=("credential", "artifact"))
    check_sources.add_argument("paths", type=Path, nargs="+")
    check_sources.add_argument("--planned-account", nargs=3, metavar=("USER", "PRIMARY", "BACKUP"))
    recovery = commands.add_parser("check-recovery")
    recovery.add_argument("home", type=Path)
    recovery.add_argument("checkout", type=Path)
    recovery.add_argument("revision")
    recovery.add_argument("--owner", type=int, help="Service UID for privileged read-only validation")
    extract = commands.add_parser("restore")
    extract.add_argument("archive", type=Path)
    extract.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.command == "backup":
        if os.geteuid() == 0:
            raise SystemExit("Run the archive writer as the Hermes runtime identity")
        name, count = backup(
            args.home, args.output, args.retention_days,
            private_stage(args.home) if args.private_stage else None,
            args.managed_overlay_stage, args.external_artifact, args.pm_checkout,
        )
        print(f"Published {name} with {count} entries")
    elif args.command == "check-recovery":
        if not os.geteuid() and args.owner is None:
            raise SystemExit("Specify the service UID for privileged recovery validation")
        print(check_recovery(args.home, args.checkout, args.revision, args.owner))
    elif args.command == "stage":
        if args.directory != private_stage(args.home):
            raise SystemExit("Unexpected staging directory")
        stage_private(args.home, args.directory, args.managed_dir, args.guard, args.external)
    elif args.command == "check-sources":
        if args.kind == "credential":
            validate_external_sources(args.home, args.paths)
        elif args.planned_account:
            check_planned_artifacts(args.home, args.paths, *args.planned_account)
        else:
            check_readable_artifacts(args.home, args.paths)
        print("External sources validated")
    elif args.command == "restore":
        restore(args.archive, args.destination)
        print("Isolated restore completed")


if __name__ == "__main__":
    main()
