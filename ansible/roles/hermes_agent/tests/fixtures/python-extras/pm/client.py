"""Exercise the probe without creating an actual dependency environment."""

import json
import os
from pathlib import Path


def venv_is_current(*, extras):
    if os.environ.get("PM_FIXTURE_RAN_MARKER"):
        Path(os.environ["PM_FIXTURE_RAN_MARKER"]).write_text("called", encoding="utf-8")
    if os.environ.get("PM_FIXTURE_ENFORCE_ENV") and any(
        os.environ.get(name) for name in (
            "HERMES_INSTALL_STATE_DIR", "HERMES_INSTALL_ROOT", "HERMES_RUNTIME_DIR",
            "PYTHONPATH", "PYTHONHOME",
        )
    ):
        raise RuntimeError("PM inherited an unexpected environment override")
    if os.environ.get("PM_FIXTURE_FAIL"):
        raise RuntimeError("PM state is invalid")
    state_file = os.environ.get("PM_FIXTURE_STATE")
    if state_file:
        state = json.loads(Path(state_file).read_text(encoding="utf-8"))
        return set(extras) <= set(state["extras"])
    return extras == ["stt-whisper"] and bool(os.environ.get("PM_FIXTURE_READY"))
