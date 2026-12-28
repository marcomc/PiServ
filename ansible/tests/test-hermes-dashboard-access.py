"""Exercise both dashboard page styles and authentication failure cases."""

import http.server
import json
import pathlib
import subprocess
import threading
import unittest


PLAYBOOK = pathlib.Path(__file__).with_suffix(".yml")


class DashboardAccessTests(unittest.TestCase):
    def validate(self, page_status, api_status, auth, check=False):
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers.get("Authorization")))
                self.send_response(page_status if self.path == "/" else api_status)
                self.end_headers()

            def log_message(self, *_args):
                pass

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                variables = {
                    "hermes_agent_dashboard_host": "127.0.0.1",
                    "hermes_agent_dashboard_port": server.server_port,
                    "hermes_agent_dashboard_manage_basic_auth": auth,
                }
                command = ["ansible-playbook", "-i", "localhost,", str(PLAYBOOK)]
                if check:
                    command.append("--check")
                command.extend(["-e", json.dumps(variables)])
                result = subprocess.run(command, capture_output=True, text=True, check=False)
            finally:
                server.shutdown()
                thread.join()
        return result, requests

    def test_spa_and_redirect_require_protected_api(self):
        for page in (200, 302):
            with self.subTest(page=page):
                result, requests = self.validate(page, 401, True, check=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(requests, [("/", None), ("/api/config", None)])

    def test_unprotected_api_fails_even_when_page_loads(self):
        result, _ = self.validate(200, 200, True)
        self.assertNotEqual(result.returncode, 0)

    def test_disabled_auth_requires_a_successful_page(self):
        result, requests = self.validate(200, 200, False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(requests, [("/", None)])
        result, _ = self.validate(302, 401, False)
        self.assertNotEqual(result.returncode, 0)

    def test_failed_page_is_rejected(self):
        result, _ = self.validate(500, 401, True)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
