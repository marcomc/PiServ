"""Locate the dependency environment selected by Hermes PM, or a legacy venv."""

import hashlib
import json
import pathlib
import re
import sys


def main():
    """Print the selected environment path without changing Hermes state."""
    root = pathlib.Path(sys.argv[1]).resolve()
    home = pathlib.Path(sys.argv[2]).resolve()
    key = hashlib.sha256(str(root).encode()).hexdigest()[:16]
    state = home / "installs" / key
    facts = state / "facts.json"
    for path in (home / "installs", state, state / "environments", facts):
        if path.is_symlink():
            raise SystemExit("Hermes PM state contains a symbolic link")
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
    if not (environment / "pyvenv.cfg").is_file():
        raise SystemExit("Hermes PM selected a missing dependency environment")
    print(environment)


if __name__ == "__main__":
    main()
