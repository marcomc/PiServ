"""Ensure privileged PM operations cannot adopt a user-managed store."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HELPER = Path(__file__).resolve().parents[1] / "files/resolve-runtime-python.py"


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() == 0, "requires root on Linux")
class CoreIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/root")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.checkout = Path("/opt/hermes-agent")
        key = hashlib.sha256(str(self.checkout).encode()).hexdigest()[:16]
        self.environments = self.home / "installs" / key / "environments"
        self.environments.mkdir(parents=True)
        self.environments.chmod(0o750)

    def inspect(self):
        return subprocess.run(
            [sys.executable, str(HELPER), str(self.checkout), str(self.home), "--core"],
            capture_output=True, text=True, check=False,
        )

    def test_reject_unsafe_paths_before_core_discovery(self):
        self.assertIn("missing its selection", self.inspect().stderr)
        for path in (self.home, self.home / "installs", self.environments):
            with self.subTest(path=path):
                path.chmod(0o770)
                self.assertIn("Unsafe Hermes", self.inspect().stderr)
                path.chmod(0o750)
                os.chown(path, 65534, 65534)
                self.assertIn("Unsafe Hermes", self.inspect().stderr)
                os.chown(path, 0, 0)

    def test_reject_symlinked_core(self):
        renamed = self.home / "other"
        self.environments.rename(renamed)
        self.environments.symlink_to(renamed, target_is_directory=True)
        self.assertIn("symbolic link", self.inspect().stderr)


if __name__ == "__main__":
    unittest.main()
