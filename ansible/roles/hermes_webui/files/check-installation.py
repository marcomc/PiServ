"""Check the dedicated WebUI tree before root creates files or changes metadata."""

import grp
import os
import pwd
import stat
import sys
from pathlib import Path


def require(condition, path):
    if not condition:
        raise SystemExit(f"Unsafe or unrecognized Hermes WebUI path: {path}")


def controlled(path):
    info = path.lstat()
    require(
        stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
        path,
    )


def inspect(root, user, group, home, agent, rotate):
    uid, gid = pwd.getpwnam(user).pw_uid, grp.getgrnam(group).gr_gid
    require(uid != 0 and gid != 0, home)
    for path in (home, agent):
        require(path.resolve(strict=True) == path and path.is_dir(), path)
        require(
            root != path and path not in root.parents and root not in path.parents, root
        )
    require(
        home.owner() == user
        and home.group() == group
        and stat.S_IMODE(home.stat().st_mode) == 0o700,
        home,
    )
    for path in (home / "workspace", home / ".hermes", home / ".hermes/webui"):
        if path == home / "workspace" or os.path.lexists(path):
            require(stat.S_ISDIR(path.lstat().st_mode) and path.owner() == user, path)
    for parent in reversed(root.parents):
        controlled(parent)
    if not os.path.lexists(root):
        return "new"
    controlled(root)
    names = {path.name for path in root.iterdir()}
    require(
        names
        <= {
            "source",
            ".env",
            ".hermes-webui-password",
            ".hermes-webui-bootstrap",
            "python",
        },
        root,
    )
    if names:
        require(
            root.group() == group and stat.S_IMODE(root.stat().st_mode) == 0o750, root
        )
    for name in (".hermes-webui-password", ".env"):
        if name in names:
            info = (root / name).lstat()
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and info.st_uid == info.st_gid == 0
                and stat.S_IMODE(info.st_mode) == 0o600,
                root / name,
            )
    require(
        ".env" not in names or ".hermes-webui-password" in names or rotate,
        root / ".hermes-webui-password",
    )
    if "python" in names:
        python = root / "python"
        controlled(python)
        helpers = {"managed-overlay.py", "credentials.py"}
        require({p.name for p in python.iterdir()} <= {"yaml", *helpers}, python)
        for name in helpers:
            helper = python / name
            if os.path.lexists(helper):
                info = helper.lstat()
                require(
                    stat.S_ISREG(info.st_mode)
                    and info.st_nlink == 1
                    and info.st_uid == info.st_gid == 0
                    and stat.S_IMODE(info.st_mode) == 0o644,
                    helper,
                )
        link = python / "yaml"
        if os.path.lexists(link):
            require(
                link.is_symlink()
                and os.readlink(link) == "/usr/lib/python3/dist-packages/yaml",
                link,
            )
    if "source" in names:
        source = root / "source"
        require(stat.S_ISDIR(source.lstat().st_mode) and source.owner() == user, source)
        if any(source.iterdir()):
            git = source / ".git"
            require(stat.S_ISDIR(git.lstat().st_mode) and git.owner() == user, git)
            return "checkout"
    return "empty"


if __name__ == "__main__":
    path, account, runtime_group, agent_home, install, mode = sys.argv[1:]
    print(
        inspect(
            Path(path),
            account,
            runtime_group,
            Path(agent_home),
            Path(install),
            mode == "rotate",
        )
    )
