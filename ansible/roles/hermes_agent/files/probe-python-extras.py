#!/usr/bin/env python3
"""Check Hermes PM's selected environment without installing dependencies."""

import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) < 3:
        raise SystemExit("Expected a Hermes checkout and at least one extra")
    project = Path(sys.argv[1]).resolve(strict=True)
    sys.path.insert(0, str(project))
    from pm.client import venv_is_current

    return 0 if venv_is_current(extras=sys.argv[2:]) else 1


if __name__ == "__main__":
    try:
        result = main()
    except Exception as exc:
        print(f"Hermes PM extras probe failed: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    raise SystemExit(result)
