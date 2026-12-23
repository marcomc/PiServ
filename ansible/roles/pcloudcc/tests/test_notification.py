"""Tests for status parsing and notification state transitions."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

TEMPLATE = Path(__file__).resolve().parents[1] / "templates/pcloudcc-auth-notify.py.j2"


class NotificationTests(unittest.TestCase):
    def setUp(self):
        source = TEMPLATE.read_text()
        for expression, value in {
            "pcloudcc_login_command": '"/usr/local/bin/pcloudcc-login"',
            "pcloudcc_runtime_user": '"admin"',
            "pcloudcc_user_service_name": '"pcloudcc.service"',
            "pcloudcc_mount_root": '"/mnt/pcloud"',
            "pcloudcc_auth_notification_recipient": '"root"',
        }.items():
            source = source.replace("{{ " + expression + " | to_json }}", value)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        module_path = Path(self.directory.name) / "notify.py"
        module_path.write_text(source)
        spec = importlib.util.spec_from_file_location("notify", module_path)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.module.STATE = Path(self.directory.name) / "alerted"

    def test_exact_status(self):
        status = self.module.latest_status
        self.assertEqual(status([{"MESSAGE": "Down: x| Up: y, status is BAD_LOGIN_TOKEN",
                                  "__CURSOR": "bad"}]), ("BAD_LOGIN_TOKEN", "bad"))
        self.assertIsNone(status([{"MESSAGE": "File: x, status is BAD_LOGIN_TOKEN"}]))
        self.assertEqual(status([{"MESSAGE": "Down: x, status is READY", "__CURSOR": "ok"},
                                 {"MESSAGE": "Down: x, status is BAD_LOGIN_TOKEN",
                                  "__CURSOR": "bad"}]), ("READY", "ok"))

    def test_journal_no_matches_and_error(self):
        module = self.module
        with patch.object(module.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, "-- No entries --\n", "")
            self.assertIsNone(module.query_status(1000, "[A-Z_]+"))
            self.assertIn("--lines=1", run.call_args.args[0])
            self.assertIsNone(module.query_status(1000, module.HEALTHY_PATTERN, after="bad1"))
            self.assertIn("--lines=+1", run.call_args.args[0])
            self.assertIn("--after-cursor=bad1", run.call_args.args[0])
            run.return_value = subprocess.CompletedProcess([], 1, "", "")
            self.assertIsNone(module.query_status(1000, module.HEALTHY_PATTERN, after="bad1"))
            run.return_value = subprocess.CompletedProcess([], 1, "", "permission denied")
            with self.assertRaises(subprocess.CalledProcessError):
                module.query_status(1000, "[A-Z_]+")

    def test_notification_lifecycle(self):
        module = self.module
        with patch.object(module, "pwd") as pwd, patch.object(module, "query_status") as query, \
                patch.object(module, "notify") as notify:
            pwd.getpwnam.return_value.pw_uid = 1000
            query.return_value = ("BAD_LOGIN_TOKEN", "bad1")
            module.main()
            query.side_effect = [("BAD_LOGIN_TOKEN", "bad2"), None]
            module.main()
            notify.assert_called_once()
            # Recovery followed by another failure between two timer runs.
            query.side_effect = [("BAD_LOGIN_TOKEN", "bad3"), ("READY", "ok"),
                                 ("BAD_LOGIN_TOKEN", "bad3")]
            module.main()
            self.assertEqual(notify.call_count, 2)
            self.assertEqual(module.STATE.read_text(), "bad3")
            query.side_effect = [None]
            module.main()
            self.assertTrue(module.STATE.exists())
            query.side_effect = [("READY", "ok2")]
            module.main()
            self.assertFalse(module.STATE.exists())
            query.side_effect = [("BAD_LOGIN_TOKEN", "bad4")]
            notify.side_effect = RuntimeError("delivery failed")
            with self.assertRaises(RuntimeError):
                module.main()
            self.assertFalse(module.STATE.exists())


if __name__ == "__main__":
    unittest.main()
