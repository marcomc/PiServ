#!/usr/bin/env python3
"""Manage the PiServ CLI wrapper and its explicitly owned zsh aliases."""

import argparse
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

SOURCE = Path(__file__).with_name("hermes-piserv")
BEGIN = "# BEGIN PiServ Hermes CLI\n"
END = "# END PiServ Hermes CLI\n"
BLOCK = (BEGIN + "alias hermes='\"$HOME/.local/bin/hermes-piserv\"'\n"
         + "alias hermes-local='\"$HOME/.local/bin/hermes\"'\n" + END)
COMMENT = "# Hermes CLI: PiServ by default; retain the local installation explicitly.\n"
ALIAS = re.compile(r"(?m)^\s*alias\s+(?:hermes|hermes-local)=.*$")


def read_regular(path):
    if path.is_symlink():
        raise ValueError(f"Refusing symlink: {path}")
    if not path.exists():
        return None
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Expected a single-link regular file: {path}")
    return path.read_bytes()


def require_home_parent(path, home):
    try:
        path.parent.resolve().relative_to(home.resolve())
    except ValueError as error:
        raise ValueError(f"Destination parent is outside the home: {path}") from error


def write_atomic(path, data, original, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".piserv-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
        if read_regular(path) != original:
            raise ValueError(f"File changed during update: {path}")
        if original is not None:
            shutil.copystat(path, temporary, follow_symlinks=False)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def aliases(current, home):
    text = (current or b"").decode("utf-8")
    legacy = COMMENT + "alias hermes='hermes-piserv'\n" + f"alias hermes-local='{home}/.local/bin/hermes'\n"
    if text.count(BEGIN) or text.count(END):
        if text.count(BLOCK) != 1 or text.count(BEGIN) != 1 or text.count(END) != 1:
            raise ValueError("The PiServ alias block was modified; preserve it and review manually")
        rest = text.replace(BLOCK, "", 1)
        found = BLOCK
    elif text.count(legacy) == 1:
        rest = text.replace(legacy, "", 1)
        found = legacy
    else:
        rest, found = text, None
    if ALIAS.search(rest):
        raise ValueError("Another Hermes alias exists; preserve it and review manually")
    return rest, found


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "status", "remove", "check-install", "check-remove"))
    args = parser.parse_args()
    home = Path.home()
    target = home / ".local/bin/hermes-piserv"
    shell = home / ".zshrc"
    try:
        require_home_parent(target, home)
        require_home_parent(shell, home)
        source = SOURCE.read_bytes()
        old_target = read_regular(target)
        old_shell = read_regular(shell)
        rest, found = aliases(old_shell, home)
        if old_target is not None and old_target != source:
            raise ValueError("Existing PiServ CLI differs; preserve it and review manually")
        if args.action == "status":
            if (old_target is None or not os.access(target, os.X_OK) or found is None
                    or not os.access(home / ".local/bin/hermes", os.X_OK)):
                raise ValueError("PiServ CLI or shell aliases are not installed")
            print("PiServ CLI and zsh aliases are installed")
        elif args.action in ("install", "check-install"):
            if not os.access(home / ".local/bin/hermes", os.X_OK):
                raise ValueError("The bundled local Hermes CLI is unavailable")
            if args.action == "check-install":
                return
            if old_target is None:
                write_atomic(target, source, None, 0o755)
            elif not os.access(target, os.X_OK):
                target.chmod(0o755)
            if found != BLOCK:
                new_shell = rest + ("\n" if rest and not rest.endswith("\n") else "") + BLOCK
                mode = stat.S_IMODE(shell.stat().st_mode) if old_shell is not None else 0o600
                write_atomic(shell, new_shell.encode(), old_shell, mode)
            print("PiServ CLI and zsh aliases installed")
        elif args.action == "remove":
            if found is not None:
                write_atomic(shell, rest.encode(), old_shell, stat.S_IMODE(shell.stat().st_mode))
            if old_target is not None:
                if read_regular(target) != old_target:
                    raise ValueError("PiServ CLI changed during removal")
                target.unlink()
            print("PiServ CLI and zsh aliases removed or already absent")
    except (OSError, UnicodeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
