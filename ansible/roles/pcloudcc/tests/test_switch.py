"""Tests for the pCloud shared-mount switch."""
import pathlib
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from test_versions import load_template


class SwitchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        directory = pathlib.Path(self.temp.name)
        self.module = load_template("pcloudcc-switch.py.j2", {
            "pcloudcc_runtime_user | to_json": "admin",
            "pcloudcc_switch_state_file | to_json": str(directory / "selected"),
            "pcloudcc_mount_root | to_json": "/mnt/pcloud",
            "pcloudcc_v3_home | to_json": str(directory / "v3"),
        }, directory)
        self.helper = load_template("pcloudcc-v3-mount.py.j2", {
            "pcloudcc_v3_home | to_json": str(directory / "v3"),
            "pcloudcc_mount_root | to_json": "/mnt/pcloud",
            "pcloudcc_v3_previous_mount_roots | to_json": [str(directory / "old-mount")],
        }, directory)
        self.module.STATE.write_text("3\n")
        mount_check = patch.object(self.module, "is_pcloud_mount", return_value=True)
        mount_check.start()
        self.addCleanup(mount_check.stop)

    def test_v2_requires_queue_acknowledgement(self):
        with patch.object(self.module, "active", side_effect=lambda v: v == "3"), \
                patch.object(self.module, "systemctl") as systemctl:
            with self.assertRaisesRegex(RuntimeError, "pending operations"):
                self.module.switch("2", False)
            systemctl.assert_not_called()
        self.assertEqual(self.module.STATE.read_text(), "3\n")

    def test_switch_persists_only_after_mount(self):
        with patch.object(self.module, "active", side_effect=lambda v: v == "3"), \
                patch.object(self.module, "saved_auth", return_value=True), \
                patch.object(self.module, "mount_type", return_value="fuse"), \
                patch.object(self.module, "systemctl") as systemctl, \
                patch.object(self.module, "wait_unmounted"), \
                patch.object(self.module, "wait_mounted") as mounted:
            self.module.switch("2", True)
            self.assertEqual(mounted.call_args.args[0], "2")
            self.assertIn(unittest.mock.call("stop", "pcloud-cli.service"), systemctl.call_args_list)
        self.assertEqual(self.module.STATE.read_text(), "2\n")

    def test_failed_switch_restores_previous_service(self):
        with patch.object(self.module, "active", side_effect=lambda v: v == "3"), \
                patch.object(self.module, "saved_auth", return_value=True), \
                patch.object(self.module, "mount_type", return_value="fuse"), \
                patch.object(self.module, "systemctl") as systemctl, \
                patch.object(self.module, "wait_unmounted"), \
                patch.object(self.module, "wait_mounted", side_effect=[RuntimeError("failed"), None]):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                self.module.switch("2", True)
            self.assertIn(unittest.mock.call("start", "pcloud-cli.service"), systemctl.call_args_list)
        self.assertEqual(self.module.STATE.read_text(), "3\n")

    def test_unknown_mount_owner_is_rejected(self):
        with patch.object(self.module, "active", return_value=False), \
                patch.object(self.module, "saved_auth", return_value=True), \
                patch.object(self.module, "mount_type", return_value="fuse"), \
                patch.object(self.module, "systemctl") as systemctl:
            with self.assertRaisesRegex(RuntimeError, "unknown owner"):
                self.module.switch("2", True)
            systemctl.assert_not_called()

    def test_interactive_v2_activation_requires_queue_acknowledgement(self):
        with patch.object(self.module, "active", side_effect=lambda v: v == "3"), \
                patch.object(self.module, "systemctl") as systemctl:
            with self.assertRaisesRegex(RuntimeError, "pending operations"):
                self.module.login_switch("2", False, lambda: self.fail("unexpected login"))
            systemctl.assert_not_called()
        self.assertEqual(self.module.STATE.read_text(), "3\n")

    def test_interactive_activation_persists_after_mount(self):
        events = []
        with patch.object(self.module, "active", side_effect=lambda v: v == "3"), \
                patch.object(self.module, "mount_type", return_value="fuse"), \
                patch.object(self.module, "systemctl") as systemctl, \
                patch.object(self.module, "wait_unmounted"), \
                patch.object(self.module, "wait_mounted",
                             side_effect=lambda *args: events.append("mounted")):
            systemctl.return_value.returncode = 0
            self.module.login_switch("2", True, lambda: events.append("login"))
            self.assertIn(unittest.mock.call("start", "pcloudcc.service"), systemctl.call_args_list)
        self.assertEqual(events, ["login", "mounted"])
        self.assertEqual(self.module.STATE.read_text(), "2\n")

    def test_cancelled_interactive_login_restores_previous_service(self):
        def cancelled():
            raise KeyboardInterrupt()

        with patch.object(self.module, "active", side_effect=lambda v: v == "3"), \
                patch.object(self.module, "mount_type", return_value="fuse"), \
                patch.object(self.module, "systemctl") as systemctl, \
                patch.object(self.module, "wait_unmounted"), \
                patch.object(self.module, "saved_auth", return_value=True), \
                patch.object(self.module, "wait_mounted") as mounted:
            systemctl.return_value.returncode = 0
            with self.assertRaises(KeyboardInterrupt):
                self.module.login_switch("2", True, cancelled)
            self.assertIn(unittest.mock.call("start", "pcloud-cli.service"), systemctl.call_args_list)
            self.assertEqual(mounted.call_args.args[0], "3")
        self.assertEqual(self.module.STATE.read_text(), "3\n")

    def test_foreign_fuse_mount_is_never_stopped(self):
        with patch.object(self.module, "active", side_effect=lambda v: v == "3"), \
                patch.object(self.module, "mount_type", return_value="fuse"), \
                patch.object(self.module, "is_pcloud_mount", return_value=False), \
                patch.object(self.module, "systemctl") as systemctl:
            for operation in (
                lambda: self.module.switch("3", False),
                lambda: self.module.login_switch("3", False, lambda: self.fail("unexpected login")),
            ):
                with self.assertRaisesRegex(RuntimeError, "unknown owner"):
                    operation()
            systemctl.assert_not_called()

    def test_unsettled_stop_does_not_start_a_competing_client(self):
        with patch.object(self.module, "active", side_effect=lambda v: v == "3"), \
                patch.object(self.module, "mount_type", return_value="fuse"), \
                patch.object(self.module, "saved_auth", return_value=True), \
                patch.object(self.module, "systemctl",
                             side_effect=self.module.UnitTransitionTimeout("in progress")) as ctl:
            with self.assertRaises(self.module.UnitTransitionTimeout):
                self.module.switch("2", True)
            self.assertEqual(ctl.call_count, 1)

    def create_v3_settings(self, fsroot):
        directory = self.module.V3_HOME / ".pcloud-cli"
        directory.mkdir(parents=True)
        with sqlite3.connect(directory / "data.db") as db:
            db.execute("CREATE TABLE setting (id TEXT, value TEXT)")
            db.execute("INSERT INTO setting VALUES ('fsroot', ?)", (fsroot,))

    def test_initial_v3_mount_restarts_only_after_saved_root_is_verified(self):
        self.create_v3_settings(self.module.MOUNT)
        with patch.object(self.helper, "identity", side_effect=[["pCloud.fs", "fuse"], [], []]), \
                patch.object(self.module, "systemctl") as ctl:
            self.assertTrue(self.helper.recover("pcloud-cli.service", ctl))
            self.assertEqual(ctl.call_args_list, [
                unittest.mock.call("stop", "pcloud-cli.service"),
                unittest.mock.call("start", "pcloud-cli.service"),
            ])

    def test_initial_v3_mount_rejects_unsaved_root(self):
        self.create_v3_settings("/unexpected")
        with patch.object(self.helper, "identity", side_effect=[["pCloud.fs", "fuse"], [], []]), \
                patch.object(self.module, "systemctl") as ctl:
            with self.assertRaisesRegex(RuntimeError, "has not saved"):
                self.helper.recover("pcloud-cli.service", ctl)
            ctl.assert_called_once_with("stop", "pcloud-cli.service")

    def test_initial_v3_mount_never_stops_for_foreign_mount(self):
        with patch.object(self.helper, "identity", return_value=["other.fs", "fuse"]), \
                patch.object(self.module, "systemctl") as ctl:
            self.assertFalse(self.helper.recover("pcloud-cli.service", ctl))
            ctl.assert_not_called()

    def test_initial_v3_mount_still_present_prevents_restart(self):
        with patch.object(self.helper, "identity", return_value=["pCloud.fs", "fuse"]), \
                patch.object(self.module, "systemctl") as ctl:
            with self.assertRaises(self.helper.MountRecoveryUnsettled):
                self.helper.recover("pcloud-cli.service", ctl)
            ctl.assert_called_once_with("stop", "pcloud-cli.service")

    def test_switch_does_not_roll_back_an_unsettled_recovery(self):
        def unsettled(*_):
            raise self.helper.MountRecoveryUnsettled("still mounted")

        helper = {"recover": unsettled,
                  "MountRecoveryUnsettled": self.helper.MountRecoveryUnsettled}
        with patch.object(self.module.runpy, "run_path", return_value=helper):
            with self.assertRaises(self.module.UnitTransitionTimeout):
                self.module.recover_initial_v3_mount()

    def test_wait_mounted_attempts_initial_v3_recovery_once(self):
        with patch.object(self.module, "active", return_value=True), \
                patch.object(self.module, "mount_type", return_value=""), \
                patch.object(self.module, "recover_initial_v3_mount", return_value=True) as recover, \
                patch.object(self.module.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "did not provide"):
                self.module.wait_mounted("3")
            recover.assert_called_once_with()

    def test_unmount_rejects_foreign_filesystem(self):
        helper = load_template("pcloudcc-unmount.py.j2", {
            "pcloudcc_mount_root | to_json": "/mnt/pcloud",
        }, self.temp.name)
        with patch.object(helper.subprocess, "run") as run, \
                patch.object(helper.os, "execv") as execute:
            run.return_value.returncode = 0
            run.return_value.stdout = "other.fs fuse\n"
            with self.assertRaisesRegex(SystemExit, "Refusing to unmount"):
                helper.main()
            execute.assert_not_called()
            run.return_value.stdout = "pCloud.fs fuse\n"
            helper.main()
            execute.assert_called_once_with("/usr/bin/fusermount",
                                            ["fusermount", "-u", "/mnt/pcloud"])
