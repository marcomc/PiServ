"""Exercise CLI installation, alias adoption, preservation, and removal."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1]


class CliLifecycleTests(unittest.TestCase):
    def test_existing_aliases_are_adopted_and_unrelated_text_survives(self):
        with tempfile.TemporaryDirectory(prefix="PiServ test ") as home:
            root = Path(home)
            zshrc = root / ".zshrc"
            existing = ("# Other user configuration\n"
                        "export EXAMPLE=value\n"
                        "# Hermes CLI: PiServ by default; retain the local installation explicitly.\n"
                        "alias hermes='hermes-piserv'\n"
                        f"alias hermes-local='{home}/.local/bin/hermes'\n")
            zshrc.write_text(existing)
            env = dict(os.environ, HOME=home)
            local = root / ".local/bin/hermes"
            local.parent.mkdir(parents=True)
            local.write_text("#!/bin/sh\nprintf 'LOCAL_CLI_OK\\n'\n")
            local.chmod(0o755)

            def run(action):
                return subprocess.run(["python3", str(TOOLS / "hermes_cli.py"), action],
                                      env=env, capture_output=True, text=True, check=False)

            target = root / ".local/bin/hermes-piserv"
            self.assertEqual(run("install").returncode, 0)
            self.assertIn('alias hermes=\'"$HOME/.local/bin/hermes-piserv"\'', zshrc.read_text())
            aliases = subprocess.run(["zsh", "-f", "-c", 'source "$HOME/.zshrc"; alias hermes'],
                                     env=env, text=True, capture_output=True, check=False)
            self.assertEqual(aliases.returncode, 0, aliases.stderr)
            self.assertIn("hermes-piserv", aliases.stdout)
            local_run = subprocess.run(["zsh", "-f", "-c", 'source "$HOME/.zshrc"; eval hermes-local'],
                                       env=env, text=True, capture_output=True, check=False)
            self.assertEqual(local_run.returncode, 0, local_run.stderr)
            self.assertIn("LOCAL_CLI_OK", local_run.stdout)
            ssh = root / "ssh"
            ssh.write_text("#!/bin/sh\nprintf 'REMOTE_CLI_OK\\n'\n")
            ssh.chmod(0o755)
            env["PATH"] = str(root) + os.pathsep + env.get("PATH", "")
            remote_run = subprocess.run(["zsh", "-f", "-c", 'source "$HOME/.zshrc"; eval hermes'],
                                        env=env, text=True, capture_output=True, check=False)
            self.assertEqual(remote_run.returncode, 0, remote_run.stderr)
            self.assertIn("REMOTE_CLI_OK", remote_run.stdout)
            self.assertEqual(run("install").returncode, 0)
            self.assertEqual(run("status").returncode, 0)
            self.assertTrue(target.is_file())
            self.assertEqual(run("remove").returncode, 0)
            self.assertFalse(target.exists())
            self.assertTrue(local.exists())
            self.assertEqual(zshrc.read_text(), "# Other user configuration\nexport EXAMPLE=value\n")
            self.assertEqual(run("remove").returncode, 0)

    def test_foreign_alias_and_symlink_are_untouched(self):
        with tempfile.TemporaryDirectory() as home:
            root = Path(home)
            zshrc = root / ".zshrc"
            zshrc.write_text("alias hermes='someone-else'\n")
            env = dict(os.environ, HOME=home)
            command = ["python3", str(TOOLS / "hermes_cli.py"), "install"]
            self.assertNotEqual(subprocess.run(command, env=env, capture_output=True).returncode, 0)
            self.assertEqual(zshrc.read_text(), "alias hermes='someone-else'\n")
            zshrc.unlink()
            other = root / "elsewhere"
            other.write_text("keep\n")
            zshrc.symlink_to(other)
            self.assertNotEqual(subprocess.run(command, env=env, capture_output=True).returncode, 0)
            self.assertEqual(other.read_text(), "keep\n")

    def test_external_parent_and_hardlink_are_untouched(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as outside:
            root = Path(home)
            env = dict(os.environ, HOME=home)
            command = ["python3", str(TOOLS / "hermes_cli.py"), "install"]
            (root / ".local").symlink_to(outside, target_is_directory=True)
            self.assertNotEqual(subprocess.run(command, env=env, capture_output=True).returncode, 0)
            self.assertFalse((Path(outside) / "bin/hermes-piserv").exists())
            (root / ".local").unlink()
            target = root / ".local/bin/hermes-piserv"
            target.parent.mkdir(parents=True)
            target.write_bytes((TOOLS / "hermes-piserv").read_bytes())
            target.chmod(0o755)
            linked = root / "other-link"
            os.link(target, linked)
            self.assertNotEqual(subprocess.run(command, env=env, capture_output=True).returncode, 0)
            self.assertEqual(target.stat().st_ino, linked.stat().st_ino)


if __name__ == "__main__":
    unittest.main()
