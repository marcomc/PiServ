#!/usr/bin/env python3
"""Exercise the rendered credential-isolating Home Assistant MCP broker."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch


def load_broker(broker_path: Path):
    """Import the rendered broker without executing its stdio entry point."""
    spec = importlib.util.spec_from_file_location("rendered_ha_mcp_broker", broker_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load broker: {broker_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HomeAssistantFixture(BaseHTTPRequestHandler):
    """Record one broker request and reply with a compact JSON-RPC result."""

    received_headers: ClassVar[dict[str, str]] = {}
    received_body: bytes = b""
    received_path: str = ""
    request_count = 0

    def do_POST(self) -> None:
        type(self).request_count += 1
        content_length = int(self.headers["Content-Length"])
        type(self).received_headers = dict(self.headers.items())
        type(self).received_path = self.path
        type(self).received_body = self.rfile.read(content_length)
        request = json.loads(type(self).received_body)
        body = json.dumps(
            {"jsonrpc": "2.0", "id": request["id"], "result": {"ok": True}}
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Mcp-Session-Id", "fixture-session")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


class BrokerTests(unittest.TestCase):
    """Verify fixed-target forwarding never returns the upstream bearer token."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), HomeAssistantFixture)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.broker = load_broker(Path(sys.argv[1]))
        cls.broker.CONNECTOR = {
            "url": f"http://127.0.0.1:{cls.server.server_port}/api/mcp",
            "headers": {"Authorization": "Bearer ${HASS_MCP_TOKEN}"},
        }

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    @contextmanager
    def token_fixture(self, contents: bytes):
        """Provide a private token path owned by the current test identity."""
        with tempfile.TemporaryDirectory() as directory:
            directory = os.path.realpath(directory)
            os.chmod(directory, 0o700)
            token_path = Path(directory) / "home-assistant-mcp.env"
            token_path.write_bytes(contents)
            token_path.chmod(0o400)
            with patch.dict(
                os.environ, {"CREDENTIALS_DIRECTORY": directory}, clear=False
            ):
                yield token_path

    def test_reads_fixed_private_token_file_as_bounded_data(self) -> None:
        with self.token_fixture(b"HASS_MCP_TOKEN=fixture-bearer-token\n"):
            self.assertEqual(self.broker._read_credentials(), {"HASS_MCP_TOKEN": "fixture-bearer-token"})

    def test_socket_mode_ignores_token_environment(self) -> None:
        socket_path = "/run/hermes-delegation-mcp.12345678/broker.sock"
        with (
            self.token_fixture(b"HASS_MCP_TOKEN=fixed-file-token\n"),
            patch.dict(
                os.environ,
                {
                    self.broker.SOCKET_ENV_VAR: socket_path,
                    "HASS_MCP_TOKEN": "untrusted-environment-token",
                },
                clear=False,
            ),
            patch.object(self.broker, "_serve_socket", return_value=0) as serve_socket,
        ):
            self.assertEqual(self.broker.main(), 0)
        serve_socket.assert_called_once_with(socket_path, {"HASS_MCP_TOKEN": "fixed-file-token"})

    def test_rejects_replaceable_or_malformed_token_sources(self) -> None:
        cases = [
            (b"HASS_MCP_TOKEN=fixture\nHASS_MCP_TOKEN=other\n", None),
            (b"HASS_MCP_TOKEN=" + b"x" * self.broker.MAX_TOKEN_FILE_BYTES, None),
            (b"HASS_MCP_TOKEN=fixture\n", 0o440),
        ]
        for contents, mode in cases:
            with (
                self.subTest(mode=mode, size=len(contents)),
                self.token_fixture(contents) as token_path,
            ):
                if mode is not None:
                    token_path.chmod(mode)
                with self.assertRaisesRegex(
                    self.broker.BrokerError, "credential (file|path) is invalid"
                ):
                    self.broker._read_credentials()

    def test_rejects_a_symlink_token_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            directory = os.path.realpath(directory)
            os.chmod(directory, 0o700)
            target = Path(directory) / "target"
            target.write_text("HASS_MCP_TOKEN=fixture\n", encoding="ascii")
            target.chmod(0o400)
            token_path = Path(directory) / "home-assistant-mcp.env"
            token_path.symlink_to(target)
            with (
                patch.dict(
                    os.environ, {"CREDENTIALS_DIRECTORY": directory}, clear=False
                ),
                self.assertRaises(OSError),
            ):
                self.broker._read_credentials()

    @unittest.skipUnless(
        sys.platform == "linux" and os.geteuid() == 0,
        "root Linux capability fixture required",
    )
    def test_root_reads_loaded_credential_with_empty_effective_capabilities(
        self,
    ) -> None:
        runner = """
import ctypes
import importlib.util
import sys

class Header(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]

class Data(ctypes.Structure):
    _fields_ = [
        ("effective", ctypes.c_uint32),
        ("permitted", ctypes.c_uint32),
        ("inheritable", ctypes.c_uint32),
    ]

spec = importlib.util.spec_from_file_location("broker", sys.argv[1])
broker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(broker)
header = Header(0x20080522, 0)
data = (Data * 2)()
if ctypes.CDLL(None, use_errno=True).capset(ctypes.byref(header), data) != 0:
    raise SystemExit(2)
if broker._read_credentials() != {"HASS_MCP_TOKEN": "fixture-bearer-token"}:
    raise SystemExit(3)
"""
        with self.token_fixture(b"HASS_MCP_TOKEN=fixture-bearer-token\n"):
            result = subprocess.run(
                [sys.executable, "-c", runner, str(Path(sys.argv[1]))],
                capture_output=True,
                check=False,
                env=os.environ.copy(),
                timeout=5,
            )
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8"))

    def test_forwards_only_to_fixed_target_with_broker_owned_token(self) -> None:
        messages, session_id = self.broker.forward_frame(
            b'{"jsonrpc":"2.0","id":7,"method":"tools/list","params":{}}',
            {"HASS_MCP_TOKEN": "fixture-bearer-token"},
            None,
        )
        self.assertEqual(session_id, "fixture-session")
        self.assertEqual(
            messages,
            ['{"jsonrpc":"2.0","id":7,"result":{"ok":true}}'],
        )
        self.assertEqual(
            HomeAssistantFixture.received_headers["Authorization"],
            "Bearer fixture-bearer-token",
        )
        self.assertNotIn("fixture-bearer-token", "\n".join(messages))
        self.assertEqual(
            json.loads(HomeAssistantFixture.received_body)["method"], "tools/list"
        )

    def test_custom_url_and_headers_use_only_private_credentials(self) -> None:
        connector = {
            "url": "${HA_BASE}/home/api/mcp?instance=one",
            "headers": {"Authorization": "Bearer ${HASS_MCP_TOKEN}", "X-Client": "${CLIENT_ID}"},
        }
        credentials = {
            "HA_BASE": f"http://127.0.0.1:{self.server.server_port}",
            "HASS_MCP_TOKEN": "fixture-bearer-token",
            "CLIENT_ID": "custom-client",
            "UNRELATED": "never-forward",
        }
        with patch.object(self.broker, "CONNECTOR", connector):
            with self.token_fixture(
                "".join(f"{key}={value}\n" for key, value in credentials.items()).encode()
            ):
                private = self.broker._read_credentials()
            messages, _ = self.broker.forward_frame(
                b'{"jsonrpc":"2.0","id":9,"method":"tools/list"}', private, None
            )
        self.assertEqual(HomeAssistantFixture.received_path, "/home/api/mcp?instance=one")
        self.assertEqual(HomeAssistantFixture.received_headers["X-Client"], "custom-client")
        self.assertEqual(HomeAssistantFixture.received_headers["Authorization"], "Bearer fixture-bearer-token")
        self.assertNotIn("never-forward", str(HomeAssistantFixture.received_headers))
        self.assertNotIn("fixture-bearer-token", str(messages))

    def test_target_preserves_configured_endpoint(self) -> None:
        for url, expected in (
            ("http://example.test", ("example.test", None, "/")),
            ("https://example.test:8443/custom/mcp?instance=one",
             ("example.test", 8443, "/custom/mcp?instance=one")),
            ("http://[::1]:8123/home/api/mcp", ("::1", 8123, "/home/api/mcp")),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.broker._parse_target(url)[1:], expected)

    def test_rejects_unsafe_connector_values(self) -> None:
        cases = [
            ({"url": "${MISSING}/api/mcp", "headers": {}}, {}),
            ({"url": "http://user:pass@example/api/mcp", "headers": {}}, {}),
            ({"url": "http://@example/api/mcp", "headers": {}}, {}),
            ({"url": "http://example/home/api/mcp#fragment", "headers": {}}, {}),
            ({"url": "http://example:invalid/home/api/mcp", "headers": {}}, {}),
            ({"url": "file:///home/api/mcp", "headers": {}}, {}),
            ({"url": "http://example/api/mcp?bad value", "headers": {}}, {}),
            ({"url": "http://example/api/mcp", "headers": {"Proxy-Authorization": "x"}}, {}),
            ({"url": "http://example/api/mcp", "headers": {"Host": "other"}}, {}),
            ({"url": "http://example/api/mcp", "headers": {"X-Client": "bad\nvalue"}}, {}),
            ({"url": "http://example/api/mcp", "headers": {"X": "one", "x": "two"}}, {}),
        ]
        for connector, credentials in cases:
            with self.subTest(connector=connector), patch.object(self.broker, "CONNECTOR", connector):
                with self.assertRaises(self.broker.BrokerError):
                    url, _ = self.broker._resolve_connector(credentials)
                    self.broker._parse_target(url)

    def test_pretty_json_and_multiline_sse_emit_single_line_frames(self) -> None:
        message = {"jsonrpc": "2.0", "id": 7, "result": {"text": "first\nsecond"}}
        pretty = json.dumps(message, indent=2)
        event = "\n".join("data: " + line for line in pretty.splitlines())
        cases = [
            (pretty.encode(), "application/json; charset=utf-8"),
            (("event: message\n" + event + "\n\n" + event + "\n\n").encode(),
             "text/event-stream; charset=utf-8"),
        ]
        for body, content_type in cases:
            with self.subTest(content_type=content_type):
                messages = self.broker._response_messages(body, content_type)
                expected_count = 2 if content_type.startswith("text/event-stream") else 1
                self.assertEqual(len(messages), expected_count)
                source = io.BytesIO(b'{"jsonrpc":"2.0","id":7,"method":"tools/list"}\n')
                output = io.StringIO()
                with patch.object(self.broker, "forward_frame", return_value=(messages, None)):
                    self.broker._serve(source, output, {"HASS_MCP_TOKEN": "fixture-bearer-token"})
                frames = output.getvalue().splitlines()
                self.assertEqual(len(frames), expected_count)
                self.assertEqual([json.loads(frame) for frame in frames], [message] * expected_count)

    def test_rejects_an_oversized_frame_before_upstream_connection(self) -> None:
        with self.assertRaisesRegex(self.broker.BrokerError, "frame exceeded"):
            self.broker.forward_frame(
                b"x" * (self.broker.MAX_FRAME_BYTES + 1),
                {"HASS_MCP_TOKEN": "fixture-bearer-token"},
                None,
            )

    @unittest.skipUnless(hasattr(select, "POLLRDHUP"), "Linux socket polling required")
    def test_disconnect_stops_broker_during_blocked_request(self) -> None:
        parent, child = socket.socketpair()
        runner = """
import importlib.util, socket, sys, threading, time
spec = importlib.util.spec_from_file_location("broker", sys.argv[1])
broker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(broker)
connection = socket.socket(fileno=int(sys.argv[2]))
threading.Thread(target=broker._stop_on_disconnect, args=(connection,), daemon=True).start()
print("ready", flush=True)
time.sleep(20)
raise SystemExit(1)
"""
        process = subprocess.Popen(
            [sys.executable, "-c", runner, str(Path(sys.argv[1])), str(child.fileno())],
            pass_fds=(child.fileno(),), stdout=subprocess.PIPE,
        )
        child.close()
        try:
            self.assertEqual(process.stdout.readline(), b"ready\n")
            parent.close()
            self.assertEqual(process.wait(timeout=3), 0)
        finally:
            parent.close()
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()

    def test_boundary_rejection_preserves_the_next_frame(self) -> None:
        valid = b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
        stream = io.BytesIO(b"x" * (self.broker.MAX_FRAME_BYTES + 1) + b"\n" + valid + b"\n")
        self.assertEqual(list(self.broker._bounded_frames(stream)), [None, valid])

    def test_main_rejects_an_oversized_stdin_line_before_upstream_connection(self) -> None:
        request_count_before = HomeAssistantFixture.request_count
        runner = """
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("broker", sys.argv[1])
broker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(broker)
broker.CONNECTOR = {
    "url": sys.argv[2], "headers": {"Authorization": "Bearer ${HASS_MCP_TOKEN}"}
}
raise SystemExit(broker.main())
"""
        environment = os.environ.copy()
        environment["HASS_MCP_TOKEN"] = "fixture-bearer-token"
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                runner,
                str(Path(sys.argv[1])),
                f"http://127.0.0.1:{self.server.server_port}/api/mcp",
            ],
            input=b"x" * (self.broker.MAX_FRAME_BYTES + 1) + b"\n",
            capture_output=True,
            check=False,
            env=environment,
            timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8"))
        self.assertIn(b"Home Assistant MCP broker rejected the request", result.stdout)
        self.assertNotIn(b"fixture-bearer-token", result.stdout)
        self.assertEqual(HomeAssistantFixture.request_count, request_count_before)

    def test_rejects_an_unreachable_dependency_without_a_fallback(self) -> None:
        original_connection = self.broker.HTTPConnection
        attempted_connections = 0

        class UnreachableConnection:
            def __init__(self, *args: object, **kwargs: object) -> None:
                nonlocal attempted_connections
                attempted_connections += 1

            def request(self, *args: object, **kwargs: object) -> None:
                raise OSError("fixture dependency unavailable")

            def close(self) -> None:
                return

        self.broker.CONNECTOR["url"] = "http://dependency.invalid/api/mcp"
        self.broker.HTTPConnection = UnreachableConnection
        try:
            with self.assertRaisesRegex(self.broker.BrokerError, "request failed"):
                self.broker.forward_frame(
                    b'{"jsonrpc":"2.0","id":8,"method":"tools/list","params":{}}',
                    {"HASS_MCP_TOKEN": "fixture-bearer-token"},
                    None,
                )
        finally:
            self.broker.HTTPConnection = original_connection
            self.broker.CONNECTOR["url"] = (
                f"http://127.0.0.1:{self.server.server_port}/api/mcp"
            )
        self.assertEqual(attempted_connections, 1)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} RENDERED_BROKER")
    unittest.main(argv=[sys.argv[0]], verbosity=2)
