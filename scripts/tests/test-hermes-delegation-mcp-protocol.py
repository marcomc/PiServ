#!/usr/bin/env python3
"""Exercise real MCP cancellation against a rendered adapter and a fake Hermes."""

import json
import os
import pathlib
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ADAPTER = pathlib.Path(sys.argv.pop(1)).resolve()


@unittest.skipUnless(sys.platform == "linux", "turn containment requires Linux subreapers")
class ProtocolTests(unittest.TestCase):
    def test_cancel_then_reuse(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            fake = root / "hermes"
            fake.write_text(
                "#!/usr/bin/env python3\n"
                "import os, pathlib, subprocess, sys, time\n"
                "root = pathlib.Path(os.environ['FIXTURE_ROOT'])\n"
                "prompt = sys.argv[sys.argv.index('--query') + 1]\n"
                "if prompt == 'slow':\n"
                " subprocess.Popen([sys.executable, '-c', "
                "\"import pathlib,sys,time; time.sleep(2); pathlib.Path(sys.argv[1]).touch()\", str(root/'late')])\n"
                " (root/'started').touch()\n"
                " time.sleep(20)\n"
                "print('fixture result')\n"
            )
            fake.chmod(0o700)
            launcher = root / "server.py"
            launcher.write_text(
                "import anyio, contextlib, importlib.util, os\n"
                f"spec = importlib.util.spec_from_file_location('adapter', {str(ADAPTER)!r})\n"
                "adapter = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(adapter)\n"
                "adapter.HERMES_COMMAND = (os.environ['FIXTURE_HERMES'],)\n"
                "@contextlib.contextmanager\n"
                "def broker():\n"
                " with open(os.environ['FIXTURE_ROOT'] + '/events', 'a') as f: f.write('start\\n')\n"
                " try: yield None, 'http://127.0.0.1:4189/v1'\n"
                " finally:\n"
                "  with open(os.environ['FIXTURE_ROOT'] + '/events', 'a') as f: f.write('stop\\n')\n"
                "adapter._broker_turn = broker\n"
                "anyio.run(adapter.run_stdio)\n"
            )
            env = dict(os.environ, FIXTURE_ROOT=str(root), FIXTURE_HERMES=str(fake),
                       PYTHONDONTWRITEBYTECODE="1")
            server = subprocess.Popen([sys.executable, str(launcher)], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
            messages = queue.Queue()

            def read_messages():
                for line in server.stdout:
                    try:
                        messages.put(json.loads(line))
                    except ValueError:
                        messages.put({"invalid": True})

            threading.Thread(target=read_messages, daemon=True).start()

            def send(message):
                server.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
                server.stdin.flush()

            def response(request_id):
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    message = messages.get(timeout=max(0.1, deadline - time.monotonic()))
                    if message.get("id") == request_id:
                        return message
                self.fail("MCP response timed out")

            def wait_for(predicate):
                deadline = time.monotonic() + 5
                while not predicate() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(predicate())

            try:
                send({"id": 0, "method": "server/discover"})
                self.assertEqual(response(0)["error"]["code"], -32601)
                send({"id": 1, "method": "initialize", "params": {
                    "protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "fixture", "version": "1"},
                }})
                self.assertIn("result", response(1))
                send({"method": "notifications/initialized"})
                send({"id": 2, "method": "tools/list", "params": {}})
                self.assertEqual(response(2)["result"]["tools"][0]["name"], "delegate_task")
                send({"id": 3, "method": "tools/call",
                      "params": {"name": "delegate_task", "arguments": {"prompt": "slow"}}})
                wait_for(lambda: (root / "started").exists())
                send({"method": "notifications/cancelled", "params": {"requestId": 3}})
                wait_for(lambda: (root / "events").read_text().splitlines() == ["start", "stop"])
                send({"id": 4, "method": "tools/call",
                      "params": {"name": "delegate_task", "arguments": {"prompt": "fast"}}})
                self.assertIn("fixture result", json.dumps(response(4)))
                self.assertEqual((root / "events").read_text().splitlines(),
                                 ["start", "stop", "start", "stop"])
                time.sleep(2.1)
                self.assertFalse((root / "late").exists())
            finally:
                server.stdin.close()
                try:
                    self.assertEqual(server.wait(timeout=5), 0)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
                    self.fail("MCP server did not stop on EOF")
                server.stdout.close()


if __name__ == "__main__":
    unittest.main()
