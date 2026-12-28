"""Read the installed Hermes revision only from a trusted, pristine checkout."""

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

# Only these two expected failures have specific Ansible recovery messages.
WRONG_ORIGIN = 2
DIRTY_SOURCE = 3

# Normal and partial clones made by the installer. No includes, custom helpers,
# config-based path redirections, secondary remotes or worktree extensions.
CLONE_SETTINGS = {
    b"core.repositoryformatversion": {b"0", b"1"},
    b"core.filemode": {b"true"},
    b"core.bare": {b"false"},
    b"core.logallrefupdates": {b"true"},
    b"remote.origin.promisor": {b"true"},
    b"remote.origin.partialclonefilter": {b"blob:none"},
    b"maintenance.commit-graph.enabled": {b"false"},
    b"gc.writecommitgraph": {b"false"},
    b"fetch.writecommitgraph": {b"false"},
}
REDIRECTIONS = {
    "commondir",
    "gitdir",
    "config.worktree",
    "info/grafts",
    "refs/replace",
    "objects/info/alternates",
    "objects/info/http-alternates",
    "info/attributes",
}


def trusted(path, directory):
    info = path.lstat()
    if info.st_uid or info.st_gid or info.st_mode & 0o022:
        return False
    if directory:
        return stat.S_ISDIR(info.st_mode)
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def check_metadata(root):
    """Walk top down without following links, before starting even git config."""
    if not root.is_absolute() or ".." in root.parts or root == Path("/"):
        raise SystemExit(1)
    metadata = root / ".git"
    for parent in (*reversed(metadata.parents), metadata):
        if not trusted(parent, directory=True):
            raise SystemExit(1)
    pending = [metadata]
    while pending:
        for path in pending.pop().iterdir():
            if path.relative_to(metadata).as_posix() in REDIRECTIONS:
                raise SystemExit(1)
            if path.parent == metadata / "hooks" and path.suffix != ".sample":
                raise SystemExit(1)
            directory = stat.S_ISDIR(path.lstat().st_mode)
            if not trusted(path, directory):
                raise SystemExit(1)
            if directory:
                pending.append(path)
    for name in ("objects", "refs"):
        if not trusted(metadata / name, directory=True):
            raise SystemExit(1)
    for name in ("config", "HEAD"):
        if not trusted(metadata / name, directory=False):
            raise SystemExit(1)


def git(root, *args, data=None):
    command = ["/usr/bin/git"]
    if root is not None:
        # Never discover a parent checkout when this repository is incomplete.
        command.extend(["--git-dir", root / ".git", "--work-tree", root])
    return subprocess.check_output(
        [*command, *args],
        cwd=root or "/",
        input=data,
        stderr=subprocess.DEVNULL,
        env={
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_OPTIONAL_LOCKS": "0",
        },
    )


def check_config(root, origin):
    # Parse this one authenticated file outside the repository. Never follow
    # includes or let Git discover a repository before accepting the settings.
    config = git(
        None, "config", "--file", root / ".git/config", "--no-includes", "-z", "--list"
    )
    origins = []
    for item in config.split(b"\0")[:-1]:
        key, _, value = item.partition(b"\n")
        if key == b"remote.origin.url":
            origins.append(value)
        elif key == b"remote.origin.fetch":
            if not re.fullmatch(
                rb"\+refs/heads/([\w./*-]+):refs/remotes/origin/\1", value
            ):
                raise SystemExit(1)
        elif re.fullmatch(rb"branch\.[\w./-]+\.remote", key):
            if value != b"origin":
                raise SystemExit(1)
        elif re.fullmatch(rb"branch\.[\w./-]+\.merge", key):
            if not re.fullmatch(rb"refs/heads/[\w./-]+", value):
                raise SystemExit(1)
        elif value not in CLONE_SETTINGS.get(key, ()):
            raise SystemExit(1)
    if origins != [os.fsencode(origin)]:
        raise SystemExit(WRONG_ORIGIN)


def check_source(root, revision):
    """Compare the complete index and the installed files independently with HEAD."""
    tree = git(root, "ls-tree", "-r", "-z", revision).split(b"\0")
    index = git(root, "ls-files", "-v", "--stage", "-z").split(b"\0")
    if len(tree) != len(index) or len(tree) < 2:
        raise SystemExit(DIRTY_SOURCE)
    checked = {root}
    paths, expected = [], []
    for entry, staged in zip(tree[:-1], index[:-1]):
        header, name = entry.split(b"\t", 1)
        mode, kind, oid = header.split()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise SystemExit(DIRTY_SOURCE)
        if staged != b"H " + mode + b" " + oid + b" 0\t" + name:
            raise SystemExit(DIRTY_SOURCE)
        # --stdin-paths is line-oriented and interprets leading double quotes.
        if name.startswith(b'"') or b"\n" in name or b"\r" in name:
            raise SystemExit(DIRTY_SOURCE)
        relative = Path(os.fsdecode(name))
        if relative.is_absolute() or ".." in relative.parts:
            raise SystemExit(DIRTY_SOURCE)
        path = root / relative
        for parent in reversed(relative.parents):
            directory = root / parent
            if directory not in checked:
                if not trusted(directory, directory=True):
                    raise SystemExit(DIRTY_SOURCE)
                checked.add(directory)
        if name == b".lazy-refresh-incomplete" and not os.path.lexists(path):
            continue
        if not trusted(path, directory=False) or path.lstat().st_mode != int(mode, 8):
            raise SystemExit(DIRTY_SOURCE)
        paths.append(name)
        expected.append(oid)

    # Use the repository's declared line endings without trusting Git's stat
    # cache or refreshing the index. Custom filters are forbidden above.
    blobs = git(root, "hash-object", "--stdin-paths", data=b"\n".join(paths))
    if blobs.splitlines() != expected:
        raise SystemExit(DIRTY_SOURCE)


def validate(root, origin):
    check_metadata(root)
    check_config(root, origin)
    revision = git(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    if not re.fullmatch(b"[0-9a-f]{40}", revision):
        raise SystemExit(1)
    try:
        check_source(root, revision)
    except OSError:
        raise SystemExit(DIRTY_SOURCE) from None
    return revision.decode()


if __name__ == "__main__":
    print(validate(Path(sys.argv[1]), sys.argv[2]))
