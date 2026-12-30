"""Provide an empty plugin catalog for the Molecule fixture."""


def discover_plugins():
    """The fixture does not install external plugins."""


def get_plugin_toolsets():
    """Return no external plugin toolsets."""
    return []
