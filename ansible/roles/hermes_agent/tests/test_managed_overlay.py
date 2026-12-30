"""Focused tests for the managed overlay migration and startup checks."""

import functools
import importlib.util
import io
import json
import os
import pwd
import stat
import subprocess
import sys
import tempfile
import traceback
import unittest
import zipfile
from types import SimpleNamespace
from unittest import mock
from pathlib import Path


def load_module(name):
    path = Path(__file__).resolve().parents[1] / "files" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Capture before any test drops privileges. CI checkouts may be root-only.
MIGRATION_SOURCE = (Path(__file__).resolve().parents[1] / "files/migrate-user-config.py").read_bytes()
migration = load_module("migrate-user-config")
guard = load_module("managed-guard")
backup = load_module("backup-state")


def unprivileged_runtime(test):
    """Run filesystem migration tests as a real non-root user when CI uses sudo."""
    @functools.wraps(test)
    def run(self):
        if os.geteuid() != 0:
            return test(self)

        # Fork after imports so the test and its dependencies remain available
        # even when the checkout or Python environment is private to root.
        read_fd, write_fd = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(read_fd)
            try:
                account = None
                for name in ("nobody", "daemon"):
                    try:
                        candidate = pwd.getpwnam(name)
                    except KeyError:
                        continue
                    if candidate.pw_uid > 0 and candidate.pw_gid > 0:
                        account = candidate
                        break
                if account is None:
                    raise RuntimeError("No unprivileged test identity is available")
                os.setgroups([])
                os.setgid(account.pw_gid)
                os.setuid(account.pw_uid)
                if os.geteuid() == 0:
                    raise RuntimeError("Failed to drop root privileges")
                # A root-created per-user temporary directory may be private.
                tempfile.tempdir = "/tmp"
                result = unittest.TestResult()
                type(self)(self._testMethodName).run(result)
                report = {
                    "ok": result.wasSuccessful() and result.testsRun == 1 and not result.skipped,
                    "details": str(result.errors + result.failures + result.skipped),
                }
            except BaseException:
                report = {"ok": False, "details": traceback.format_exc()}
            try:
                with os.fdopen(write_fd, "w", encoding="utf-8") as pipe:
                    json.dump(report, pipe)
            finally:
                os._exit(0)

        os.close(write_fd)
        with os.fdopen(read_fd, encoding="utf-8") as pipe:
            report = pipe.read()
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0, "Unprivileged test process failed")
        self.assertTrue(report, "Unprivileged test process returned no result")
        outcome = json.loads(report)
        self.assertTrue(outcome["ok"], outcome["details"])

    return run


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.seed = {
            "cli": ["memory", "skills"],
            "servers": {},
        }

    def test_migration_invocations_use_system_python_and_apt_dependency(self):
        import yaml

        tasks = Path(__file__).resolve().parents[1] / "tasks"
        for filename, task_name in (
            ("configure-managed-overlay.yml", "Preserve writable configuration and existing MCP connectors before publication"),
            ("validate-mcp-compatibility.yml", "Complete pending HA validation after discovery or manual removal"),
        ):
            with self.subTest(filename=filename):
                entries = yaml.safe_load((tasks / filename).read_text())
                task = next(item for item in entries if item["name"] == task_name)
                self.assertEqual(task["ansible.builtin.command"]["argv"][:4], [
                    "/usr/bin/python3", "-I", "-B",
                    "{{ hermes_agent_install_dir }}/.hermes-migrate-user-config.py",
                ])
        entries = yaml.safe_load((tasks / "main.yml").read_text())
        packages = next(item for item in entries if item["name"] == "Install Hermes Agent system packages")
        self.assertIn("'python3-yaml'", packages["ansible.builtin.apt"]["name"])

    def test_preserves_user_connectors_and_restores_empty_legacy(self):
        user = {
            "telemetry": {"enabled": False},
            "dashboard": {"basic_auth": {"secret": "old"}, "theme": "dark"},
            "platform_toolsets": {"cli": ["memory", "unifi-network"]},
            "mcp_servers": {"unifi-network": {}, "manual": {"command": "custom"}},
        }
        legacy = {"mcp_servers": {"unifi-network": {"command": "unifi"}}}
        result = migration.migrate(user, legacy, self.seed)
        self.assertEqual(result["mcp_servers"]["unifi-network"], {"command": "unifi"})
        self.assertEqual(result["mcp_servers"]["manual"], {"command": "custom"})
        self.assertEqual(result["platform_toolsets"]["cli"], ["memory"])
        self.assertEqual(result["dashboard"], {"theme": "dark"})
        self.assertEqual(user["mcp_servers"]["unifi-network"], {})

    def test_preserves_nonempty_user_override(self):
        user = {"mcp_servers": {"unifi-network": {"command": "custom"}}}
        legacy = {"mcp_servers": {"unifi-network": {"command": "old"}}}
        self.assertEqual(
            migration.migrate(user, legacy, self.seed)["mcp_servers"]["unifi-network"],
            {"command": "custom"},
        )

    def test_native_save_empty_managed_mapping_keeps_manual_server(self):
        saved = {"mcp_servers": {"home-assistant": {}, "manual": {"command": "custom"}}}
        policy = {"mcp_servers": {"home-assistant": {"url": "https://example.invalid"}}}
        # Native merge is recursive for mappings and replaces lists.
        effective = {**saved, "mcp_servers": {
            **saved["mcp_servers"], **policy["mcp_servers"],
        }}
        self.assertTrue(guard.contains(effective, policy))
        self.assertIn("manual", effective["mcp_servers"])

    @unprivileged_runtime
    def test_isolated_migration_check_leaves_files_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            home, shadow = root / "home", root / "shadow"
            home.mkdir()
            shadow.mkdir()
            config = home / "config.yaml"
            config.write_bytes(b"model: {default: existing}\n")
            config.chmod(0o600)
            (shadow / "yaml.py").write_text("raise RuntimeError('untrusted import')\n")
            before = (config.read_bytes(), config.stat().st_mode, config.stat().st_mtime_ns)
            payload = json.dumps({"initial": True, "legacy": {}, "seed": self.seed})
            helper = root / "migrate-user-config.py"
            helper.write_bytes(MIGRATION_SOURCE)
            result = subprocess.run(
                [sys.executable, "-I", "-B", str(helper), str(config), "--check"],
                input=payload, text=True, capture_output=True, check=False,
                env={**os.environ, "PYTHONPATH": str(shadow)},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "changed")
            self.assertEqual(list(home.iterdir()), [config])
            self.assertEqual((config.read_bytes(), config.stat().st_mode, config.stat().st_mtime_ns), before)

    @unprivileged_runtime
    def test_migration_backs_up_exact_bytes_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "config.yaml"
            original = b"mcp_servers:\n  manual:\n    command: custom\n"
            path.write_bytes(original)
            path.chmod(0o600)
            payload = json.dumps({
                "initial": True,
                "legacy": {"mcp_servers": {"unifi-network": {"command": "unifi"}}},
                "seed": self.seed,
            })

            def run(mode):
                output = io.StringIO()
                with mock.patch.object(sys, "argv", ["migrate", str(path), mode]), \
                     mock.patch.object(sys, "stdin", io.StringIO(payload)), \
                     mock.patch("sys.stdout", output):
                    migration.main()
                return output.getvalue().strip()

            self.assertEqual(run("--check"), "changed")
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(run("--apply"), "changed")
            saved = list(path.parent.glob("config.yaml.pre-overlay-*"))
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0].read_bytes(), original)
            self.assertEqual(stat.S_IMODE(saved[0].stat().st_mode), 0o600)
            self.assertEqual(run("--apply"), "current")
            self.assertEqual(len(list(path.parent.glob("config.yaml.pre-overlay-*"))), 1)

    @unprivileged_runtime
    def test_migration_rejects_linked_config(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "target").write_text("x")
            (root / "config.yaml").symlink_to(root / "target")
            with self.assertRaises((ValueError, OSError)):
                migration.read_user(root / "config.yaml")

    def test_overlay_archive_requires_exact_root_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            overlay = root / backup.OVERLAY
            overlay.mkdir()
            (overlay / "config.yaml").write_bytes(b"policy")
            (overlay / "guard.py").write_bytes(b"guard")
            (overlay / "tool-policy.json").write_bytes(b"tools")
            (overlay / "venv-state.yml").write_bytes(b"runtime")
            directory = {"kind": "directory", "uid": 0, "gid": 0, "mode": 0o700, "mtime_ns": 1}
            file = dict(directory, kind="file", mode=0o640)
            records = {
                backup.OVERLAY: directory,
                backup.OVERLAY + "/config.yaml": file,
                backup.OVERLAY + "/guard.py": dict(file, mode=0o644),
                backup.OVERLAY + "/tool-policy.json": file,
                backup.OVERLAY + "/venv-state.yml": dict(file, mode=0o600),
            }
            (root / backup.OVERLAY_MANIFEST).write_text(json.dumps(records))
            fake = SimpleNamespace(st_mode=stat.S_IFREG | 0o640, st_uid=0, st_nlink=1)
            result = {}
            with zipfile.ZipFile(io.BytesIO(), "w") as archive, \
                 mock.patch.object(backup.os, "fstat", return_value=fake):
                backup.write_overlay(archive, root, result)
                self.assertEqual(archive.read(backup.OVERLAY + "/config.yaml"), b"policy")
            self.assertEqual(set(result), set(records))
            records["unexpected"] = file
            (root / backup.OVERLAY_MANIFEST).write_text(json.dumps(records))
            with zipfile.ZipFile(io.BytesIO(), "w") as archive, self.assertRaises(ValueError):
                backup.write_overlay(archive, root, {})

    @mock.patch.object(guard, "load_system_yaml", new=lambda: __import__("yaml"))
    def test_guard_rejects_fail_open_native_loader(self):
        policy = {"dashboard": {"basic_auth": {"username": "fixture"}}}
        native = SimpleNamespace(
            load_managed_config=mock.Mock(return_value={}),
            apply_managed_overlay=mock.Mock(return_value=policy),
        )
        config = SimpleNamespace(load_config=mock.Mock(return_value=policy))
        modules = {"hermes_cli.config": config, "hermes_cli.managed_scope": native,
                   "hermes_cli.plugins": SimpleNamespace(discover_plugins=lambda: None,
                                                          get_plugin_toolsets=lambda: [])}
        with mock.patch.dict(sys.modules, modules), \
             mock.patch.dict(os.environ, {"HERMES_MANAGED_DIR": "/managed"}), \
             mock.patch.object(sys, "argv", ["guard", "/managed", "agent"]), \
             mock.patch.dict(os.environ, {"HERMES_HOME": "/fixture"}), \
             mock.patch.object(guard, "check_user_config"), \
             mock.patch.object(guard, "trusted_policy", side_effect=lambda *args: (
                 b'{"allowed":["memory"],"denied":["terminal"],"dashboard_auth_required":false}' if len(args) == 3 else b"fixture"
             )), \
             mock.patch("yaml.safe_load", return_value=policy), \
             mock.patch("grp.getgrnam", return_value=SimpleNamespace(gr_gid=123)):
            with self.assertRaisesRegex(ValueError, "not loaded"):
                guard.main()
            native.load_managed_config.return_value = policy
            config.load_config.return_value = {}
            with self.assertRaisesRegex(ValueError, "not effective"):
                guard.main()
            config.load_config.return_value = {
                **policy, "platform_toolsets": {"cli": ["memory"]},
                "mcp_servers": {"manual": {"command": "custom"}},
            }
            guard.main()

    @unprivileged_runtime
    def test_ha_seed_remove_redeploy_and_explicit_reseed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "config.yaml"
            seed = {**self.seed, "ha_name": "home-assistant", "ha_server": {"url": "new", "enabled": True},
                    "servers": {"home-assistant": {"url": "initial", "enabled": True}},
                    "defaults": {"model": {"default": "initial"}, "plugins": {"enabled": ["test"]}}}
            def run(**flags):
                payload = {"legacy": {}, "seed": seed, **flags}
                with mock.patch.object(sys, "argv", ["migrate", str(path), "--apply"]), \
                     mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                     mock.patch("sys.stdout", io.StringIO()):
                    migration.main()
            run(initial=True)
            self.assertTrue((path.parent / ".hermes-mcp-bootstrap-v1").exists())
            import yaml
            config = yaml.safe_load(path.read_text())
            self.assertEqual(config["mcp_servers"]["home-assistant"]["url"], "initial")
            config["model"]["default"] = "custom-model"
            config["plugins"]["enabled"] = ["custom-plugin"]
            del config["mcp_servers"]["home-assistant"]
            path.write_text(yaml.safe_dump(config))
            before = path.read_bytes()
            run(verify_only=True)
            self.assertEqual(path.read_bytes(), before)
            run(reseed=True)
            restored = yaml.safe_load(path.read_text())
            self.assertEqual(restored["model"]["default"], "custom-model")
            self.assertEqual(restored["plugins"]["enabled"], ["custom-plugin"])
            self.assertNotIn("fallback_providers", restored)
            self.assertNotIn("agent", restored)
            self.assertEqual(restored["mcp_servers"]["home-assistant"]["url"], "new")
            restored["mcp_servers"]["home-assistant"]["enabled"] = False
            path.write_text(yaml.safe_dump(restored))
            before = path.read_bytes()
            run(verify_only=True)
            self.assertEqual(path.read_bytes(), before)
            (path.parent / ".hermes-mcp-bootstrap-v1").unlink()
            with self.assertRaisesRegex(ValueError, "marker missing"):
                run(verify_only=True)

    @unprivileged_runtime
    def test_deleted_ha_and_seed_marker_survive_backup_restore(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            home, output, restored = (root / part for part in ("home", "output", "restored"))
            for directory in (home, output, restored):
                directory.mkdir(mode=0o700)
            (home / "config.yaml").write_text("model: {default: custom}\nmcp_servers: {}\n")
            (home / "config.yaml").chmod(0o600)
            (home / ".hermes-mcp-bootstrap-v1").write_bytes(b"completed-v1\n")
            (home / ".hermes-mcp-bootstrap-v1").chmod(0o600)
            archive, _ = backup.backup(home, output, 30)
            backup.restore(output / archive, restored)
            payload = {"legacy": {}, "seed": self.seed, "verify_only": True}
            config = restored / "config.yaml"
            before = config.read_bytes()
            with mock.patch.object(sys, "argv", ["migrate", str(config), "--apply"]), \
                 mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                 mock.patch("sys.stdout", io.StringIO()):
                migration.main()
            self.assertEqual(config.read_bytes(), before)
            self.assertEqual((restored / ".hermes-mcp-bootstrap-v1").read_bytes(), b"completed-v1\n")

    def test_manual_models_and_connectors_survive_migration(self):
        legacy = {
            "model": {"default": "old", "provider": "old-provider"},
            "fallback_providers": [{"model": "old-fallback"}],
            "plugins": {"enabled": ["old-plugin"]},
            "mcp_servers": {"home-assistant": {"url": "old-url", "enabled": True}},
        }
        user = {
            "model": {"default": "chosen", "provider": "chosen-provider"},
            "fallback_providers": [{"model": "chosen-fallback"}],
            "plugins": {"enabled": ["chosen-plugin"]},
            "mcp_servers": {"home-assistant": {"url": "chosen-url", "enabled": False}},
        }
        migrated = migration.migrate(user, legacy, self.seed)
        for field in ("model", "fallback_providers", "plugins", "mcp_servers"):
            self.assertEqual(migrated[field], user[field])

    def test_first_migration_with_reseed_preserves_legacy_and_user_settings(self):
        seed = {**self.seed, "ha_name": "ha", "ha_server": {"url": "new"},
                "servers": {"ha": {"url": "initial"}}}
        legacy = {"model": {"default": "legacy"}, "plugins": {"enabled": ["legacy"]},
                  "mcp_servers": {"other": {"command": "custom"}, "ha": {"url": "old"}}}
        user = {"providers": {"custom": {"base_url": "https://example.invalid"}}}
        result = migration.migrate(user, legacy, seed, reseed=True, initial=True)
        self.assertEqual(result["model"], legacy["model"])
        self.assertEqual(result["plugins"], legacy["plugins"])
        self.assertEqual(result["providers"], user["providers"])
        self.assertEqual(result["mcp_servers"]["other"], legacy["mcp_servers"]["other"])
        self.assertEqual(result["mcp_servers"]["ha"], seed["ha_server"])
        self.assertNotIn("mcp_servers", user)

    def test_fresh_seed_and_disabled_ha_are_distinct(self):
        seed = {**self.seed, "ha_name": "ha", "ha_server": {"url": "new"},
                "servers": {"ha": {"url": "initial"}}}
        self.assertEqual(migration.migrate({}, {}, seed)["mcp_servers"]["ha"], {"url": "initial"})
        disabled = {**seed, "servers": {}}
        self.assertEqual(migration.migrate({}, {}, disabled)["mcp_servers"], {})
        removed = {"mcp_servers": {"other": {"command": "custom"}}}
        self.assertEqual(migration.migrate(removed, {}, disabled)["mcp_servers"], removed["mcp_servers"])

    def test_empty_legacy_initial_reseed_and_later_reseed(self):
        seed = {**self.seed, "ha_name": "ha", "ha_server": {"url": "new"},
                "servers": {"ha": {"url": "initial"}},
                "defaults": {"model": {"default": "seed"}, "plugins": {"enabled": ["seed"]}}}
        first = migration.migrate({}, {}, seed, reseed=True, initial=True)
        self.assertEqual(first["model"], seed["defaults"]["model"])
        self.assertEqual(first["plugins"], seed["defaults"]["plugins"])
        self.assertEqual(first["mcp_servers"]["ha"], seed["ha_server"])
        user = {"model": {"default": "custom"}, "plugins": {"enabled": ["custom"]},
                "mcp_servers": {"other": {"command": "custom"}}, "unknown": {"keep": True}}
        later = migration.migrate(user, {}, seed, reseed=True, initial=False)
        self.assertEqual(later, {**user, "mcp_servers": {**user["mcp_servers"], "ha": seed["ha_server"]}})
        self.assertNotIn("platform_toolsets", later)
        self.assertNotIn("ha", user["mcp_servers"])

    @unprivileged_runtime
    def test_pending_ha_validation_survives_failure_and_manual_removal(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "config.yaml"
            seed = {**self.seed, "ha_name": "ha", "ha_server": {"url": "new"},
                    "servers": {"ha": {"url": "initial"}}}

            def run(**flags):
                payload = {"legacy": {}, "seed": seed, **flags}
                with mock.patch.object(sys, "argv", ["migrate", str(path), "--apply"]), \
                     mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                     mock.patch("sys.stdout", io.StringIO()) as output:
                    migration.main()
                    return output.getvalue().strip()

            marker = path.parent / ".hermes-mcp-bootstrap-v1"
            self.assertEqual(run(initial=True), "changed-ha-pending")
            self.assertEqual(marker.read_bytes(), b"ha-validation-pending-v1\n")
            # A failed probe never calls completion, including after a restore.
            self.assertEqual(run(verify_only=True), "current-ha-pending")
            import yaml
            config = yaml.safe_load(path.read_text())
            del config["mcp_servers"]["ha"]
            path.write_text(yaml.safe_dump(config))
            before = path.read_bytes()
            self.assertEqual(run(verify_only=True), "current-ha-pending")
            self.assertEqual(path.read_bytes(), before)
            with mock.patch.object(sys, "argv", ["migrate", str(path), "--complete-ha-validation"]), \
                 mock.patch("sys.stdout", io.StringIO()):
                migration.main()
            self.assertEqual(marker.read_bytes(), b"completed-v1\n")
            self.assertEqual(run(verify_only=True), "current")
            self.assertEqual(path.read_bytes(), before)

    @unprivileged_runtime
    def test_pending_ha_validation_completes_only_on_success(self):
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp).resolve() / ".hermes-mcp-bootstrap-v1"
            marker.write_bytes(b"ha-validation-pending-v1\n")
            marker.chmod(0o600)
            with mock.patch.object(sys, "argv", ["migrate", str(marker.parent / "config.yaml"),
                                               "--complete-ha-validation"]), \
                 mock.patch("sys.stdout", io.StringIO()):
                migration.main()
            self.assertEqual(marker.read_bytes(), b"completed-v1\n")

    @unprivileged_runtime
    def test_pending_validation_check_and_restored_state(self):
        import shutil

        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve() / "home"
            home.mkdir()
            path = home / "config.yaml"
            seed = {**self.seed, "ha_name": "ha", "ha_server": {"url": "new"},
                    "servers": {"ha": {"url": "initial"}}}

            def run(target, mode, **flags):
                payload = {"legacy": {}, "seed": seed, **flags}
                with mock.patch.object(sys, "argv", ["migrate", str(target), mode]), \
                     mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                     mock.patch("sys.stdout", io.StringIO()) as output:
                    migration.main()
                    return output.getvalue().strip()

            self.assertEqual(run(path, "--check", initial=True), "changed-ha-pending")
            self.assertEqual(list(home.iterdir()), [])
            self.assertEqual(run(path, "--apply", initial=True), "changed-ha-pending")
            restored = Path(temp).resolve() / "restored"
            shutil.copytree(home, restored)
            restored_path = restored / "config.yaml"
            self.assertEqual(run(restored_path, "--check", verify_only=True), "current-ha-pending")
            self.assertEqual((restored / ".hermes-mcp-bootstrap-v1").read_bytes(),
                             b"ha-validation-pending-v1\n")
            self.assertEqual(run(restored_path, "--apply", verify_only=True), "current-ha-pending")

    def test_existing_memory_preferences_override_initial_defaults(self):
        seed = {**self.seed, "defaults": {"memory": {
            "memory_enabled": True, "user_profile_enabled": True}}}
        user = {"memory": {"memory_enabled": False, "user_profile_enabled": False}}
        result = migration.migrate(user, {}, seed)
        self.assertEqual(result["memory"], user["memory"])

    def test_disabling_initial_ha_seeding_preserves_absence(self):
        result = migration.migrate({}, {}, self.seed)
        self.assertEqual(result["mcp_servers"], {})

    @mock.patch.object(guard, "load_system_yaml", new=lambda: __import__("yaml"))
    def test_guard_rejects_missing_required_dashboard_auth(self):
        policy = {"dashboard": {}}
        native = SimpleNamespace(load_managed_config=lambda **kwargs: policy,
                                 apply_managed_overlay=lambda *args, **kwargs: policy)
        modules = {"hermes_cli.config": SimpleNamespace(load_config=lambda: policy),
                   "hermes_cli.managed_scope": native}
        with mock.patch.dict(sys.modules, modules), \
             mock.patch.dict(os.environ, {"HERMES_MANAGED_DIR": "/managed", "HERMES_HOME": "/fixture"}), \
             mock.patch.object(sys, "argv", ["guard", "/managed", "agent"]), \
             mock.patch.object(guard, "check_user_config"), \
             mock.patch.object(guard, "trusted_policy", side_effect=lambda *args: (
                 b'{"allowed":["memory"],"denied":["terminal"],"dashboard_auth_required":true}'
                 if len(args) == 3 else b"fixture")), \
             mock.patch("yaml.safe_load", return_value=policy), \
             mock.patch("grp.getgrnam", return_value=SimpleNamespace(gr_gid=123)):
            with self.assertRaisesRegex(ValueError, "authentication is incomplete"):
                guard.main()

    def test_guard_rejects_missing_malformed_and_linked_user_config(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            config = home / "config.yaml"
            with self.assertRaises(OSError):
                guard.check_user_config(home)
            config.write_text("model: [broken\n")
            config.chmod(0o600)
            with self.assertRaises(Exception):
                guard.check_user_config(home)
            config.write_text("model: valid\n")
            guard.check_user_config(home)
            target = home / "target"
            config.rename(target)
            config.symlink_to(target)
            with self.assertRaises(OSError):
                guard.check_user_config(home)

    @unprivileged_runtime
    def test_non_mapping_user_config_is_never_replaced(self):
        for raw in (b"false\n", b"[]\n", b"null\n", b"123\n"):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as temp:
                path = Path(temp).resolve() / "config.yaml"
                path.write_bytes(raw)
                path.chmod(0o600)
                payload = {"legacy": {}, "seed": self.seed, "initial": True}
                with mock.patch.object(sys, "argv", ["migrate", str(path), "--apply"]), \
                     mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                     self.assertRaisesRegex(ValueError, "YAML mapping"):
                    migration.main()
                self.assertEqual(path.read_bytes(), raw)
                self.assertFalse((path.parent / ".hermes-mcp-bootstrap-v1").exists())

    @unprivileged_runtime
    def test_oversized_user_config_is_rejected_before_reading(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "config.yaml"
            with path.open("wb") as stream:
                stream.truncate(16777217)
            path.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "Unsafe user configuration"):
                migration.read_user(path)

    @unprivileged_runtime
    def test_interrupted_initial_migration_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "config.yaml"
            original = b"model: {default: existing}\n"
            path.write_bytes(original)
            path.chmod(0o600)
            payload = {"legacy": {}, "seed": self.seed, "initial": True}
            def run():
                with mock.patch.object(sys, "argv", ["migrate", str(path), "--apply"]), \
                     mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
                    migration.main()
            with mock.patch.object(migration.os, "replace", side_effect=OSError("interrupted")), \
                 self.assertRaisesRegex(OSError, "interrupted"):
                run()
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual((path.parent / ".hermes-mcp-bootstrap-v1").read_bytes(), b"pending-v1\n")
            with self.assertRaisesRegex(ValueError, "Interrupted MCP bootstrap"):
                run()
            self.assertEqual(path.read_bytes(), original)

    def test_lists_are_exact_and_missing_policy_fails(self):
        self.assertFalse(guard.contains({"a": ["x", "y"]}, {"a": ["x"]}))
        self.assertFalse(guard.contains({}, {"dashboard": {"basic_auth": {}}}))
        self.assertFalse(guard.contains({"a": 1}, {"a": True}))

    def test_user_toolsets_and_security_preferences_are_seeded_only_once(self):
        seed = {**self.seed, "ha_name": "ha", "ha_server": {}, "defaults": {
            "memory": {"write_approval": False},
            "skills": {"write_approval": False, "guard_agent_created": True},
        }}
        initial = migration.migrate({}, {}, seed, initial=True)
        self.assertFalse(initial["memory"]["write_approval"])
        self.assertTrue(initial["skills"]["guard_agent_created"])
        initial["platform_toolsets"]["cli"] = ["custom", "no_mcp"]
        initial["memory"]["write_approval"] = True
        initial["skills"]["guard_agent_created"] = False
        self.assertEqual(migration.migrate(initial, {}, seed), initial)

    @unprivileged_runtime
    def test_existing_preferences_are_seeded_once_and_deletions_are_preserved(self):
        import yaml

        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            config = home / "config.yaml"
            config.write_text("model: {default: custom}\nmemory: {write_approval: true}\n")
            config.chmod(0o600)
            receipt = home / ".hermes-mcp-bootstrap-v1"
            receipt.write_bytes(b"completed-v1\n")
            receipt.chmod(0o600)
            payload = {"legacy": {}, "seed": self.seed, "verify_only": True,
                       "preferences": {"memory": {"write_approval": False},
                                       "skills": {"write_approval": False, "guard_agent_created": True}}}

            def run(mode):
                with mock.patch.object(sys, "argv", ["migrate", str(config), mode]), \
                     mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                     mock.patch("sys.stdout", io.StringIO()) as output:
                    migration.main()
                    return output.getvalue().strip()

            original = config.read_bytes()
            self.assertEqual(run("--check"), "changed")
            self.assertEqual(config.read_bytes(), original)
            self.assertEqual(run("--apply"), "changed")
            data = yaml.safe_load(config.read_text())
            self.assertTrue(data["memory"]["write_approval"])
            self.assertTrue(data["skills"]["guard_agent_created"])
            del data["skills"]
            config.write_text(yaml.safe_dump(data))
            before = config.read_bytes()
            self.assertEqual(run("--apply"), "current")
            self.assertEqual(config.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
