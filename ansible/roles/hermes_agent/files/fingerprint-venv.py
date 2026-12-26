"""Fingerprint the selected environment without following symlinks inside it."""

import hashlib
import os
import stat
import sys
from pathlib import Path

root = Path(sys.argv[1])
python = (root / "bin/python").resolve(strict=True)
if not python.is_file() or python.is_relative_to("/root"):
    raise SystemExit("Expected an interpreter outside the root account's home")

digest = hashlib.sha256()
for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
    relative = path.relative_to(root).as_posix()
    metadata = path.lstat()
    mode = stat.S_IMODE(metadata.st_mode)
    if path.is_symlink():
        record = f"L\0{relative}\0{mode:o}\0{os.readlink(path)}\0".encode()
    elif path.is_file():
        record = f"F\0{relative}\0{mode:o}\0".encode() + path.read_bytes()
    elif path.is_dir():
        record = f"D\0{relative}\0{mode:o}\0".encode()
    else:
        raise SystemExit(f"unsupported venv entry: {relative}")
    digest.update(record)
print(digest.hexdigest())
