"""Verify the wrapper and diagnostic use the selected SSH destination."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1]


class SshTargetTests(unittest.TestCase):
    def test_default_and_override(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ssh = root / "ssh"
            ssh.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$SSH_TEST_LOG"\n')
            ssh.chmod(0o755)
            for value in (None, "other-host"):
                env = dict(os.environ, PATH=directory + os.pathsep + os.environ.get("PATH", ""),
                           SSH_TEST_LOG=str(root / "args"))
                env.pop("PISERV_SSH_TARGET", None)
                if value:
                    env["PISERV_SSH_TARGET"] = value
                for command in ([str(TOOLS / "hermes-piserv")], ["make", "--no-print-directory", "test-connection"]):
                    subprocess.run(command, cwd=TOOLS, env=env, check=True, capture_output=True)
                    arguments = (root / "args").read_text().splitlines()
                    self.assertEqual(arguments[arguments.index("--") + 1], value or "piserv")


if __name__ == "__main__":
    unittest.main()
