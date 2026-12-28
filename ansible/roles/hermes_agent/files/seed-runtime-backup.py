"""Restore Hermes last-good rotation without changing installer-owned snapshots."""

import os
import re
import stat
import sys
import tempfile
import time
from pathlib import Path


def seed(source, home, check):
    """Run as the runtime user, using only the already validated Agent policy."""
    root = home / "backups/config"
    if root.resolve() != root or os.getuid() == 0:
        raise ValueError(
            "Require a canonical Agent backup path and a non-root identity"
        )
    newest = max(root.glob("config.yaml.good.*"), default=None)
    if newest is None:
        return False
    info = newest.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Invalid last-good snapshot")
    if os.access(newest, os.R_OK):
        return False
    if (
        info.st_uid != 0
        or stat.S_IMODE(info.st_mode) != 0o600
        or not re.fullmatch(r"config\.yaml\.good\.\d{8}-\d{6}", newest.name)
    ):
        raise ValueError("Unexpected inaccessible last-good snapshot")
    dest = root / time.strftime("config.yaml.good.%Y%m%d-%H%M%S")
    if dest <= newest:
        raise ValueError("Check clock and backup chronology before retrying")
    data = source.read_bytes()
    if not data or data != (home / "config.yaml").read_bytes():
        raise ValueError("Expected identical managed and runtime Agent policies")
    if not check:
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as staged:
            try:
                staged.write(data)
                staged.flush()
                os.fsync(staged.fileno())
                os.link(staged.name, dest, follow_symlinks=False)
            finally:
                Path(staged.name).unlink(missing_ok=True)
    return True


if __name__ == "__main__":
    changed = seed(Path(sys.argv[1]), Path(sys.argv[2]), "--check" in sys.argv[3:])
    print("changed" if changed else "current")
