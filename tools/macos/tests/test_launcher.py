"""Exercise the Makefile without changing the user's installed launcher."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1]
NAME = "Hermes Agent (System Trust).command"


class LauncherLifecycleTests(unittest.TestCase):
    def test_install_status_remove_and_preserve_foreign_file(self):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home)
            root = Path(home)
            fixture = root / "fixture"
            fixture.mkdir()
            for name in ("Makefile", "hermes_cli.py", "hermes_desktop.py", "hermes-piserv"):
                shutil.copy2(TOOLS / name, fixture / name)
            codesign = fixture / "codesign"
            codesign.write_text("#!/bin/sh\nexit 0\n")
            codesign.chmod(0o755)
            source = fixture / "hermes-desktop-system-trust.command"
            source.write_bytes((TOOLS / source.name).read_bytes().replace(
                b"/usr/bin/codesign", os.fsencode(codesign),
            ))
            source.chmod(0o755)
            local = root / ".local/bin/hermes"
            local.parent.mkdir(parents=True)
            local.write_text("#!/bin/sh\nexit 0\n")
            local.chmod(0o755)

            def run(target):
                return subprocess.run(
                    ["make", "--no-print-directory", target], cwd=fixture,
                    env=env, text=True, capture_output=True, check=False,
                )

            launcher = Path(home) / "Applications" / NAME
            self.assertNotEqual(run("status").returncode, 0)
            self.assertEqual(run("install").returncode, 0)
            self.assertEqual(run("install").returncode, 0)
            self.assertEqual(run("status").returncode, 0)
            launcher.write_text("user-owned launcher\n")
            self.assertNotEqual(run("install").returncode, 0)
            self.assertNotEqual(run("remove").returncode, 0)
            self.assertEqual(launcher.read_text(), "user-owned launcher\n")
            self.assertTrue((root / ".local/bin/hermes-piserv").exists())
            launcher.unlink()
            unrelated = Path(home) / "unrelated"
            unrelated.write_text("keep\n")
            launcher.symlink_to(unrelated)
            self.assertNotEqual(run("install").returncode, 0)
            self.assertNotEqual(run("remove").returncode, 0)
            self.assertEqual(unrelated.read_text(), "keep\n")
            launcher.unlink()
            self.assertEqual(run("install").returncode, 0)
            self.assertEqual(run("remove").returncode, 0)
            self.assertFalse(launcher.exists())
            self.assertEqual(run("remove").returncode, 0)


if __name__ == "__main__":
    unittest.main()
