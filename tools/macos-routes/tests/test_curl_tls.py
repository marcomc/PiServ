"""Verify HTTPS probes ignore user curl configuration and reject untrusted TLS."""

import http.server
import importlib.util
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('routes_tls', ROOT / 'macos-local-routes.py')
routes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(routes)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


class CurlTrustTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        home = Path(cls.temp.name)
        cls.cert, cls.key = home / 'cert.pem', home / 'key.pem'
        subprocess.run(['/usr/bin/openssl', 'req', '-x509', '-newkey', 'rsa:2048',
                        '-nodes', '-days', '1', '-subj', '/CN=localhost',
                        '-keyout', str(cls.key), '-out', str(cls.cert)],
                       capture_output=True, check=True, timeout=20)
        (home / '.curlrc').write_text('insecure\n')
        cls.env = os.environ.copy()
        for name in ('CURL_CA_BUNDLE', 'SSL_CERT_FILE', 'SSL_CERT_DIR'):
            cls.env.pop(name, None)
        cls.env.update(HOME=str(home), CURL_HOME=str(home), XDG_CONFIG_HOME=str(home))
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cls.cert, cls.key)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.thread.join, 5)
        cls.addClassCleanup(cls.server.shutdown)

    def test_untrusted_certificate_is_rejected_despite_curlrc(self):
        port = self.server.server_address[1]
        connect = f'localhost:443:127.0.0.1:{port}'
        # The control proves this curl actually reads the temporary configuration.
        control = subprocess.run(
            ['/usr/bin/curl', '--noproxy', '*', '--connect-to', connect,
             '--silent', '--show-error', '--output', '/dev/null', 'https://localhost/'],
            env=self.env, capture_output=True, text=True, timeout=6)
        self.assertEqual(control.returncode, 0, control.stderr)

        results = []

        def redirected(*args):
            result = subprocess.run([*args[:-1], '--connect-to', connect, args[-1]],
                                    env=self.env, capture_output=True, text=True, timeout=6)
            results.append((args, result))
            return result

        with patch.object(routes, 'run', side_effect=redirected):
            self.assertFalse(routes.https('localhost', '127.0.0.1'))
        self.assertEqual(results[0][0][:2], ('/usr/bin/curl', '-q'))
        self.assertEqual(results[0][1].returncode, 60, results[0][1].stderr)


if __name__ == '__main__':
    unittest.main()
