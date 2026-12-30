"""Locate the dependency environment selected by Hermes PM, or a legacy venv."""

import hashlib
import json
import pathlib
import re
import stat
import sys


def main():
    """Print the selected environment path without changing Hermes state."""
    root = pathlib.Path(sys.argv[1]).resolve()
    home = pathlib.Path(sys.argv[2])
    if not home.is_absolute() or home.resolve() != home:
        raise SystemExit("Untrusted Hermes home path")
    core = sys.argv[3:] == ["--core"]
    if core:
        for path in (*reversed(home.parents), home):
            try:
                info = path.lstat()
            except FileNotFoundError:
                break
            if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                raise SystemExit("Unsafe Hermes installer home or ancestor")
    key = hashlib.sha256(str(root).encode()).hexdigest()[:16]
    state = home / "installs" / key
    facts = state / "facts.json"
    for path in (home / "installs", state, state / "environments", facts):
        if path.is_symlink():
            raise SystemExit("Hermes PM state contains a symbolic link")
        if core and path.exists():
            info = path.lstat()
            if info.st_uid or info.st_mode & 0o022:
                raise SystemExit("Unsafe Hermes core dependency state")
    if not facts.exists():
        if (state / "environments").exists():
            raise SystemExit("Hermes PM is missing its selection record")
        if (root / "venv").is_symlink():
            raise SystemExit("Legacy Hermes environment is a symbolic link")
        print(root / "venv")
        return
    if not facts.is_file():
        raise SystemExit("Hermes PM facts are not a regular file")
    data = json.loads(facts.read_text(encoding="utf-8-sig"))
    selected = data.get("packages", {}).get("venv", {}).get("environment")
    if not isinstance(selected, str):
        raise SystemExit("Hermes PM has no selected dependency environment")
    selected_path = pathlib.Path(selected)
    environment = selected_path.resolve()
    if not selected_path.is_absolute() or selected_path != environment:
        raise SystemExit("Hermes PM selected a noncanonical environment")
    if (
        environment.name != "venv"
        or environment.parent.parent != state / "environments"
        or not re.fullmatch(r"[a-f0-9]{32}", environment.parent.name)
    ):
        raise SystemExit("Hermes PM selected an invalid environment generation")
    if core:
        for path in (environment.parent, environment):
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                raise SystemExit("Unsafe Hermes core environment")
    if not (environment / "pyvenv.cfg").is_file():
        raise SystemExit("Hermes PM selected a missing dependency environment")
    print(environment)


if __name__ == "__main__":
    main()
