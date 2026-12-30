"""Authenticate Hermes installation and private service paths."""

import grp
import pwd
import stat
import sys
from pathlib import Path

root, home = map(Path, sys.argv[1:3])
uid = pwd.getpwnam(sys.argv[3]).pw_uid
gid = grp.getgrnam(sys.argv[4]).gr_gid
if not uid or not gid or home.resolve() != home or root.resolve() != root:
    raise SystemExit("Unsafe Agent runtime paths or identity")
for path in (root, *root.parents, *home.parents):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise SystemExit("Untrusted Agent installation or home ancestor")
for path in (home, home / "workspace"):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_gid != gid or stat.S_IMODE(info.st_mode) != 0o700:
        raise SystemExit("Expected a private Agent home and workspace")
