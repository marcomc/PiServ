"""Verify four generic external credentials survive an isolated backup and restore."""

import grp
import importlib.util
import json
import os
import pwd
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "hermes_backup", ROOT / "ansible/roles/hermes_agent/files/backup-state.py"
)
BACKUP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BACKUP)


@unittest.skipUnless(
    Path("/.dockerenv").exists()
    and os.geteuid() == 0
    and os.getenv("PISERV_BACKUP_REGISTRATION_FIXTURE") == "1",
    "requires an explicitly enabled disposable root-owned container",
)
class ExternalRegistrationTest(unittest.TestCase):
    def test_four_files_with_distinct_ownership_and_modes(self):
        self.assertNotEqual(subprocess.run(["getent", "group", "hermes-agent"],
                                           capture_output=True, check=False).returncode, 0)
        subprocess.run(["groupadd", "--system", "hermes-agent"], check=True)
        subprocess.run(["useradd", "--system", "--gid", "hermes-agent", "hermes-agent"], check=True)
        uid = pwd.getpwnam("hermes-agent").pw_uid
        gid = grp.getgrnam("hermes-agent").gr_gid
        with tempfile.TemporaryDirectory(prefix="hermes-backup-registration-", dir="/srv") as temporary:
            base = Path(temporary)
            base.chmod(0o755)
            home = base / "home"
            home.mkdir(mode=0o700)
            os.chown(home, uid, gid)
            config = home / "config.yaml"
            config.write_text("mcp_servers: {manual: {command: fixture}}\ntelemetry: {shared_metrics: false}\n")
            os.chown(config, uid, gid)
            config.chmod(0o600)
            files = []
            for parent_name, names, mode, owner_group in (
                ("connector", ("key", "password"), 0o640, gid),
                ("web", ("password", "environment"), 0o600, 0),
            ):
                parent = base / parent_name
                parent.mkdir(mode=0o750)
                os.chown(parent, 0, gid)
                for name in names:
                    path = parent / name
                    path.write_text("synthetic fixture " + parent_name + " " + name)
                    os.chown(path, 0, owner_group)
                    path.chmod(mode)
                    files.append(path)
            BACKUP.validate_external_sources(home, files)
            artifact_dir = base / "artifacts"
            artifact_dir.mkdir(mode=0o755)
            artifact = artifact_dir / "fixture-artifact"
            artifact.write_bytes(b"synthetic external artifact")
            artifact.chmod(0o644)
            install = base / "install"
            install.mkdir(mode=0o755)
            managed = install / ".hermes-managed"
            managed.mkdir(mode=0o750)
            os.chown(managed, 0, gid)
            for name in ("config.yaml", "tool-policy.json"):
                path = managed / name
                path.write_text("fixture policy")
                os.chown(path, 0, gid)
                path.chmod(0o640)
            guard = install / ".hermes-managed-guard.py"
            guard.write_text("fixture guard")
            guard.chmod(0o644)
            state = install / ".hermes-venv-managed.yml"
            state.write_text("fixture runtime")
            state.chmod(0o600)
            stage = BACKUP.private_stage(home)
            self.assertFalse(stage.exists())
            stage.mkdir(mode=0o750)
            os.chown(stage, 0, gid)
            self.addCleanup(shutil.rmtree, stage, ignore_errors=True)
            old_gid = os.getegid()
            try:
                os.setegid(gid)
                BACKUP.stage_private(home, stage, managed, guard, files)
            finally:
                os.setegid(old_gid)
            output = base / "output"
            output.mkdir(mode=0o700)
            os.chown(output, uid, gid)
            child = os.fork()
            if child == 0:
                try:
                    os.setgid(gid)
                    os.setuid(uid)
                    BACKUP.backup(home, output, 30, stage, True, [artifact])
                except BaseException:
                    os._exit(1)
                os._exit(0)
            _, status = os.waitpid(child, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)
            archives = list(output.glob("hermes-backup-*.zip"))
            self.assertEqual(len(archives), 1)
            restored = base / "restore"
            restored.mkdir(mode=0o700)
            BACKUP.restore(archives[0], restored)
            self.assertEqual((restored / "config.yaml").read_bytes(), config.read_bytes())
            artifacts = json.loads((restored / BACKUP.ARTIFACTS / "inventory.json").read_text())
            self.assertEqual(len(artifacts), 1)
            self.assertEqual(artifacts[0]["source"], str(artifact))
            self.assertEqual((restored / BACKUP.ARTIFACTS / artifacts[0]["entry"]).read_bytes(),
                             artifact.read_bytes())
            inventory = json.loads((restored / BACKUP.EXTERNAL / "inventory.json").read_text())
            self.assertEqual({entry["source"] for entry in inventory}, {str(path) for path in files})
            for entry in inventory:
                original = Path(entry["source"])
                recovered = restored / BACKUP.EXTERNAL / entry["entry"]
                self.assertEqual(recovered.read_bytes(), original.read_bytes())
                before, after = original.stat(), recovered.stat()
                self.assertEqual((after.st_uid, after.st_gid, after.st_mode & 0o777),
                                 (before.st_uid, before.st_gid, before.st_mode & 0o777))


if __name__ == "__main__":
    unittest.main()
