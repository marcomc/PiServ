#!/usr/bin/env python3
"""Exercise teardown against private filesystem fixtures with administrative calls mocked."""

import importlib.util
import json
import os
import pathlib
import tempfile
import types
import unittest
from unittest.mock import patch

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "teardown-hermes-delegation-mcp.py"
spec = importlib.util.spec_from_file_location("teardown", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@unittest.skipUnless(os.geteuid() == 0, "root-owned Linux fixture required")
class TeardownTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/root")
        self.addCleanup(self.temp.cleanup)
        root = pathlib.Path(self.temp.name)
        home = root / "home"
        home.mkdir(mode=0o750)
        (home / ".ssh").mkdir(mode=0o700)
        keys = home / ".ssh/authorized_keys"
        keys.write_text("fixture")
        keys.chmod(0o600)
        for path in (home, home / ".ssh", keys):
            os.chown(path, 1001, 1001)
        ssh_directory = root / "sshd_config.d"
        ssh_directory.mkdir()
        main_ssh = root / "sshd_config"
        main_ssh.write_text("Include /etc/ssh/sshd_config.d/*.conf\n")
        managed_dir = root / "managed"
        managed_dir.mkdir(mode=0o750)
        os.chown(managed_dir, 0, 1001)
        delegation_home = root / "delegation-home"
        delegation_home.mkdir(mode=0o700)
        retained = delegation_home / "retained-state"
        retained.write_text("fixture")
        self.paths = {
            "ROOT": root, "HOME": home, "KEYS": keys, "USER": "codex-hermes-delegate",
            "MANAGED_DIR": managed_dir, "DELEGATION_HOME": delegation_home,
            "LEGACY_SUDOERS": root / "legacy-sudoers",
            "STATE": root / "state", "WRAPPER": root / "wrapper",
            "SUDOERS": root / "sudoers", "SSH": ssh_directory / "61-delegate.conf",
            "DENY": ssh_directory / "59-delegate.conf", "SSH_MAIN": main_ssh,
            "CONVERSATION_SSH": ssh_directory / "60-conversation.conf",
        }
        self.paths["STATE"].write_text(json.dumps({
            "schema": "piserv-hermes-mcp-ssh-state-v1", "phase": "active",
            "mcp_ssh_user": self.paths["USER"], "mcp_ssh_group": self.paths["USER"],
            "mcp_ssh_home": str(home), "authorized_keys_path": str(keys),
            "wrapper_path": str(self.paths["WRAPPER"]),
            "sudoers_path": str(self.paths["SUDOERS"]),
            "sshd_config_path": str(self.paths["SSH"]),
        }))
        self.paths["STATE"].chmod(0o600)
        self.paths["WRAPPER"].write_text("# Managed by Ansible. This entry point")
        self.paths["WRAPPER"].chmod(0o755)
        self.paths["SSH"].write_text(
            "# Managed by Ansible. Restrict this principal\n"
            f"Match User {self.paths['USER']}\n"
            f"ForceCommand /usr/bin/sudo -n {self.paths['WRAPPER']}\n"
        )
        self.paths["SSH"].chmod(0o644)
        self.paths["SUDOERS"].write_text(
            f"{self.paths['USER']} ALL=(root) NOPASSWD: {self.paths['WRAPPER']} \"\""
        )
        self.paths["SUDOERS"].chmod(0o440)
        managed_config = managed_dir / "config.yaml"
        managed_config.write_text("# Managed by Ansible. Hermes delegation configuration")
        managed_config.chmod(0o640)
        managed_environment = managed_dir / ".env"
        managed_environment.write_text("OPENAI_API_KEY=fixture")
        managed_environment.chmod(0o640)
        for path in (managed_config, managed_environment):
            os.chown(path, 0, 1001)
        self.paths["ARTIFACTS"] = {
            self.paths["WRAPPER"]: (0o755, b"# Managed by Ansible. This entry point"),
            self.paths["SSH"]: (0o644, b"# Managed by Ansible. Restrict this principal"),
            self.paths["SUDOERS"]: (0o440, b"NOPASSWD:"),
            managed_config: (0o640, b"# Managed by Ansible. Hermes delegation configuration"),
            managed_environment: (0o640, b""),
        }
        self.paths["HA_ARTIFACTS"] = {root / "ha.py": (0o755, b"managed HA")}
        self.paths["LEGACY_ARTIFACTS"] = {}
        self.addCleanup(patch.stopall)
        patch.multiple(module, **self.paths).start()
        patch.object(module.pwd, "getpwnam", return_value=types.SimpleNamespace(
            pw_uid=1001, pw_gid=1001, pw_dir=str(home), pw_shell="/bin/sh"
        )).start()
        patch.object(module.pwd, "getpwall", return_value=[]).start()
        patch.object(module.grp, "getgrnam", return_value=types.SimpleNamespace(
            gr_gid=1001, gr_mem=[]
        )).start()
        patch.object(module, "run", return_value="").start()
        patch.object(module.subprocess, "run", return_value=types.SimpleNamespace(returncode=1)).start()
        patch.object(module.sys if hasattr(module, "sys") else __import__("sys"), "argv", [str(SCRIPT)]).start()

    def test_preflight_leaves_files_untouched(self):
        module.main()
        self.assertTrue(module.STATE.exists())
        self.assertTrue(module.KEYS.exists())
        self.assertFalse(module.DENY.exists())

    def test_execute_removes_only_authenticated_fixture(self):
        def fake_run(*args):
            if "-T" in args:
                return "forcecommand /usr/bin/false\n"
            return ""

        module.run.side_effect = fake_run
        with patch("sys.argv", [str(SCRIPT), "--execute"]):
            module.main()
        for path in (module.STATE, module.KEYS, module.WRAPPER, module.SSH,
                     module.SUDOERS, module.DENY):
            self.assertFalse(path.exists())
        self.assertFalse(module.MANAGED_DIR.exists())
        self.assertEqual((module.DELEGATION_HOME / "retained-state").read_text(), "fixture")

    def test_optional_ha_artifacts_require_ownership_and_marker(self):
        path = next(iter(module.HA_ARTIFACTS))
        path.write_text("unrelated")
        path.chmod(0o755)
        with self.assertRaisesRegex(RuntimeError, "unexpected managed file"):
            module.main()
        self.assertTrue(path.exists())
        path.write_text("managed HA")
        self.test_execute_removes_only_authenticated_fixture()
        self.assertFalse(path.exists())

    def test_failed_deny_validation_preserves_artifacts(self):
        with patch("sys.argv", [str(SCRIPT), "--execute"]), self.assertRaisesRegex(RuntimeError, "deny is not effective"):
            module.main()
        self.assertTrue(module.STATE.exists())
        self.assertTrue(module.KEYS.exists())
        self.assertTrue(module.DENY.exists())

    def test_symlink_is_rejected_before_mutation(self):
        module.WRAPPER.unlink()
        module.WRAPPER.symlink_to(module.SSH)
        with self.assertRaises(RuntimeError):
            module.main()
        self.assertTrue(module.KEYS.exists())
        self.assertFalse(module.DENY.exists())

    def test_wrong_lifecycle_identity_is_rejected(self):
        state = json.loads(module.STATE.read_text())
        state["mcp_ssh_user"] = "other"
        module.STATE.write_text(json.dumps(state))
        with self.assertRaisesRegex(RuntimeError, "identity"):
            module.main()
        self.assertTrue(module.KEYS.exists())

    def test_scoped_preceding_match_is_rejected_before_mutation(self):
        (module.SSH.parent / "58-other.conf").write_text("Match User admin\nForceCommand /bin/false\n")
        with patch("sys.argv", [str(SCRIPT), "--execute"]), self.assertRaisesRegex(RuntimeError, "preceding SSH Match"):
            module.main()
        self.assertTrue(module.KEYS.exists())
        self.assertFalse(module.DENY.exists())

    def test_nested_include_is_rejected_before_mutation(self):
        (module.SSH.parent / "58-other.conf").write_text("Include /etc/ssh/other.conf\n")
        with self.assertRaisesRegex(RuntimeError, "preceding SSH include"):
            module.main()
        self.assertTrue(module.KEYS.exists())

    def test_main_scoped_match_is_rejected(self):
        module.SSH_MAIN.write_text("Include /etc/ssh/sshd_config.d/*.conf\nMatch User admin\n")
        with self.assertRaisesRegex(RuntimeError, "main SSH configuration context"):
            module.main()

    def test_conversation_endpoint_is_preserved(self):
        module.CONVERSATION_SSH.write_text(
            "Match User codex-hermes-mcp\n"
            "    ForceCommand /usr/bin/sudo -n /usr/local/libexec/hermes-agent/codex-mcp-ssh\n"
            "Match all\n"
        )

        def fake_run(*args):
            if "-T" in args:
                if "user=codex-hermes-mcp,addr=127.0.0.1,host=localhost" in args:
                    return "forcecommand /usr/bin/sudo -n /usr/local/libexec/hermes-agent/codex-mcp-ssh\n"
                return "forcecommand /usr/bin/false\n"
            return ""

        module.run.side_effect = fake_run
        before = module.CONVERSATION_SSH.read_bytes()
        with patch("sys.argv", [str(SCRIPT), "--execute"]):
            module.main()
        self.assertEqual(module.CONVERSATION_SSH.read_bytes(), before)

    def test_changed_conversation_policy_keeps_drain(self):
        module.CONVERSATION_SSH.write_text("Match User codex-hermes-mcp\nMatch all\n")

        def fake_run(*args):
            if "-T" in args:
                if "user=codex-hermes-mcp,addr=127.0.0.1,host=localhost" in args:
                    result = "forcecommand /usr/bin/sudo -n /usr/local/libexec/hermes-agent/codex-mcp-ssh\n"
                    return result + ("changed\n" if module.DENY.exists() else "")
                return "forcecommand /usr/bin/false\n"
            return ""

        module.run.side_effect = fake_run
        with patch("sys.argv", [str(SCRIPT), "--execute"]), self.assertRaisesRegex(RuntimeError, "conversation endpoint policy changed"):
            module.main()
        self.assertTrue(module.DENY.exists())
        self.assertTrue(module.KEYS.exists())


if __name__ == "__main__":
    unittest.main()
