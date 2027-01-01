#!/usr/bin/env python3
"""Exercise the real MCP stdio transport with an isolated fake Gateway owner."""
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest

SOURCE = Path(__file__).resolve().parents[2] / "ansible/playbooks/templates/hermes-delegation-mcp.py.j2"
SDK_PYTHON = os.environ.get("HERMES_TEST_PYTHON")


@unittest.skipUnless(SDK_PYTHON, "set HERMES_TEST_PYTHON to a Python with the Hermes MCP SDK")
class StdioTests(unittest.TestCase):
    def test_cancel_interrupt_and_reconnect(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subprocess.run([SDK_PYTHON, "-m", "venv", str(root / "venv")], check=True)
            python = root / "venv/bin/python"
            sdk_site = subprocess.check_output(
                [SDK_PYTHON, "-I", "-c",
                 "import mcp,pathlib; print(pathlib.Path(mcp.__file__).parent.parent)"],
                text=True).strip()
            site = Path(subprocess.check_output(
                [str(python), "-I", "-c",
                 "import sysconfig; print(sysconfig.get_paths()['purelib'])"], text=True).strip())
            (site / "fixture-sdk.pth").write_text(sdk_site + "\n")
            package = site / "hermes_cli"
            package.mkdir()
            (package / "__init__.py").write_text("")
            (package / "gateway_runtime.py").write_text(
                "import pathlib\n"
                "from types import SimpleNamespace\n"
                "def discover_gateway_endpoint(home):\n"
                " absent = (pathlib.Path(home) / 'unavailable').exists()\n"
                " owner = SimpleNamespace(sessions_only=False, name='owner')\n"
                " return SimpleNamespace(state='ready',endpoint=None if absent else owner)\n")
            (package / "gateway_client.py").write_text(
                "import contextlib,os,pathlib\n"
                "class Client:\n"
                " async def rpc(self,method,**kwargs):\n"
                "  root=pathlib.Path(os.environ['HERMES_HOME'])\n"
                "  with (root/'events').open('a') as f: f.write(method+'\\n')\n"
                "  if method=='runtime.describe': return {'session_create':{'sources':['oneshot']}}\n"
                "  if method=='session.create': return {'stored_session_id':'fixture_session'}\n"
                "  return {}\n"
                "@contextlib.asynccontextmanager\n"
                "async def connect_gateway(endpoint):\n"
                " assert endpoint.name=='owner'\n"
                " if (pathlib.Path(os.environ['HERMES_HOME'])/'stopped').exists():\n"
                "  raise FileNotFoundError('private control socket detail')\n"
                " yield Client()\n")
            (package / "gateway_chat_view.py").write_text(
                "import asyncio,os,pathlib,sys\n"
                "class GatewayChatView:\n"
                " def __init__(self,client,snapshot,quiet):\n"
                "  self.session_id=snapshot['stored_session_id']; self.generation=1\n"
                "  self.finite_admission='turn'; self.completions={}\n"
                " async def run(self,prompt,oneshot):\n"
                "  root=pathlib.Path(os.environ['HERMES_HOME'])\n"
                "  with (root/'events').open('a') as f: f.write('submit:'+prompt+'\\n')\n"
                "  if prompt == 'detached':\n"
                "   print('private approval diagnostic', file=sys.stderr)\n"
                "   return 3\n"
                "  if prompt in ('slow','timeout','disconnect'):\n"
                "   (root/'started').touch(); await asyncio.sleep(30)\n"
                "  self.completions={'turn':{'outcome':'completed','text':'fixture response'}}\n"
                "  return 0\n")
            values = {
                "piserv_hermes_delegation_mcp_timeout_seconds": "2",
                "piserv_hermes_delegation_mcp_terminate_grace_seconds": "2",
                "piserv_hermes_delegation_mcp_max_prompt_bytes": "1024",
                "piserv_hermes_delegation_mcp_max_output_bytes": "4096",
                "hermes_agent_home": json.dumps(str(root)),
                "hermes_agent_install_dir": json.dumps(str(root)),
            }
            source = SOURCE.read_text()
            source = re.sub(r"{{\s*(\w+).*?}}", lambda match: values[match.group(1)], source)
            adapter = root / "adapter.py"
            adapter.write_text(source)
            server = subprocess.Popen([str(python), "-I", "-B", str(adapter)],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE)
            replies = queue.Queue()
            def reader():
                for line in server.stdout:
                    try:
                        replies.put(json.loads(line))
                    except ValueError:
                        replies.put({"invalid": line.decode(errors="replace")})
            threading.Thread(target=reader, daemon=True).start()
            def send(payload):
                server.stdin.write(json.dumps({"jsonrpc": "2.0", **payload}).encode() + b"\n")
                server.stdin.flush()
            def response(request_id):
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    result = replies.get(timeout=max(0.1, deadline - time.monotonic()))
                    self.assertNotIn("invalid", result)
                    if result.get("id") == request_id:
                        return result
                self.fail("MCP response timed out")
            try:
                send({"id": 1, "method": "initialize", "params": {
                    "protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "fixture", "version": "1"}}})
                self.assertIn("result", response(1))
                send({"method": "notifications/initialized"})
                send({"id": 2, "method": "tools/list", "params": {}})
                self.assertEqual([x["name"] for x in response(2)["result"]["tools"]],
                                 ["delegate_task"])
                send({"id": 3, "method": "tools/call", "params": {
                    "name": "delegate_task", "arguments": {"prompt": "slow"}}})
                deadline = time.monotonic() + 10
                while not (root / "started").exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue((root / "started").exists())
                send({"method": "notifications/cancelled", "params": {"requestId": 3}})
                deadline = time.monotonic() + 10
                while "session.interrupt" not in (root / "events").read_text() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertIn("session.interrupt", (root / "events").read_text())
                send({"id": 4, "method": "tools/call", "params": {
                    "name": "delegate_task", "arguments": {"prompt": "fast"}}})
                self.assertIn("fixture response", json.dumps(response(4)))
                events = (root / "events").read_text().splitlines()
                self.assertEqual(events.count("submit:slow"), 1)
                self.assertEqual(events.count("submit:fast"), 1)
                self.assertEqual(events.count("session.interrupt"), 1)
                # A timed-out request retains the generated session ID and is
                # interrupted without replaying the submitted prompt.
                send({"id": 5, "method": "tools/call", "params": {
                    "name": "delegate_task", "arguments": {"prompt": "timeout"}}})
                timed_out = response(5)
                self.assertIn("inspect session fixture_session", json.dumps(timed_out))
                events = (root / "events").read_text().splitlines()
                self.assertEqual(events.count("submit:timeout"), 1)
                self.assertEqual(events.count("session.interrupt"), 2)

                (root / "started").unlink()
                send({"id": 6, "method": "tools/call", "params": {
                    "name": "delegate_task", "arguments": {"prompt": "disconnect"}}})
                deadline = time.monotonic() + 10
                while not (root / "started").exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue((root / "started").exists())
                server.stdin.close()
                server.wait(timeout=8)
                events = (root / "events").read_text().splitlines()
                self.assertEqual(events.count("submit:disconnect"), 1)
                self.assertEqual(events.count("session.interrupt"), 3)
                server.stdout.close()
                server.stderr.close()

                # Reconnect with a new MCP process and issue a new request.
                server = subprocess.Popen([str(python), "-I", "-B", str(adapter)],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE)
                threading.Thread(target=reader, daemon=True).start()
                send({"id": 7, "method": "initialize", "params": {
                    "protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "fixture", "version": "1"}}})
                self.assertIn("result", response(7))
                send({"method": "notifications/initialized"})
                send({"id": 8, "method": "tools/call", "params": {
                    "name": "delegate_task", "arguments": {"prompt": "reconnect"}}})
                self.assertIn("fixture response", json.dumps(response(8)))
                events = (root / "events").read_text().splitlines()
                self.assertEqual(events.count("submit:reconnect"), 1)

                # GatewayChatView writes a diagnostic to stderr before it
                # detaches. The caller still needs the ID to avoid a replay.
                send({"id": 9, "method": "tools/call", "params": {
                    "name": "delegate_task", "arguments": {"prompt": "detached"}}})
                detached = response(9)["result"]
                self.assertTrue(detached["isError"])
                self.assertIn("inspect session fixture_session", json.dumps(detached))
                self.assertNotIn("private approval diagnostic", json.dumps(detached))
                events = (root / "events").read_text().splitlines()
                self.assertEqual(events.count("submit:detached"), 1)
                self.assertEqual(events.count("session.interrupt"), 4)

                (root / "unavailable").touch()
                send({"id": 10, "method": "tools/call", "params": {
                    "name": "delegate_task", "arguments": {"prompt": "unavailable"}}})
                unavailable = response(10)["result"]
                self.assertTrue(unavailable["isError"])
                self.assertIn("no task was submitted", json.dumps(unavailable))
                self.assertEqual(events, (root / "events").read_text().splitlines())

                (root / "unavailable").unlink()
                (root / "stopped").touch()
                send({"id": 11, "method": "tools/call", "params": {
                    "name": "delegate_task", "arguments": {"prompt": "owner stopped"}}})
                stopped = response(11)["result"]
                self.assertTrue(stopped["isError"])
                self.assertIn("no task was submitted", json.dumps(stopped))
                self.assertNotIn("private control socket", json.dumps(stopped))
                self.assertEqual(events, (root / "events").read_text().splitlines())
            finally:
                if not server.stdin.closed:
                    server.stdin.close()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
                server.stdout.close()
                server.stderr.close()


if __name__ == "__main__":
    unittest.main()
