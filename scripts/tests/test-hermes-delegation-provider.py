#!/usr/bin/env python3
"""Exercise the delegation provider using a private Unix socket and loopback upstream."""

import http.client
import json
import os
import runpy
import select
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "ansible/playbooks/templates/hermes-delegation-provider.py.j2"
if len(sys.argv) > 1 and not sys.argv[1].startswith("-") and Path(sys.argv[1]).is_file():
    SCRIPT = Path(sys.argv.pop(1)).resolve()
PROVIDER = runpy.run_path(str(SCRIPT))
KEY = "sk-fixture_only-123"
TOKEN = "Bearer delegated-local"
HEADERS = {"Authorization": TOKEN, "Content-Type": "application/json"}
REQUEST = {"model": "gpt-6-luna", "input": "hello"}
CHAT = {"model": "gpt-6-luna", "messages": [{"role": "user", "content": "hello"}]}
RESPONSES = "/v1/responses"
COMPLETIONS = "/v1/chat/completions"

# Only replace the TLS transport in the test child. Exercise the real HTTP parser,
# key reader, worker processes, peer credentials and relay entry point.
BOOTSTRAP = """
import http.client, runpy, ssl, sys
_, script, path, key_file, port, limit = sys.argv
def upstream(host, timeout, context):
    assert host == "api.openai.com" and context.check_hostname
    assert context.verify_mode == ssl.CERT_REQUIRED and 0 < timeout <= 240
    return http.client.HTTPConnection("127.0.0.1", int(port), timeout=5)
http.client.HTTPSConnection = upstream
main = runpy.run_path(script)["main"]
main.__globals__["KEY_FILE"] = key_file
sys.argv = [script, "broker", path, limit]
main()
"""


class KeyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / ".env"
        self.path.write_bytes(b"OTHER=ignored\nOPENAI_API_KEY=sk-Test_123\n")
        self.path.chmod(0o600)

    def test_fixed_source_and_literal_key(self):
        self.assertEqual(PROVIDER["KEY_FILE"], "/var/lib/hermes-agent/.env")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "wrong"}):
            self.assertEqual(PROVIDER["read_key"](self.path), "sk-Test_123")
            self.path.unlink()
            with self.assertRaises(FileNotFoundError):
                PROVIDER["read_key"](self.path)

    def test_rejects_nonliteral_missing_duplicate_and_oversize(self):
        for raw in (b"", b"# OPENAI_API_KEY=no", b"OPENAI_API_KEY=", b"OPENAI_API_KEY=x\r\n",
                    b"OPENAI_API_KEY='x'", b"OPENAI_API_KEY=x # note", b"OPENAI_API_KEY=x.y",
                    b"OPENAI_API_KEY=\xff", b"OPENAI_API_KEY=a\nOPENAI_API_KEY=a",
                    b"OPENAI_API_KEY=x\nexport OPENAI_API_KEY=y", b"OPENAI_API_KEY=a\n" + b"x" * 65536):
            with self.subTest(prefix=raw[:40]):
                self.path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    PROVIDER["read_key"](self.path)

    def test_ownership_mode_and_aliases(self):
        for name in ("geteuid", "getegid"):
            with patch.object(os, name, return_value=-1), self.assertRaises(ValueError):
                PROVIDER["read_key"](self.path)
        self.path.chmod(0o640)
        with self.assertRaises(ValueError):
            PROVIDER["read_key"](self.path)
        self.path.chmod(0o600)
        alias = self.path.with_name("alias")
        alias.symlink_to(self.path)
        with self.assertRaises(OSError):
            PROVIDER["read_key"](alias)
        alias.unlink()
        os.link(self.path, alias)
        with self.assertRaises(ValueError):
            PROVIDER["read_key"](self.path)
        alias.unlink()
        os.mkfifo(alias, 0o600)
        with self.assertRaises(ValueError):
            PROVIDER["read_key"](alias)


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, self.headers, body))
        status, content_type, chunks = self.server.answer
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Set-Cookie", KEY)
        self.send_header("Location", "https://invalid.example/" + KEY)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for chunk in chunks:
            if chunk is None:
                self.server.resume.wait(5)
                continue
            self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
        self.wfile.write(b"0\r\n\r\n")


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "requires Linux Unix peer credentials")
class ProviderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="hermes-delegation-mcp.")
        cls.addClassCleanup(temp.cleanup)
        directory = Path(temp.name).resolve()
        cls.path = directory / "provider" / "provider.sock"
        cls.path.parent.mkdir(mode=0o700)
        key_file = directory / ".env"
        key_file.write_text(f"OTHER=ignored\nOPENAI_API_KEY={KEY}\n")
        key_file.chmod(0o600)
        cls.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        cls.addClassCleanup(cls.upstream.server_close)
        threading.Thread(target=cls.upstream.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.upstream.shutdown)
        relay = cls.spawn(SCRIPT, "relay", cls.path)
        time.sleep(0.1)  # The relay starts before its broker.
        cls.spawn("-c", BOOTSTRAP, SCRIPT, cls.path, key_file, str(cls.upstream.server_port), "50")
        if not select.select([relay.stdout], [], [], 15)[0]:
            raise RuntimeError("relay readiness timeout")
        cls.port = int(relay.stdout.readline())

    @classmethod
    def spawn(cls, *args):
        process = subprocess.Popen(
            [sys.executable, "-I", "-B", *args], env={}, start_new_session=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        cls.addClassCleanup(cls.stop, process)
        return process

    @staticmethod
    def stop(process):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
        out, err = process.communicate(timeout=5)
        if out or err:
            raise AssertionError("unexpected provider process output")

    def setUp(self):
        self.upstream.calls = []
        self.upstream.resume = threading.Event()
        self.addCleanup(self.upstream.resume.set)
        self.upstream.answer = (200, "application/json", [b'{"output":[]}'])

    def request(self, data, path=RESPONSES, headers=None, method="POST"):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(client.close)
        client.request(method, path, data if isinstance(data, bytes) else json.dumps(data),
                       {**HEADERS, **(headers or {})})
        response = client.getresponse()
        self.addCleanup(response.close)
        self.assertNotIn(KEY, str(response.headers))
        self.assertIsNone(response.getheader("Location"))
        return response

    def test_budget_is_shared_by_direct_socket_workers(self):
        path = self.path.with_name("limited.sock")
        self.spawn("-c", BOOTSTRAP, SCRIPT, path, path.parent.parent / ".env",
                   str(self.upstream.server_port), "1")
        deadline = time.monotonic() + 5
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        for expected in (200, 502):
            with closing(PROVIDER["connect_broker"](str(path))) as client:
                client.request("POST", RESPONSES, json.dumps(REQUEST), HEADERS)
                with client.getresponse() as response:
                    self.assertEqual(response.status, expected)
                    response.read()
        self.assertEqual(len(self.upstream.calls), 1)
        self.assertIs(self.upstream.calls[0][2]["store"], False)

    def test_private_socket_and_local_function_history(self):
        info = self.path.lstat()
        self.assertTrue(stat.S_ISSOCK(info.st_mode))
        self.assertEqual((stat.S_IMODE(info.st_mode), info.st_uid), (0o600, os.geteuid()))
        tool = {"name": "ha_read", "parameters": {"type": "object"}}
        call = {"name": "ha_read", "arguments": "{}"}
        for path, body in (
            (RESPONSES, {**REQUEST, "include": ["reasoning.encrypted_content"], "tools": [{"type": "function", **tool}], "input": [
                {"role": "user", "content": [{"type": "input_text", "text": "read"}]},
                {"type": "reasoning", "id": "rs_test", "encrypted_content": "fixture",
                 "summary": [{"type": "summary_text", "text": "read"}]},
                {"type": "function_call", "call_id": "c", **call},
                {"type": "function_call_output", "call_id": "c", "output": "ok"}]}),
            (COMPLETIONS, {**CHAT, "tools": [{"type": "function", "function": tool}], "messages": [
                {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "c", "type": "function", "function": call}]},
                {"role": "tool", "tool_call_id": "c", "content": "ok"}]}),
        ):
            response = self.request(body, path, {"X-Stainless-Lang": "python", "User-Agent": "private"})
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), {"output": []})
            target, headers, sent = self.upstream.calls[-1]
            self.assertEqual((target, sent), (path, {**body, "store": False} if path == RESPONSES else body))
            self.assertEqual(headers["Authorization"], "Bearer " + KEY)
            self.assertNotIn("X-Stainless-Lang", headers)
            self.assertNotIn("User-Agent", headers)

    def test_streams_before_upstream_finishes_and_serves_concurrently(self):
        first = b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"hi"}\n\n'
        last = b'event: response.completed\ndata: {"type":"response.completed"}\n\n'
        self.upstream.answer = (200, "text/event-stream; charset=utf-8",
                                [b": private\n\n", first[:25], first[25:], None, last])
        stream = self.request({**REQUEST, "stream": True})
        self.assertEqual(stream.status, 200)
        self.assertEqual(stream.read(len(first)), first)
        self.upstream.answer = (200, "text/event-stream", [b'data: {"choices":[]}\r\n\r\ndata: [DONE]\r\n\r\n'])
        other = self.request({**CHAT, "stream": True}, COMPLETIONS)
        self.assertEqual(other.read(), b'data: {"choices":[]}\n\ndata: [DONE]\n\n')
        self.upstream.resume.set()
        self.assertEqual(stream.read(), last)

    def test_invalid_targets_headers_and_framing(self):
        for path in ("/v1/files", RESPONSES + "?x=y", "//v1/responses", "https://example.org/v1/responses"):
            self.assertEqual(self.request(REQUEST, path).status, 400)
        self.assertEqual(self.request(REQUEST, method="GET").status, 400)
        for headers in ({"Host": "api.openai.com"}, {"Authorization": "Bearer arbitrary"},
                        {"OpenAI-Project": "other"}, {"Proxy-Authorization": "secret"},
                        {"Content-Type": "text/plain"}, {"Transfer-Encoding": "chunked"},
                        {"Content-Length": "9999999"}, {"X-Forwarded-Host": "bad"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request(REQUEST, headers=headers).status, 400)
        self.assertFalse(self.upstream.calls)

    def test_direct_socket_enforces_policy_independently(self):
        for extra in (b"Content-Length: 3\r\n", b"Authorization: Bearer other\r\n", b""):
            with closing(socket.socket(socket.AF_UNIX)) as client:
                client.settimeout(3)
                client.connect(str(self.path))
                raw = json.dumps(REQUEST if extra else {**REQUEST, "model": "other"}).encode()
                client.sendall(b"POST /v1/responses HTTP/1.1\r\nHost: localhost\r\n"
                               b"Content-Type: application/json\r\nAuthorization: Bearer delegated-local\r\n"
                               + extra + f"Content-Length: {len(raw)}\r\n\r\n".encode() + raw)
                self.assertIn(b"400 Bad Request", client.recv(256))
        self.assertFalse(self.upstream.calls)

    def test_rejects_tools_references_attachments_and_credential_overrides(self):
        for extra in ({"include": ["file_search_call.results"]},
                      {"input": [{"type": "reasoning", "encrypted_content": "blob", "summary": [{"type": "image"}]}]},
                      {"model": "other"}, {"previous_response_id": "other"}, {"api_key": "client"},
                      {"tools": [{"type": "web_search"}]}, {"tools": [{"type": "mcp", "server_url": "https://example.org"}]},
                      {"tools": [{"type": "function", "name": "x", "parameters": {"$ref": "https://example.org"}}]},
                      {"input": [{"type": "item_reference", "id": "other"}]},
                      {"input": [{"role": "user", "content": [{"type": "input_file", "file_id": "x"}]}]},
                      {"input": [{"type": "function_call_output", "call_id": "c", "output": [{"type": "input_image"}]}]}):
            with self.subTest(extra=extra):
                self.assertEqual(self.request({**REQUEST, **extra}).status, 400)
        image = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.org"}}]}
        self.assertEqual(self.request({**CHAT, "messages": [image]}, COMPLETIONS).status, 400)
        self.assertEqual(self.request(b'{"model":"x","model":"gpt-6-luna","input":"a"}').status, 400)
        self.assertFalse(self.upstream.calls)

    def test_never_returns_upstream_errors_redirects_or_echoed_key(self):
        for status, body in ((307, b"redirect"), (401, KEY.encode()), (200, b'{"error":"private"}'),
                             (200, json.dumps({"output": [KEY]}).encode()), (200, b"not-json"),
                             (200, b'{"choices":[],"Authorization":"private"}'),
                             (200, b'{"message":"private"}')):
            self.upstream.answer = (status, "application/json", [body])
            response = self.request(REQUEST)
            self.assertEqual((response.status, response.read()), (502, b""))
        self.assertEqual(len(self.upstream.calls), 7)

    def test_rejects_bad_first_event_before_streaming(self):
        for frame in (b'data: {"type":"response.failed","response":{"error":"private"}}',
                      b'data: {"type":"response.output_text.delta","delta":"' + KEY.encode() + b'"}',
                      b'data: {"choices":[],"error":{"message":"private"}}',
                      b'data: ' + b'x' * PROVIDER["MAX_EVENT"]):
            self.upstream.answer = (200, "text/event-stream", [frame + b"\n\n"])
            response = self.request({**REQUEST, "stream": True})
            self.assertEqual((response.status, response.read()), (502, b""))

    def test_late_stream_failure_aborts_without_leaking_diagnostics(self):
        good = b'data: {"choices":[]}\n\n'
        bad = b'event: error\ndata: {"error":"private"}\n\n'
        self.upstream.answer = (200, "text/event-stream", [good, bad])
        response = self.request({**CHAT, "stream": True}, COMPLETIONS)
        self.assertEqual(response.read(len(good)), good)
        with self.assertRaises(http.client.IncompleteRead) as error:
            response.read()
        self.assertEqual(error.exception.partial, b"")


if __name__ == "__main__":
    unittest.main()
