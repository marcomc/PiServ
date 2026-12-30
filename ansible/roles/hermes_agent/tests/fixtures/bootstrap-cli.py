#!/usr/bin/python3
"""Exercise the seed-once contract without fetching an upstream catalog in CI."""

import json
import os
import sys
from pathlib import Path

if os.geteuid() == 0 or os.getenv("HERMES_INSTALL_STATE_DIR"):
    raise SystemExit(3)
home = Path(os.environ["HERMES_HOME"])
if home != Path.home():
    raise SystemExit(4)
plugins = home / "plugins"
if sys.argv[1:] == ["plugins", "list", "--json"]:
    print(json.dumps([
        {"name": path.name, "status": "enabled" if (path / "active").exists() else "disabled"}
        for path in plugins.iterdir() if path.is_dir()
    ]))
elif sys.argv[1:] == ["plugins", "install", "example", "--enable", "--yes-deps"]:
    plugin = plugins / "example"
    plugin.mkdir(parents=True)
    if not (home / "interrupt").exists():
        (plugin / "active").touch()
else:
    raise SystemExit(2)
