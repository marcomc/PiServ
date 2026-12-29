"""Regression tests for release selection and recovery helpers."""
from contextlib import closing
import importlib.util
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROLE = Path(__file__).resolve().parents[1]


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_template(name, values, directory):
    source = (ROLE / "templates" / name).read_text()
    for expression, value in values.items():
        source = source.replace("{{ " + expression + " }}", json.dumps(value))
    path = Path(directory) / (name + ".py")
    path.write_text(source)
    return load_module(path, name.replace("-", "_"))


versions = load_module(ROLE / "filter_plugins/pcloudcc_versions.py", "versions")


def release(tag, preview=False):
    return {
        "tag_name": tag,
        "prerelease": preview,
        "assets": [{
            "name": "pcloud-cli_3.0.0~preview-06-1_arm64.deb",
            "browser_download_url": "https://example.invalid/package",
            "digest": "sha256:" + "a" * 64,
        }],
    }


class SelectionTests(unittest.TestCase):
    def test_channels_exact_and_latest(self):
        releases = [release("v3.0.0-preview-05", True),
                    release("v3.0.0-preview-06", True), release("v3.1.0")]
        self.assertEqual(versions.select_release(releases, "preview", "latest")["tag"],
                         "v3.0.0-preview-06")
        self.assertEqual(versions.select_release(releases, "stable", "latest")["tag"],
                         "v3.1.0")
        self.assertEqual(versions.select_release(releases, "preview",
                                                 "v3.0.0-preview-05")["tag"],
                         "v3.0.0-preview-05")
        with self.assertRaises(ValueError):
            versions.select_release(releases, "stable", "v3.0.0-preview-06")
        with self.assertRaises(ValueError):
            versions.select_release([release("v3.0.0-preview-06", True)], "stable", "latest")

    def test_version_constraints(self):
        cases = {
            "latest": [(2, 0, 0), (3, 0, 0)],
            "2": [(2, 0, 0), (2, 9, 9)],
            "2.x": [(2, 0, 0), (2, 9, 9)],
            "2.1": [(2, 1, 0), (2, 1, 9)],
            "2.3.x": [(2, 3, 0), (2, 3, 9)],
            "2.1.4": [(2, 1, 4)],
            "latest <=2.3": [(2, 0, 0), (2, 3, 9)],
            ">=2.1 <2.3": [(2, 1, 0), (2, 2, 9)],
            "^2.1.0": [(2, 1, 0), (2, 9, 9)],
            "~2.1": [(2, 1, 0), (2, 1, 9)],
        }
        for constraint, accepted in cases.items():
            for version in accepted:
                with self.subTest(constraint=constraint, version=version):
                    self.assertTrue(versions.matches_version(version, constraint))
        for constraint, version in [
            ("2.x", (3, 0, 0)), ("2.1", (2, 2, 0)), ("2.1.4", (2, 1, 5)),
            ("<=2.3", (2, 4, 0)), (">=2.1 <2.3", (2, 3, 0)),
            ("~2.1", (2, 2, 0)), ("^2.1.0", (3, 0, 0)),
        ]:
            with self.subTest(constraint=constraint, version=version):
                self.assertFalse(versions.matches_version(version, constraint))
        for invalid in ("2.xy", "2.x.1", "latest garbage", ">=2.x"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                versions.matches_version((2, 1, 0), invalid)

    def test_v3_constraints_and_preview_pin(self):
        releases = [release("v3.0.0-preview-05", True),
                    release("v3.0.0-preview-06", True), release("v3.1.0"),
                    release("v3.2.0")]
        self.assertEqual(versions.select_release(releases, "stable", "3.1.x")["tag"],
                         "v3.1.0")
        self.assertEqual(versions.select_release(releases, "preview",
                                                 "v3.0.0-preview-05")["tag"],
                         "v3.0.0-preview-05")
        self.assertEqual(versions.select_release(releases, "stable", "<=3.1")["tag"],
                         "v3.1.0")

    def test_missing_or_ambiguous_asset(self):
        item = release("v3.1.0")
        item["assets"] = []
        with self.assertRaises(ValueError):
            versions.select_release([item], "stable", "latest")
        item["assets"] = release("v3.1.0")["assets"] * 2
        with self.assertRaises(ValueError):
            versions.select_release([item], "stable", "latest")


class LegacyHistoryTests(unittest.TestCase):
    def test_selects_version_and_last_revision_before_bump(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args], text=True, stderr=subprocess.PIPE
                ).strip()

            git("init", "--initial-branch=2.x")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            main = repo / "pCloudCC/main.cpp"
            main.parent.mkdir()
            main.write_text('static std::string version = "2.0.1";\n')
            git("add", ".")
            git("commit", "-m", "Initial version")
            extra = repo / "other"
            extra.write_text("change")
            git("add", ".")
            git("commit", "-m", "Change after release")
            old = git("rev-parse", "HEAD")
            main.write_text('static std::string version = "2.1.0";\n')
            git("add", ".")
            git("commit", "-m", "Next version")
            current = git("rev-parse", "HEAD")
            sources = [
                {"item": revision, "stdout": git("show", revision + ":pCloudCC/main.cpp")}
                for revision in [current, old]
            ]
            self.assertEqual(versions.select_legacy(sources, "latest")["revision"], current)
            selection = versions.select_legacy(sources, "2.0.x")
            self.assertEqual(selection["parent_of"], current)
            self.assertEqual(git("rev-parse", selection["parent_of"] + "^1"), old)
            self.assertEqual(versions.legacy_source_version(sources[1]["stdout"]), "2.0.1")
            with self.assertRaises(ValueError):
                versions.select_legacy(sources, "2.3")


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.module = load_template("pcloudcc-login.py.j2", {
            "pcloudcc_runtime_user | to_json": "admin",
            "pcloudcc_major_version | int": 2,
            "pcloudcc_user_service_name | to_json": "pcloudcc.service",
            "pcloudcc_mount_root | to_json": "/mnt/pcloud",
            "pcloudcc_v3_home | to_json": "/var/lib/pcloud-cli/admin",
        }, self.home)
        self.db = self.home / ".pcloud/data.db"
        self.db.parent.mkdir()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE setting (id TEXT PRIMARY KEY, value TEXT)")
            db.executemany("INSERT INTO setting VALUES (?, ?)",
                           [("user", "test@example.invalid"), ("auth", "old"),
                            ("other", "preserved")])
        self.addCleanup(patch.stopall)
        patch.object(self.module.Path, "home", return_value=self.home).start()

    def test_coordinated_login_does_not_start_or_stop_units(self):
        with patch.object(self.module, "service_matches", return_value=True), \
                patch.object(self.module, "mounted", return_value=False), \
                patch.object(self.module, "client_running", return_value=False), \
                patch.object(self.module, "legacy_login") as login, \
                patch.object(self.module, "run") as run:
            self.module.login_client(coordinated=True)
            login.assert_called_once()
            run.assert_not_called()

    def test_standalone_v3_login_recovers_initial_mount_once(self):
        helper = {"identity": lambda _: ["pCloud.fs", "fuse"]}
        with patch.object(self.module, "MAJOR", 3), \
                patch.object(self.module, "service_matches", return_value=True), \
                patch.object(self.module, "mounted", side_effect=[False, False, False, True]), \
                patch.object(self.module, "client_running", return_value=False), \
                patch.object(self.module.os.path, "lexists", return_value=False), \
                patch.object(self.module, "has_saved_auth", return_value=True), \
                patch.object(self.module, "run"), \
                patch.object(self.module, "recover_initial_v3_mount", return_value=True) as recover, \
                patch.object(self.module, "v3_mount_helper", return_value=helper), \
                patch.object(self.module.subprocess, "run") as query, \
                patch.object(self.module.time, "sleep"):
            query.return_value.returncode = 0
            self.module.login_client()
            recover.assert_called_once_with()

    def test_standalone_v3_login_rejects_foreign_mount(self):
        with patch.object(self.module, "MAJOR", 3), \
                patch.object(self.module, "service_matches", return_value=True), \
                patch.object(self.module, "mounted", side_effect=[False, True]), \
                patch.object(self.module, "client_running", return_value=False), \
                patch.object(self.module.os.path, "lexists", return_value=False), \
                patch.object(self.module, "has_saved_auth", return_value=True), \
                patch.object(self.module, "run"), \
                patch.object(self.module, "v3_mount_helper",
                             return_value={"identity": lambda _: ["other.fs", "fuse"]}), \
                patch.object(self.module.subprocess, "run") as query:
            query.return_value.returncode = 0
            with self.assertRaisesRegex(RuntimeError, "not pCloud"):
                self.module.login_client()

    def test_rejected_token_backup_and_narrow_restore(self):
        result = type("Result", (), {"returncode": 0, "stdout": json.dumps(
            {"MESSAGE": "Down: x| Up: y, status is BAD_LOGIN_TOKEN"})})()
        with patch.object(self.module.subprocess, "run", return_value=result), \
                patch("builtins.input", return_value="y"):
            username, backup = self.module.prepare_legacy()
        self.assertEqual(username, "test@example.invalid")
        self.assertTrue(Path(backup).is_file())
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertIsNone(db.execute("SELECT value FROM setting WHERE id='auth'").fetchone())
            db.execute("UPDATE setting SET value='changed' WHERE id='other'")
        self.module.restore_legacy_auth(backup)
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT value FROM setting WHERE id='auth'").fetchone(),
                             ("old",))
            self.assertEqual(db.execute("SELECT value FROM setting WHERE id='other'").fetchone(),
                             ("changed",))
            db.execute("UPDATE setting SET value='new' WHERE id='auth'")
        self.module.restore_legacy_auth(backup)
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT value FROM setting WHERE id='auth'").fetchone(),
                             ("new",))

    def test_missing_status_preserves_auth(self):
        result = type("Result", (), {"returncode": 1, "stdout": ""})()
        with patch.object(self.module.subprocess, "run", return_value=result):
            with self.assertRaises(RuntimeError):
                self.module.prepare_legacy()
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT value FROM setting WHERE id='auth'").fetchone(),
                             ("old",))

    def test_cancelled_replacement_preserves_auth(self):
        result = type("Result", (), {"returncode": 0, "stdout": json.dumps(
            {"MESSAGE": "Down: x| Up: y, status is BAD_LOGIN_TOKEN"})})()
        with patch.object(self.module.subprocess, "run", return_value=result), \
                patch("builtins.input", return_value=""):
            with self.assertRaises(RuntimeError):
                self.module.prepare_legacy()
        self.assertTrue(self.module.has_saved_auth())

    def test_saved_auth_is_required(self):
        self.assertTrue(self.module.has_saved_auth())
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("DELETE FROM setting WHERE id='auth'")
        self.assertFalse(self.module.has_saved_auth())

    def test_failed_login_restores_original_password_row_state(self):
        result = type("Result", (), {"returncode": 0, "stdout": json.dumps(
            {"MESSAGE": "Down: x| Up: y, status is BAD_LOGIN_TOKEN"})})()
        with patch.object(self.module.subprocess, "run", return_value=result), \
                patch("builtins.input", return_value="y"):
            _, backup = self.module.prepare_legacy()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO setting VALUES ('pass', 'temporary')")
        self.module.restore_legacy_auth(backup)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM setting WHERE id='pass'").fetchone())
            self.assertEqual(db.execute("SELECT value FROM setting WHERE id='auth'").fetchone(),
                             ("old",))

    def test_ready_without_mount_is_failure(self):
        child = MagicMock()
        child.poll.side_effect = [None, 1, 1, 1]
        with patch.object(self.module, "prepare_legacy", return_value=("user", None)), \
                patch.object(self.module.subprocess, "Popen", return_value=child), \
                patch.object(self.module.select, "select", return_value=([child.stdout], [], [])), \
                patch.object(self.module.os, "read", return_value=b", status is READY\r"), \
                patch.object(self.module, "mounted", return_value=False):
            with self.assertRaises(RuntimeError):
                self.module.legacy_login()

    def test_v3_login_preserves_complete_url_on_narrow_terminal(self):
        with patch.dict(self.module.os.environ, {"COLUMNS": "80"}):
            env = self.module.v3_login_environment()
        self.assertEqual(env["COLUMNS"], "4096")
        self.assertEqual(env["HOME"], "/var/lib/pcloud-cli/admin")

    def test_v3_auth_is_checked_in_its_own_database(self):
        db = self.home / ".pcloud-cli/data.db"
        self.assertFalse(self.module.has_saved_auth(db))
        db.parent.mkdir()
        with closing(sqlite3.connect(db)) as connection, connection:
            connection.execute("CREATE TABLE setting (id TEXT PRIMARY KEY, value TEXT)")
            connection.execute("INSERT INTO setting VALUES ('auth', '')")
        self.assertFalse(self.module.has_saved_auth(db))
        with closing(sqlite3.connect(db)) as connection, connection:
            connection.execute("UPDATE setting SET value='test-token' WHERE id='auth'")
        self.assertTrue(self.module.has_saved_auth(db))


