"""Small stateful CLI fixture for Ansible extras convergence tests."""

import json
import os
import sys
from pathlib import Path

state_file = Path(os.environ["PM_FIXTURE_STATE"])
state = json.loads(state_file.read_text(encoding="utf-8"))
if any(os.environ.get(name) for name in (
    "HERMES_INSTALL_STATE_DIR", "HERMES_INSTALL_ROOT", "HERMES_RUNTIME_DIR",
    "PYTHONPATH", "PYTHONHOME",
)):
    raise SystemExit("unexpected PM environment override")
if sys.argv[1] not in {"install", "repair"}:
    raise SystemExit("unexpected PM operation")
if os.environ.get("PM_FIXTURE_SKIP_INSTALL"):
    raise SystemExit(0)
if sys.argv[1] == "repair" and os.environ.get("PM_FIXTURE_SKIP_REPAIR"):
    raise SystemExit(0)
if sys.argv[1] == "install":
    state["extras"] = sorted(set(state["extras"]) | {
        arg.removeprefix("--extra=") for arg in sys.argv[2:] if arg.startswith("--extra=")
    })
    state["installs"] += 1
else:
    state["repairs"] += 1
state_file.write_text(json.dumps(state), encoding="utf-8")
facts = Path(os.environ["PM_FIXTURE_PM_DIR"]) / "facts.json"
facts.write_text(json.dumps({"packages": {"venv": {
    "extras": state["extras"], "environment": os.environ["PM_FIXTURE_SELECTED"], "stamp": "fixture",
}}}), encoding="utf-8")
Path(os.environ["PM_FIXTURE_MODULE_FILE"]).write_text("FIXTURE = True\n", encoding="utf-8")
