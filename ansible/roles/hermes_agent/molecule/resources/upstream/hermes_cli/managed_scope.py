"""Provide the native managed overlay interface for the Molecule fixture."""

import os
from pathlib import Path

import yaml


def load_managed_config(strict=False):
    """Load the fixture managed policy from the configured directory."""
    return yaml.safe_load((Path(os.environ["HERMES_MANAGED_DIR"]) / "config.yaml").read_text())


def apply_managed_overlay(config, strict=False):
    """Merge managed policy leaves over the user configuration."""
    def merge(base, overlay):
        result = dict(base)
        for key, value in overlay.items():
            if isinstance(result.get(key), dict) and isinstance(value, dict):
                result[key] = merge(result[key], value)
            else:
                result[key] = value
        return result

    return merge(config, load_managed_config(strict=strict))