class V3NotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.module = load_template("pcloudcc-v3-auth-notify.py.j2", {
            "pcloudcc_runtime_user | to_json": "admin",
            "pcloudcc_user_service_name | to_json": "pcloudcc.service",
            "pcloudcc_v3_home | to_json": "/var/lib/pcloud-cli/admin",
            "pcloudcc_auth_notification_recipient | to_json": "root",
            "pcloudcc_login_command | to_json": "/usr/local/bin/pcloudcc-login",
        }, self.temp.name)

    def test_status_uses_only_existing_socket(self):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.getsockopt.return_value = struct.pack("3i", 123, 1000, 1000)
        response = struct.pack("<I", 3) + bytes([0, 0, 1, 0])
        connection.recv.side_effect = [struct.pack("<I", len(response)), response]
        with patch.object(self.module.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, "3.0.0~preview-06-1")), \
                patch.object(self.module.socket, "SO_PEERCRED", 17, create=True), \
                patch.object(self.module.socket, "socket", return_value=connection):
            self.assertFalse(self.module.authenticated("/tmp/test.sock", 1000))
        connection.sendall.assert_called_once_with(struct.pack("<II", 4, 4))

    def test_unknown_version_never_connects(self):
        with patch.object(self.module.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, "3.1.0")), patch.object(self.module.socket, "socket") as connect:
            with self.assertRaises(RuntimeError):
                self.module.authenticated("/tmp/test.sock", 1000)
            connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
