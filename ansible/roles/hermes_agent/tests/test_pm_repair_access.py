"""Check temporary access to the PM generation directory on Linux."""

import grp
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

HELPER = Path(__file__).resolve().parents[1] / "files/pm-repair-access.py"


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() == 0, "requires root on Linux")
class PMRepairAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/root")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.checkout = Path("/opt/hermes-agent")
        key = hashlib.sha256(str(self.checkout).encode()).hexdigest()[:16]
        self.environments = self.home / "installs" / key / "environments"
        self.environments.mkdir(parents=True)
        self.environments.chmod(0o750)
        self.group = grp.getgrgid(os.getgid()).gr_name

    def run_helper(self, action):
        return subprocess.run(
            [sys.executable, str(HELPER), str(self.home), str(self.checkout), action, self.group],
            capture_output=True, text=True, check=False,
        )

    def test_grant_and_revoke(self):
        self.assertEqual(self.run_helper("grant").returncode, 0)
        self.assertEqual(stat.S_IMODE(self.environments.stat().st_mode), 0o770)
        self.assertNotEqual(self.run_helper("grant").returncode, 0)
        self.assertEqual(self.run_helper("revoke").returncode, 0)
        self.assertEqual(stat.S_IMODE(self.environments.stat().st_mode), 0o750)

    def test_symlink_and_unexpected_mode_are_rejected(self):
        self.environments.chmod(0o777)
        self.assertNotEqual(self.run_helper("grant").returncode, 0)
        self.environments.rmdir()
        target = self.home / "target"
        target.mkdir(mode=0o750)
        self.environments.symlink_to(target, target_is_directory=True)
        self.assertNotEqual(self.run_helper("grant").returncode, 0)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o750)


if __name__ == "__main__":
    unittest.main()
