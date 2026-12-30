#!/usr/bin/env python3
"""Import required extra modules from the currently selected interpreter."""

import importlib
import sys


def main() -> int:
    if len(sys.argv) < 2:
        print("Expected at least one import name", file=sys.stderr)
        return 2
    for module in sys.argv[1:]:
        importlib.import_module(module)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
