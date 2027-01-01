"""Exercise backup ordering in a disposable Linux container.

The fixture uses the real backup tasks and templates. Only runtime-policy
inspection and systemd activation are substituted; no Hermes process is run.
"""

import hashlib
import importlib.util
import multiprocessing
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "ansible/roles/hermes_agent"
ENABLED = (
    os.environ.get("PISERV_BACKUP_ORDER_FIXTURE") == "1"
    and Path("/.dockerenv").exists()
    and os.geteuid() == 0
)


@unittest.skipUnless(ENABLED, "requires the disposable root Linux container")
class BackupOrderTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/var/lib")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.root.chmod(0o755)
        self.role = self.root / "roles/hermes_agent"
        self.role.mkdir(parents=True)
        for directory in ("defaults", "vars", "tasks", "files", "templates", "handlers"):
            shutil.copytree(ROLE / directory, self.role / directory)
        self.home = self.root / "home"
        self.install = self.root / "install"
        self.credential = self.root / "credential"
        self.artifact = self.root / "artifact"
        self.timer = self.root / "timer-active"
        self.unit = Path("/etc/systemd/system") / ("fixture-" + self.root.name + ".timer")
        self.service = self.unit.with_suffix(".service")
        self.stage = self.unit.with_name("fixture-stage-" + self.root.name + ".service")
        self.play = self.root / "play.yml"
        self.env = os.environ.copy()
        self.env.update({
            "ANSIBLE_ROLES_PATH": str(self.root / "roles"),
            "ANSIBLE_LOCAL_TEMP": str(self.root / "local-tmp"),
            "ANSIBLE_REMOTE_TEMP": "/tmp/ansible-backup-order-fixture",
            "ANSIBLE_PIPELINING": "true",
            "ANSIBLE_SHELL_ALLOW_WORLD_READABLE_TEMP": "true",
        })
        tasks = self.role / "tasks"
        # Runtime inspection is isolated from the real host and checkout.
        (tasks / "inspect-runtime.yml").write_text(yaml.safe_dump([
            {"name": "Inspect fixture checkout", "ansible.builtin.stat": {
                "path": "{{ hermes_agent_install_dir }}/.git"}, "register": "hermes_agent_checkout"},
            {"name": "Select fixture core", "ansible.builtin.set_fact": {
                "hermes_agent_runtime_venv": "{{ hermes_agent_install_dir }}/venv"}},
        ]))
        (tasks / "validate-service-policy.yml").write_text(yaml.safe_dump([
            {"name": "Resolve fixture service selection", "become": True, "become_user": "nobody",
             "ansible.builtin.script": {
                 "cmd": "resolve-runtime-python.py {{ hermes_agent_install_dir }} {{ hermes_agent_home }}",
                 "executable": "/usr/bin/python3"},
             "register": "hermes_agent_user_selection", "changed_when": False, "check_mode": False},
        ]))
        # Substitute only the systemd activation call. The actual templates,
        # state records, permissions and preflights still run.
        backup = tasks / "backup.yml"
        entries = yaml.safe_load(backup.read_text())
        timer = next(t for t in entries if t["name"] == "Configure Hermes Agent backups")
        activate = timer["block"][-1]
        del activate["ansible.builtin.systemd_service"]
        activate["ansible.builtin.copy"] = {
            "content": "enabled\n", "dest": "{{ fixture_timer }}", "mode": "0600",
        }
        backup.write_text("---\n" + yaml.safe_dump(entries, sort_keys=False))
        self.variables = {
            "hermes_agent_user": "nobody", "hermes_agent_group": "nogroup",
            "hermes_agent_home": str(self.home), "hermes_agent_install_dir": str(self.install),
            "hermes_agent_backup_dir": str(self.root / "backups"),
            "hermes_agent_backup_group": "nogroup", "hermes_agent_manage_backup": True,
            "hermes_agent_backup_service_name": self.service.name,
            "hermes_agent_backup_stage_service_name": self.stage.name,
            "hermes_agent_backup_timer_name": self.unit.name,
            "hermes_agent_backup_service_managed_state_file": str(self.root / "service-state"),
            "hermes_agent_backup_timer_managed_state_file": str(self.root / "timer-state"),
            "hermes_agent_backup_external_files": [str(self.credential)],
            "hermes_agent_backup_external_artifact_files": [str(self.artifact)],
            "fixture_timer": str(self.timer),
        }
        self.write_play("backup-finalize.yml")

    def write_play(self, entry):
        self.play.write_text("---\n" + yaml.safe_dump([{
            "name": "Exercise backup ordering", "hosts": "localhost", "connection": "local",
            "gather_facts": False, "vars": self.variables,
            "tasks": [{"name": "Run role entrypoint", "ansible.builtin.include_role": {
                "name": "hermes_agent", "tasks_from": entry}}],
        }], sort_keys=False))

    def run_play(self, check=False, success=True):
        cmd = ["ansible-playbook", "-i", "localhost,", str(self.play)]
        if check:
            cmd.append("--check")
        result = subprocess.run(cmd, env=self.env, cwd=self.root, text=True,
                                capture_output=True, timeout=120, check=False)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result.stdout

    def install_fixture(self):
        self.home.mkdir(mode=0o700)
        os.chown(self.home, 65534, 65534)
        (self.install / "venv/bin").mkdir(parents=True)
        (self.install / "venv/bin/python").symlink_to("/usr/bin/python3")
        state = self.home / "installs" / hashlib.sha256(
            str(self.install).encode()).hexdigest()[:16]
        selected = state / "environments" / ("a" * 32) / "venv"
        selected.mkdir(parents=True)
        (selected / "pyvenv.cfg").write_text("fixture\n")
        (state / "facts.json").write_text(json.dumps({
            "packages": {"venv": {"environment": str(selected)}}}))
        for path in (self.home / "installs", *sorted((self.home / "installs").rglob("*"))):
            os.chown(path, 65534, 65534)
        self.credential.write_text("synthetic\n")
        self.credential.chmod(0o600)
        self.artifact.write_text("synthetic\n")
        self.artifact.chmod(0o755)

    def test_fresh_preview_convergence_and_unsafe_replacement(self):
        self.assertIn("requires the Agent bootstrap", self.run_play(check=True))
        self.assertFalse(self.timer.exists())
        self.install_fixture()
        self.run_play(check=True)
        self.assertFalse(self.timer.exists())
        self.run_play()
        self.assertTrue(self.timer.exists())
        self.assertIn("--pm-checkout", self.service.read_text())
        self.assertIn("--external-artifact", self.service.read_text())
        self.assertIn(str(self.credential), self.stage.read_text())
        self.assertIn("changed=0", self.run_play(check=True).split("PLAY RECAP")[-1])
        self.assertIn("changed=0", self.run_play().split("PLAY RECAP")[-1])
        before = {p: p.read_bytes() for p in (self.unit, self.service, self.stage, self.timer)}
        self.credential.chmod(0o644)
        self.run_play(success=False)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.credential.unlink()
        self.run_play(check=True, success=False)
        self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_host_readable_home_artifact_is_rejected_for_writer(self):
        self.install_fixture()
        with tempfile.TemporaryDirectory(dir="/home") as directory:
            parent = Path(directory)
            parent.chmod(0o755)
            artifact = parent / "fixture-artifact"
            artifact.write_text("synthetic\n")
            artifact.chmod(0o644)
            host_check = subprocess.run([
                "sudo", "-n", "-u", "nobody", "/usr/bin/python3", "-I",
                str(ROLE / "files/backup-state.py"), "check-sources",
                str(self.home), "artifact", str(artifact),
            ], text=True, capture_output=True, check=False)
            self.assertEqual(host_check.returncode, 0, host_check.stderr)
            self.variables["hermes_agent_backup_external_artifact_files"] = [str(artifact)]
            self.write_play("backup-finalize.yml")
            output = self.run_play(check=True, success=False)
            self.assertIn("ProtectHome or PrivateTmp", output)
            self.assertFalse(self.timer.exists())
            self.assertFalse(self.service.exists())

    def test_writer_hidden_artifacts_rejected_before_publication(self):
        self.install_fixture()
        for directory in ("/home", "/root", "/tmp", "/var/tmp", "/run/user"):
            with self.subTest(directory=directory):
                self.variables["hermes_agent_backup_external_artifact_files"] = [
                    directory + "/fixture-artifact"]
                self.write_play("backup-finalize.yml")
                output = self.run_play(check=True, success=False)
                self.assertIn("ProtectHome or PrivateTmp", output)
                self.assertFalse(self.timer.exists())
                self.assertFalse(self.service.exists())

    def test_invalid_timer_record_preserves_existing_service(self):
        self.install_fixture()
        self.run_play()
        before = self.service.read_bytes()
        (self.root / "timer-state").write_text("name: invalid\nsha256: bad\n")
        self.variables["hermes_agent_backup_service_name"] = "fixture-renamed.service"
        self.write_play("backup-finalize.yml")
        output = self.run_play(success=False)
        self.assertIn("managed state must be a root-owned", output)
        self.assertEqual(self.service.read_bytes(), before)
        self.assertFalse(Path("/etc/systemd/system/fixture-renamed.service").exists())

    def test_finalizer_enforces_shared_backup_policy_before_publication(self):
        self.install_fixture()
        self.variables.update(hermes_agent_backup_retention_days=7,
                              hermes_agent_backup_randomized_delay="24h")
        self.write_play("backup-finalize.yml")
        self.run_play()
        self.assertIn("--retention-days 7 ", self.service.read_text())
        self.assertIn("RandomizedDelaySec=24h\n", self.unit.read_text())
        before = {p: p.read_bytes() for p in (self.unit, self.service, self.stage, self.timer)}
        valid = self.variables.copy()
        for key, value in (("retention_days", 0), ("retention_days", 3651),
                           ("retention_days", True), ("randomized_delay", "25h"),
                           ("randomized_delay", "0s"), ("timezone", "UTC\nBad"),
                           ("stage_service_name", self.service.name),
                           ("timer_managed_state_file", str(self.root / "service-state"))):
            with self.subTest(key=key, value=value):
                self.variables = {**valid, "hermes_agent_backup_" + key: value}
                self.write_play("backup-finalize.yml")
                output = self.run_play(check=key == "timezone", success=False)
                self.assertIn("Invalid Hermes backup policy", output)
                self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_incomplete_install_rejected(self):
        self.home.mkdir()
        (self.home / "installs").mkdir()
        self.run_play(check=True, success=False)
        self.assertFalse(self.timer.exists())

    def test_deferred_preflight_rejects_missing_and_unsafe_sources(self):
        self.install_fixture()
        self.variables["hermes_agent_defer_backup"] = True
        tasks = [
            {"name": "Inspect runtime account", "ansible.builtin.getent": {
                "database": "passwd", "key": "nobody"}, "check_mode": False},
            {"name": "Record runtime account", "ansible.builtin.set_fact": {
                "hermes_agent_runtime_user_available": True}},
            {"name": "Validate explicit sources", "ansible.builtin.import_tasks":
             "validate-backup-storage.yml"},
            {"name": "Validate artifacts before mutation", "ansible.builtin.import_tasks":
             "validate-backup-artifacts-preflight.yml"},
            {"name": "Simulate first mutation", "ansible.builtin.copy": {
                "content": "mutated", "dest": "{{ fixture_timer }}"}},
        ]
        (self.role / "tasks/preflight-test.yml").write_text("---\n" + yaml.safe_dump(tasks))
        self.write_play("preflight-test.yml")
        self.run_play(check=True)
        for path, mode in ((self.credential, 0o644), (self.artifact, 0o600)):
            with self.subTest(path=path):
                original = path.stat().st_mode & 0o777
                path.chmod(mode)
                self.run_play(success=False)
                self.assertFalse(self.timer.exists())
                path.chmod(original)
                path.unlink()
                self.run_play(success=False)
                self.assertFalse(self.timer.exists())
                path.write_text("synthetic\n")
                path.chmod(original)

    def test_existing_account_uses_intended_groups_then_actual_access(self):
        import grp
        import pwd
        self.install_fixture()
        account = pwd.getpwnam("nobody")
        backup = grp.getgrnam("backup")
        self.assertNotIn(backup.gr_gid, os.getgrouplist("nobody", account.pw_gid))
        self.variables["hermes_agent_backup_group"] = backup.gr_name
        self.variables["hermes_agent_runtime_user_available"] = True
        os.chown(self.artifact, 0, backup.gr_gid)
        self.artifact.chmod(0o640)
        self.write_play("validate-backup-artifacts-preflight.yml")
        self.run_play(check=True)
        self.run_play()
        self.variables["hermes_agent_backup_identity_pending"] = True
        self.write_play("backup-finalize.yml")
        self.assertIn("Backup finalization is deferred", self.run_play(check=True))
        self.run_play(success=False)
        self.assertFalse(self.timer.exists())
        del self.variables["hermes_agent_backup_identity_pending"]
        self.write_play("validate-backup-artifacts.yml")
        self.run_play(success=False)
        subprocess.run(["usermod", "-aG", backup.gr_name, "nobody"], check=True)
        try:
            self.run_play()
            self.variables["hermes_agent_backup_group"] = "nogroup"
            self.write_play("validate-backup-artifacts-preflight.yml")
            self.run_play(success=False)
            os.chown(self.artifact, account.pw_uid, account.pw_gid)
            self.artifact.chmod(0o600)
            self.run_play()
        finally:
            subprocess.run(["gpasswd", "-d", "nobody", backup.gr_name], check=True)

    def test_uncreated_account_rejects_unreadable_artifact(self):
        self.install_fixture()
        self.variables["hermes_agent_user"] = "fixture-absent-user"
        self.artifact.chmod(0o600)
        tasks = [
            {"name": "Record absent account", "ansible.builtin.set_fact": {
                "hermes_agent_runtime_user_available": False}},
            {"name": "Validate future access", "ansible.builtin.import_tasks":
             "validate-backup-artifacts-preflight.yml"},
            {"name": "Simulate first mutation", "ansible.builtin.copy": {
                "content": "mutated", "dest": "{{ fixture_timer }}"}},
        ]
        (self.role / "tasks/future-test.yml").write_text("---\n" + yaml.safe_dump(tasks))
        self.write_play("future-test.yml")
        self.run_play(success=False)
        self.assertFalse(self.timer.exists())
        self.artifact.chmod(0o644)
        self.run_play(check=True)
        self.assertFalse(self.timer.exists())

    def test_concurrent_webui_publication_cannot_be_staged(self):
        def load_module(name, path):
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module

        backup = load_module("backup_state", ROLE / "files/backup-state.py")
        credentials = load_module("webui_credentials", ROOT / "ansible/roles/hermes_webui/files/credentials.py")
        web = self.root / "webui"
        web.mkdir(mode=0o755)
        credentials.reconcile(web, check=False, rotate=False, password="old", environment="FIXTURE=1")
        ctx = multiprocessing.get_context("fork")
        published, release = ctx.Event(), ctx.Event()
        original_publish = credentials.publish

        def paused_publish(path, content, directory):
            original_publish(path, content, directory)
            if path.name == ".hermes-webui-password":
                published.set()
                if not release.wait(10):
                    raise RuntimeError("Fixture publication timed out")

        def rotate():
            credentials.publish = paused_publish
            credentials.reconcile(web, check=False, rotate=True, password="new", environment="FIXTURE=1")

        writer = ctx.Process(target=rotate)
        writer.start()
        stage = self.root / "stage"
        stage.mkdir()
        paths = [web / ".hermes-webui-password", web / ".env"]
        try:
            self.assertTrue(published.wait(10))
            with self.assertRaisesRegex(ValueError, "publication is busy"):
                backup.stage_external(stage, self.home, paths)
            self.assertFalse((stage / backup.EXTERNAL).exists())
        finally:
            release.set()
            writer.join(10)
        self.assertEqual(writer.exitcode, 0)
        backup.stage_external(stage, self.home, paths)
        staged = stage / backup.EXTERNAL
        self.assertEqual((staged / "0000").read_bytes(), b"new\n")
        self.assertTrue((staged / "0001").read_bytes().endswith(b"HERMES_WEBUI_PASSWORD=new\n"))

    def test_deferred_backup_never_runs_teardown(self):
        # Exercise the actual configure.yml import with backup management off.
        last = yaml.safe_load((ROLE / "tasks/configure.yml").read_text())[-1]
        (self.role / "tasks/defer-test.yml").write_text("---\n" + yaml.safe_dump([last]))
        self.variables.update({"hermes_agent_defer_backup": True,
                               "hermes_agent_manage_backup": False})
        self.timer.write_text("existing timer\n")
        self.write_play("defer-test.yml")
        self.assertIn("changed=0", self.run_play().split("PLAY RECAP")[-1])
        self.assertEqual(self.timer.read_text(), "existing timer\n")


if __name__ == "__main__":
    unittest.main()
