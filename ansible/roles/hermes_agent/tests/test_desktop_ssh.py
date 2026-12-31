"""Exercise the Desktop SSH lifecycle in a disposable Debian container."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
PLAYBOOK = ROOT / "ansible/playbooks/hermes-desktop-ssh.yml"
KEY = Path("/etc/ssh/hermes-desktop-ssh.keys")
LAUNCHER = Path("/usr/local/libexec/hermes-desktop-ssh-session")
SUDO = Path("/etc/sudoers.d/hermes-desktop-ssh")
SSHD = Path("/etc/ssh/sshd_config.d/90-hermes-desktop-ssh.conf")
HOME = Path("/var/lib/hermes-agent")
FAIL_RELOAD = Path("/run/desktop-ssh-fail-reload")
PENDING = Path("/etc/ssh/hermes-desktop-ssh.reload-pending")
RELOAD_LOG = Path("/run/desktop-ssh-reloads")
SYSTEMCTL = Path("/usr/local/bin/systemctl")


@unittest.skipUnless(
    os.environ.get("HERMES_DESKTOP_SSH_TEST_CONTAINER") == "1"
    and Path("/.dockerenv").exists(),
    "Run only in the disposable Desktop SSH test container",
)
class DesktopSshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if HOME.exists() or KEY.exists() or SYSTEMCTL.exists():
            raise RuntimeError("The fixture requires a clean disposable container")
        subprocess.run(["ssh-keygen", "-A"], check=True, capture_output=True)
        Path("/run/sshd").mkdir(parents=True, exist_ok=True)
        Path("/usr/local/libexec").mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["useradd", "--system", "--user-group", "--home-dir", str(HOME),
             "--shell", "/usr/sbin/nologin", "hermes-agent"], check=True,
        )
        (HOME / "workspace").mkdir(parents=True)
        shutil.chown(HOME, user="hermes-agent", group="hermes-agent")
        HOME.chmod(0o700)
        token = HOME / "home-assistant-mcp.env"
        token.write_text("HASS_MCP_TOKEN=fixture-token\n")
        shutil.chown(token, user="hermes-agent", group="hermes-agent")
        token.chmod(0o600)
        policy = Path("/etc/hermes-agent/policies/smart-home-AGENTS.md")
        policy.parent.mkdir(parents=True)
        policy.write_text("Fixture policy\n")
        SYSTEMCTL.write_text(
            "#!/usr/bin/python3\n"
            "import pathlib, sys\n"
            "flag = pathlib.Path('/run/desktop-ssh-fail-reload')\n"
            "if 'reload' in sys.argv:\n"
            "    with open('/run/desktop-ssh-reloads', 'a') as log: log.write('reload\\n')\n"
            "if 'reload' in sys.argv and flag.exists():\n"
            "    flag.unlink(); sys.exit(1)\n"
            "if 'show' in sys.argv:\n"
            "    print('Id=ssh.service\\nLoadState=loaded\\nActiveState=active"
            "\\nUnitFileState=enabled')\n"
        )
        SYSTEMCTL.chmod(0o755)
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.directory = Path(cls.temp.name)
        cls.keys = []
        for n in range(2):
            key = cls.directory / f"key-{n}"
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                check=True,
            )
            cls.keys.append(key.with_suffix(".pub").read_text().strip())

    def apply(self, key, check=False, **overrides):
        values = {"ansible_become": False, "hermes_desktop_ssh_public_key": key,
                  "piserv_hermes_agent_manage_home_assistant_mcp": True}
        values.update(overrides)
        args = ["ansible-playbook", str(PLAYBOOK), "-i", "piserv,", "-c", "local",
                "-e", json.dumps(values)]
        if check:
            args.append("--check")
        return subprocess.run(args, text=True, capture_output=True, timeout=120)

    def test_lifecycle(self):
        first = self.apply(self.keys[0])
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        files = [KEY, LAUNCHER, SUDO, SSHD]
        original = [p.read_bytes() for p in files]
        self.assertIn(b"User=hermes-agent", original[1])
        self.assertIn(b"ProtectSystem=strict", original[1])
        self.assertIn(b"BindReadOnlyPaths=", original[1])
        self.assertIn(b"KillMode=process", original[1])
        self.assertIn(b"HERMES_HOME=/var/lib/hermes-agent", original[1])
        self.assertIn(b"/var/lib/hermes-agent/home-assistant-mcp.env", original[1])
        self.assertNotIn(b"EnvironmentFile=", original[1])
        self.assertNotIn(b"fixture-token", original[1])
        subprocess.run(["/usr/sbin/sshd", "-t"], check=True)
        policy = subprocess.check_output(
            ["/usr/sbin/sshd", "-T", "-C",
             "user=hermes-desktop-ssh,host=localhost,addr=127.0.0.1"], text=True,
        )
        self.assertIn("allowtcpforwarding local", policy)
        self.assertIn("permitopen 127.0.0.1:* localhost:*", policy)
        self.assertIn("permituserrc no", policy)
        self.assertEqual(RELOAD_LOG.read_text().splitlines(), ["reload"])
        self.assertFalse(PENDING.exists())
        self.verify_unprivileged_token_loading()
        preview = self.apply(self.keys[0], check=True)
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn("changed=0", preview.stdout)
        again = self.apply(self.keys[0])
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("changed=0", again.stdout)
        self.assertEqual(RELOAD_LOG.read_text().splitlines(), ["reload"])
        self.assertEqual(original, [p.read_bytes() for p in files])

        # Simulate interruption after writing configuration but before reloading.
        PENDING.write_text("PiServ Hermes Desktop SSH v1\n")
        PENDING.chmod(0o600)
        retry = self.apply(self.keys[0])
        self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
        self.assertEqual(RELOAD_LOG.read_text().splitlines(), ["reload"] * 2)
        self.assertFalse(PENDING.exists())

        # A pending candidate with unsafe effective policy must never be reloaded.
        PENDING.write_text("PiServ Hermes Desktop SSH v1\n")
        PENDING.chmod(0o600)
        config = Path("/etc/ssh/sshd_config")
        previous_config = config.read_bytes()
        try:
            config.write_bytes(b"TrustedUserCAKeys /etc/ssh/ssh_host_ed25519_key.pub\n" + previous_config)
            unsafe = self.apply(self.keys[0])
            self.assertNotEqual(unsafe.returncode, 0)
            self.assertIn("Require the intended SSH restrictions before reload", unsafe.stdout)
            self.assertEqual(RELOAD_LOG.read_text().splitlines(), ["reload"] * 2)
            self.assertTrue(PENDING.exists())
        finally:
            config.write_bytes(previous_config)
        recovered = self.apply(self.keys[0])
        self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
        self.assertEqual(RELOAD_LOG.read_text().splitlines(), ["reload"] * 3)
        self.assertFalse(PENDING.exists())

        PENDING.write_text("PiServ Hermes Desktop SSH v1\n")
        PENDING.chmod(0o600)
        FAIL_RELOAD.touch()
        failed = self.apply(self.keys[1])
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("Report the failed Desktop SSH reconciliation", failed.stdout)
        self.assertEqual(RELOAD_LOG.read_text().splitlines(), ["reload"] * 5)
        self.assertFalse(PENDING.exists())
        self.assertEqual(original, [p.read_bytes() for p in files])

        bad = self.apply(self.keys[0], hermes_agent_desktop_ssh_session="/etc/passwd")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("Validate Desktop SSH identities and paths", bad.stdout)
        backup = LAUNCHER.with_suffix(".fixture-backup")
        try:
            LAUNCHER.rename(backup)
            LAUNCHER.symlink_to(backup)
            linked = self.apply(self.keys[0], check=True)
            self.assertNotEqual(linked.returncode, 0)
            self.assertIn("Require existing managed paths to be root controlled", linked.stdout)
        finally:
            LAUNCHER.unlink(missing_ok=True)
            backup.rename(LAUNCHER)
        missing = self.apply("")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("Require an explicitly supplied Desktop public key", missing.stdout)
        token = HOME / "home-assistant-mcp.env"
        try:
            token.chmod(0o644)
            unsafe = self.apply(self.keys[0], check=True)
            self.assertNotEqual(unsafe.returncode, 0)
            self.assertIn("Require a private service-owned Desktop SSH environment file", unsafe.stdout)
        finally:
            token.chmod(0o600)
        disabled = self.apply(
            self.keys[0], check=True, piserv_hermes_agent_manage_home_assistant_mcp=False,
        )
        self.assertEqual(disabled.returncode, 0, disabled.stdout + disabled.stderr)
        fragment = Path("/etc/ssh/sshd_config.d/01-conflict.conf")
        try:
            fragment.write_text("Match Address 192.0.2.0/24\n  PermitTTY yes\n")
            conflict = self.apply(self.keys[0], check=True)
            self.assertNotEqual(conflict.returncode, 0)
            self.assertIn("Reject SSH includes and matches", conflict.stdout)
        finally:
            fragment.unlink(missing_ok=True)
        self.assertEqual(original, [p.read_bytes() for p in files])

    def verify_unprivileged_token_loading(self):
        runner = Path("/usr/local/bin/systemd-run-fixture")
        self.assertFalse(runner.exists())
        launcher = self.directory / "launcher-fixture"
        launcher.write_bytes(LAUNCHER.read_bytes().replace(b"/usr/bin/systemd-run", os.fsencode(runner)))
        launcher.chmod(0o755)
        runner.write_text(
            "#!/usr/bin/python3\n"
            "import os, pwd, sys\n"
            "user = pwd.getpwnam('hermes-agent')\n"
            "os.initgroups(user.pw_name, user.pw_gid)\n"
            "os.setgid(user.pw_gid); os.setuid(user.pw_uid)\n"
            "args = sys.argv[sys.argv.index('--') + 1:]\n"
            "os.execv(args[0], args)\n"
        )
        runner.chmod(0o755)
        token = HOME / "home-assistant-mcp.env"
        saved = HOME / "fixture-token-backup"
        private = self.directory / "root-only.env"
        private.write_text("HASS_MCP_TOKEN=root-only-fixture\n")
        private.chmod(0o600)
        try:
            valid = subprocess.run(
                [str(launcher), 'test "$(id -un)" = hermes-agent && test "$HASS_MCP_TOKEN" = fixture-token'],
                capture_output=True,
            )
            self.assertEqual(valid.returncode, 0, valid.stderr)
            token.rename(saved)
            token.symlink_to(private)
            denied = subprocess.run([str(launcher), "true"], capture_output=True)
            self.assertNotEqual(denied.returncode, 0)
        finally:
            if saved.exists():
                token.unlink(missing_ok=True)
                saved.rename(token)
            runner.unlink()


if __name__ == "__main__":
    unittest.main()
