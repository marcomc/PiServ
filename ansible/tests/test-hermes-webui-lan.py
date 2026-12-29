"""Exercise the managed TLS comparison with independent served certificates."""

import importlib.util
import ssl
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch



TASKS = Path(__file__).resolve().parents[1] / "tasks/hermes-desktop-https.yml"


class ServedCertificateTests(unittest.TestCase):
    def test_webui_rotation_is_detected_and_then_converges(self):
        helper = TASKS.parents[1] / "files/check-served-tls.py"
        spec = importlib.util.spec_from_file_location("tls_probe", helper)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        def pem(value):
            return "-----BEGIN CERTIFICATE-----\n" + value + "\n-----END CERTIFICATE-----\n"

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            desktop, webui = root / "desktop.pem", root / "webui.pem"
            desktop.write_text(pem("ZGVza3RvcA=="), encoding="ascii")
            webui.write_text(pem("d2VidWktbmV3"), encoding="ascii")
            served = {"desktop.example.test": desktop.read_text(), "webui.example.test": pem("b2xk")}

            def wrap_socket(_connection, server_hostname):
                connection = MagicMock()
                connection.__enter__.return_value = connection
                connection.getpeercert.return_value = ssl.PEM_cert_to_DER_cert(served[server_hostname])
                return connection

            def check(hostname, certificate):
                context = MagicMock()
                context.wrap_socket.side_effect = wrap_socket
                with (
                    patch.object(module.socket, "create_connection", return_value=MagicMock()),
                    patch.object(module.ssl, "SSLContext", return_value=context),
                ):
                    return module.matches("127.0.0.1", "443", hostname, certificate)


            self.assertTrue(check("desktop.example.test", desktop))
            self.assertFalse(check("webui.example.test", webui))
            served["webui.example.test"] = webui.read_text()
            self.assertTrue(check("webui.example.test", webui))
            self.assertTrue(check("desktop.example.test", desktop))


class ListenerIdentityTests(unittest.TestCase):
    @unittest.skipUnless(Path("/proc/net/tcp").exists(), "Linux procfs is required")
    def test_listener_must_belong_to_the_service_process(self):
        inspector = TASKS.parents[1] / "roles/hermes_webui/files/inspect-service.py"
        spec = importlib.util.spec_from_file_location("webui_inspector", inspector)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            self.assertTrue(module.owns_listener(Path("/proc/self"), port))
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                self.assertFalse(module.owns_listener(Path(f"/proc/{child.pid}"), port))
                self.assertNotEqual(child.pid, os.getpid())
            finally:
                child.terminate()
                child.wait()

    def test_unrelated_socket_and_stale_mounts_are_rejected(self):
        inspector = TASKS.parents[1] / "roles/hermes_webui/files/inspect-service.py"
        spec = importlib.util.spec_from_file_location("webui_inspector", inspector)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            process = root / "123"
            process.mkdir()
            (root / ".env").write_bytes(b"KEY=value\n")
            (process / "environ").write_bytes(b"KEY=value\0")
            with (
                patch.object(module, "Path", side_effect=lambda path: root if path == "/proc" else Path(path)),
                patch.object(module, "main_pid", return_value=123),
                patch.object(module, "mounts_current", return_value=True) as mounts,
                patch.object(module, "owns_listener", return_value=False) as listener,
            ):
                args = ("hermes-webui.service", root, 8787, process.owner(), True, root, "", "")
                self.assertEqual(module.inspect(*args), "waiting")
                listener.return_value = True
                self.assertEqual(module.inspect(*args), "current")
                mounts.return_value = False
                self.assertEqual(module.inspect(*args), "stale")


if __name__ == "__main__":
    unittest.main()
