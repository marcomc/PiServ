"""Load the fixture user configuration and native managed overlay."""

import os
from pathlib import Path

import yaml

from hermes_cli.managed_scope import apply_managed_overlay


def load_config():
    """Load the user configuration with the managed policy applied."""
    config = yaml.safe_load((Path(os.environ["HERMES_HOME"]) / "config.yaml").read_text())
    return apply_managed_overlay(config, strict=True)
