"""Exercise the actual rotation login tasks against a disposable dashboard."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = Path(__file__).resolve().parents[2]


class RotationLoginTest(unittest.TestCase):
    def test_login_and_failure_paths(self):
        for case in ("success", "bad_password", "wrong_identity", "missing_cookie", "bad_logout"):
            with self.subTest(case=case):
                events = []

                class Handler(BaseHTTPRequestHandler):
                    def log_message(self, *_):
                        pass

                    def reply(self, status, body, cookie=False):
                        self.send_response(status)
                        self.send_header("Content-Type", "application/json")
                        if status == 302:
                            self.send_header("Location", "/elsewhere" if case == "bad_logout" else "/login")
                        if cookie:
                            self.send_header("Set-Cookie", "session=fixture; Path=/")
                        self.end_headers()
                        self.wfile.write(json.dumps(body).encode())

                    def do_POST(self):
                        events.append(self.path)
                        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                        if self.path == "/auth/password-login":
                            if case == "bad_password" or json.loads(body) != {
                                "provider": "basic", "username": "fixture", "password": "fixture-password"
                            }:
                                self.reply(401, {})
                            else:
                                self.reply(200, {"ok": True}, case != "missing_cookie")
                        elif self.path == "/auth/logout" and self.headers.get("Cookie") == "session=fixture":
                            self.reply(302, {})
                        else:
                            self.reply(401, {})

                    def do_GET(self):
                        events.append(self.path)
                        if self.path == "/api/config":
                            self.reply(503 if case == "success" and events.count("/api/config") == 1 else 401, {})
                        elif self.path == "/api/auth/me" and self.headers.get("Cookie") == "session=fixture":
                            self.reply(200, {"provider": "basic",
                                             "user_id": "other" if case == "wrong_identity" else "fixture"})
                        else:
                            self.reply(401, {})

                with HTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as tmp:
                    worker = threading.Thread(target=server.serve_forever)
                    worker.start()
                    try:
                        variables = Path(tmp) / "vars.json"
                        variables.write_text(json.dumps({
                            "hermes_agent_dashboard_port": server.server_port,
                            "hermes_agent_dashboard_basic_auth_username": "fixture",
                            "hermes_agent_dashboard_requested_password": "fixture-password",
                            "hermes_agent_dashboard_public_url": "",
                        }))
                        result = subprocess.run(
                            ["ansible-playbook", "-i", "localhost,", "-c", "local",
                             str(ROOT / "ansible/tests/hermes-dashboard-rotation-login-fixture.yml"),
                             "--extra-vars", "@" + str(variables)],
                            cwd=ROOT, capture_output=True, text=True, timeout=60, check=False,
                            env={**os.environ, "ANSIBLE_NOCOLOR": "1"},
                        )
                    finally:
                        server.shutdown()
                        worker.join()
                self.assertEqual(result.returncode == 0, case == "success", result.stdout + result.stderr)
                expected = ["/api/config", "/auth/password-login"]
                if case == "success":
                    expected.insert(0, "/api/config")
                if case in ("success", "wrong_identity", "bad_logout"):
                    expected += ["/api/auth/me", "/auth/logout"]
                self.assertEqual(events, expected)

    @unittest.skipUnless(os.environ.get("PISERV_ROTATION_LINUX_FIXTURE") == "1",
                         "requires root-owned Linux credential fixture")
    def test_locked_rotation_restores_after_failed_login(self):
        for recovery_fails in (False, True):
            self.exercise_recovery(recovery_fails)

    def exercise_recovery(self, recovery_fails):
        import shutil
        import sys

        with tempfile.TemporaryDirectory(dir="/root") as tmp:
            root = Path(tmp)
            role = root / "role"
            shutil.copytree(ROOT / "ansible/roles/hermes_agent", role)
            tasks = role / "tasks"
            # Only service/runtime reconciliation is replaced. Rotation, journal,
            # credential publication, verification and recovery use the real tasks.
            (tasks / "validate-service-policy.yml").write_text(
                "- name: Read fixture policy\n"
                "  ansible.builtin.slurp:\n"
                "    src: \"{{ hermes_agent_managed_config_path }}\"\n"
                "  register: hermes_agent_service_policy\n"
            )
            (tasks / "reconcile-service-policy.yml").write_text(
                "- name: Simulate recovery service failure\n"
                "  ansible.builtin.fail:\n"
                "    msg: Fixture recovery failure\n"
                "  when: hermes_agent_dashboard_restored | default(false)\n"
                if recovery_fails else "[]\n"
            )
            (tasks / "validate-dashboard-credential-ancestors.yml").write_text("[]\n")
            (root / "install/plugins/dashboard_auth").mkdir(parents=True)
            (root / "home").mkdir()
            (root / "venv/bin").mkdir(parents=True)
            (root / "venv/bin/python").symlink_to(sys.executable)
            (root / "install/plugins/dashboard_auth/basic.py").write_text(
                "import hashlib\ndef hash_password(p): return hashlib.sha256(p.encode()).hexdigest()\n"
            )
            import hashlib
            import yaml
            old = {"username": "fixture-admin", "password_hash": hashlib.sha256(b"old").hexdigest(),
                   "secret": "fixture-secret", "session_ttl_seconds": 1234}
            (root / "auth.yml").write_text(yaml.safe_dump(old))
            (root / "password").write_text("old")
            (root / "password.managed.yml").write_text(yaml.safe_dump({
                "path": str(root / "password"), "sha256": hashlib.sha256(b"old").hexdigest()
            }))
            (root / "install/config.yaml").write_text(yaml.safe_dump({"dashboard": {"basic_auth": old}}))
            (root / "home/config.yaml").write_text("{}")
            for file in (root / "auth.yml", root / "password", root / "password.managed.yml",
                         root / "home/config.yaml"):
                file.chmod(0o600)
            (root / "install/config.yaml").chmod(0o640)
            before = {file: file.read_bytes() for file in (root / "auth.yml", root / "password",
                      root / "password.managed.yml", root / "install/config.yaml", root / "home/config.yaml")}
            with HTTPServer(("127.0.0.1", 0), type("RejectLogin", (BaseHTTPRequestHandler,), {
                "log_message": lambda *args: None,
                "do_POST": lambda handler: (handler.send_response(401), handler.end_headers()),
                "do_GET": lambda handler: (handler.send_response(401), handler.end_headers()),
            })) as server:
                worker = threading.Thread(target=server.serve_forever)
                worker.start()
                try:
                    variables = root / "vars.json"
                    variables.write_text(json.dumps({"fixture_root": tmp, "fixture_role": str(role),
                                                     "fixture_recovery_fails": recovery_fails,
                                                     "hermes_agent_dashboard_port": server.server_port}))
                    result = subprocess.run(
                        ["ansible-playbook", "-i", "localhost,", "-c", "local",
                         str(ROOT / "ansible/tests/hermes-dashboard-rotation-rescue-fixture.yml"),
                         "--extra-vars", "@" + str(variables)],
                        cwd=ROOT, capture_output=True, text=True, timeout=120, check=False,
                    )
                finally:
                    server.shutdown()
                    worker.join()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for file, content in before.items():
                self.assertEqual(file.read_bytes(), content, str(file))
            self.assertEqual((root / "auth.yml.rotation.yml").exists(), recovery_fails)


if __name__ == "__main__":
    unittest.main()
