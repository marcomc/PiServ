#!/usr/bin/env python3
"""Exercise per-turn broker ownership using a rendered supervisor and fake systemd."""

import contextlib
import importlib.util
import json
import os
import pathlib
import socket
import sys
import threading
import types
import unittest
from unittest.mock import patch

SUPERVISOR = sys.argv.pop(1)
os.environ["HERMES_DELEGATION_CONTROL_SOCKET"] = "/unused-test-control"
spec = importlib.util.spec_from_file_location("supervisor", SUPERVISOR)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() == 0, "root Linux socket fixture")
class SupervisorTests(unittest.TestCase):
    def test_turns_stop_synchronously_and_use_distinct_sockets(self):
        sockets = {}
        stopped = []

        class Launcher:
            def __init__(self, path):
                self.path = pathlib.Path(path)
                self.listener = socket.socket(socket.AF_UNIX)
                self.listener.bind(str(self.path))
                self.path.chmod(0o660)

            def poll(self):
                return None

            def terminate(self):
                self.listener.close()

            def wait(self, timeout):
                return 0

        def start(_command, **kwargs):
            if "--property=PrivatePIDs=yes" in _command:
                self.assertEqual(_command[-1], "50")
                launcher = Launcher(_command[-2])
                launcher.path.chmod(0o600)
                return launcher
            env = kwargs["env"]
            sockets[env["HERMES_DELEGATION_BROKER_UNIT"]] = Launcher(
                env["HERMES_DELEGATION_BROKER_SOCKET"]
            )
            return list(sockets.values())[-1]

        def systemctl(command, **_kwargs):
            unit = command[-1]
            if "stop" in command:
                stopped.append(unit)
                return types.SimpleNamespace(returncode=0)
            return types.SimpleNamespace(
                stdout="LoadState=loaded\nActiveState=inactive\nMainPID=0\nControlPID=0\nControlGroup=\n"
            )

        with patch.object(module.pwd, "getpwnam", return_value=types.SimpleNamespace(pw_gid=os.getgid(), pw_uid=os.getuid())), \
             patch.object(module.subprocess, "Popen", side_effect=start), \
             patch.object(module.subprocess, "run", side_effect=systemctl):
            paths = []
            for _ in range(2):
                client, server = socket.socketpair()
                with client, server:
                    worker = threading.Thread(target=module.serve_turn, args=(server,))
                    worker.start()
                    client.sendall(b"start\n")
                    with client.makefile("rb") as response:
                        path = pathlib.Path(json.loads(response.readline())["socket"])
                        paths.append(path)
                        self.assertTrue(path.is_socket())
                        client.sendall(b"stop\n")
                        self.assertEqual(response.readline(), b"ok\n")
                        self.assertFalse(path.parent.exists())
                    worker.join(timeout=5)
                    self.assertFalse(worker.is_alive())
            self.assertNotEqual(*paths)
            self.assertEqual(len(stopped), 4)

    def test_readiness_failure_requires_confirmed_cleanup(self):
        launcher = types.SimpleNamespace(poll=lambda: 1, wait=lambda timeout: 1)
        directories = []

        def stopped(directory, _unit, _launcher):
            directories.append(directory)
            directory.rmdir()

        def unconfirmed(directory, _unit, _launcher):
            directories.append(directory)
            raise RuntimeError("cleanup not confirmed")

        for cleanup, expected in ((stopped, module.BrokerReadinessError), (unconfirmed, RuntimeError)):
            with self.subTest(cleanup=cleanup.__name__), \
                 patch.object(module.subprocess, "Popen", return_value=launcher), \
                 patch.object(module, "stop_broker", side_effect=cleanup):
                with self.assertRaises(expected) as raised:
                    with module.broker(types.SimpleNamespace(pw_gid=os.getgid()), provider=False):
                        self.fail("An unready broker must never yield a socket")
                if cleanup is unconfirmed:
                    self.assertNotIsInstance(raised.exception, module.BrokerReadinessError)
                    directories[-1].rmdir()
        self.assertTrue(all(not path.exists() for path in directories))

    def test_only_ha_readiness_failure_allows_a_provider_only_turn(self):
        for failure, succeeds in (
            (module.BrokerReadinessError("fixture"), True),
            (RuntimeError("cleanup not confirmed"), False),
            (OSError("launcher failed"), False),
        ):
            with self.subTest(failure=type(failure).__name__):
                events = []

                @contextlib.contextmanager
                def start(_account, *, provider):
                    if not provider:
                        events.append("ha-failed")
                        raise failure
                    events.append("provider-start")
                    try:
                        yield "/run/fixture-provider.sock"
                    finally:
                        events.append("provider-stop")

                client, server = socket.socketpair()
                with client, server, patch.object(module, "broker", start), \
                     patch.object(module, "HOME_ASSISTANT", True), \
                     patch.object(module.pwd, "getpwnam", return_value=object()):
                    client.sendall(b"start\nstop\n" if succeeds else b"start\n")
                    if succeeds:
                        module.serve_turn(server)
                        lines = client.recv(256).splitlines()
                        self.assertEqual(json.loads(lines[0]),
                                         {"socket": None, "provider": "/run/fixture-provider.sock"})
                        self.assertEqual(lines[1], b"ok")
                    else:
                        with self.assertRaises(type(failure)):
                            module.serve_turn(server)
                self.assertEqual(events, ["provider-start", "ha-failed", "provider-stop"])

    def test_provider_readiness_failure_remains_fatal(self):
        @contextlib.contextmanager
        def start(_account, *, provider):
            self.assertTrue(provider)
            raise module.BrokerReadinessError("provider unavailable")
            yield  # pragma: no cover

        client, server = socket.socketpair()
        with client, server, patch.object(module, "broker", start), \
             patch.object(module, "HOME_ASSISTANT", True), \
             patch.object(module.pwd, "getpwnam", return_value=object()):
            client.sendall(b"start\n")
            with self.assertRaisesRegex(module.BrokerReadinessError, "provider unavailable"):
                module.serve_turn(server)

    def test_failed_stop_never_acknowledges(self):
        directory = pathlib.Path(__import__("tempfile").mkdtemp(dir="/run"))
        self.addCleanup(directory.rmdir)
        with patch.object(module.subprocess, "run", side_effect=[
            types.SimpleNamespace(returncode=1),
            types.SimpleNamespace(stdout="LoadState=loaded\nActiveState=active\n"),
        ]), self.assertRaisesRegex(RuntimeError, "not confirmed"):
            module.stop_broker(directory, "fixture", None)
        self.assertTrue(directory.exists())

    def test_populated_process_is_not_confirmed_stopped(self):
        directory = pathlib.Path(__import__("tempfile").mkdtemp(dir="/run"))
        self.addCleanup(directory.rmdir)
        with patch.object(module.subprocess, "run", side_effect=[
            types.SimpleNamespace(returncode=0),
            types.SimpleNamespace(stdout="LoadState=loaded\nActiveState=failed\nMainPID=123\nControlPID=0\n"),
        ]), self.assertRaisesRegex(RuntimeError, "processes remain"):
            module.stop_broker(directory, "fixture", None)


if __name__ == "__main__":
    unittest.main()
