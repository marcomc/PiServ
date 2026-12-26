"""Load the fixture's managed configuration for catalog verification."""

import os
from pathlib import Path

import yaml


def load_config():
    return yaml.safe_load((Path(os.environ["HERMES_HOME"]) / "config.yaml").read_text())
