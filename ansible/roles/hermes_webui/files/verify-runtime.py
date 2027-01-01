"""Verify imports and workspace access under the WebUI runtime identity."""

import os

import yaml
from run_agent import AIAgent

if not callable(AIAgent) or not yaml.safe_load("ready: true")["ready"]:
    raise SystemExit("Hermes runtime imports failed")
if not os.access(os.path.join(os.environ["HERMES_HOME"], "workspace"), os.W_OK | os.X_OK):
    raise SystemExit("Hermes workspace is not writable")
