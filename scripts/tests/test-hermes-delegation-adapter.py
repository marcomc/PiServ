#!/usr/bin/env python3
"""Exercise the rendered Hermes delegation MCP adapter without MCP packages."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import textwrap
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ADAPTER_PATH = ""


class ToolError(Exception):
    """Test replacement for the MCP SDK ToolError."""


class MCPServer:
    """Minimal decorator-compatible MCPServer replacement."""

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self.stdio_runs = 0

    def tool(self):
        return lambda function: function

    async def run_stdio_async(self) -> None:
        self.stdio_runs += 1


def load_adapter(adapter_path: Path):
    """Import a rendered adapter with only its MCP imports stubbed."""
    for module_name in tuple(sys.modules):
        if module_name == "mcp" or module_name.startswith("mcp."):
            del sys.modules[module_name]
    mcp_module = types.ModuleType("mcp")
    server_module = types.ModuleType("mcp.server")
    server_module.__path__ = []
    api_module = types.ModuleType("mcp.server.mcpserver")
    exceptions_module = types.ModuleType("mcp.server.mcpserver.exceptions")
    api_module.MCPServer = MCPServer
    exceptions_module.ToolError = ToolError
    sys.modules.update(
        {
            "mcp": mcp_module,
            "mcp.server": server_module,
            "mcp.server.mcpserver": api_module,
            "mcp.server.mcpserver.exceptions": exceptions_module,
        }
    )
    spec = importlib.util.spec_from_file_location(
        "rendered_hermes_delegation_adapter", adapter_path
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load adapter: {adapter_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(
    sys.platform == "linux", "turn containment requires Linux subreapers"
)
class AdapterTests(unittest.TestCase):
    """Verify invocation safety and every bounded failure mode."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary_directory = tempfile.TemporaryDirectory()
        temporary_path = Path(cls.temporary_directory.name)
        cls.side_effect_path = temporary_path / "shell-interpolation-must-not-run"
        cls.fake_hermes = temporary_path / "fake-hermes"
        cls.fake_hermes.write_text(
            textwrap.dedent(
                """\
                #!/usr/bin/env python3
                import json
                import os
                import pathlib
                import subprocess
                import sys
                import time

                prompt = sys.argv[sys.argv.index("--query") + 1]
                if prompt == "fail":
                    print("credential=must-not-be-returned", file=sys.stderr)
                    raise SystemExit(7)
                if prompt in {"sleep-with-child", "sleep-with-detached"}:
                    marker = pathlib.Path(sys.argv[0]).with_name(
                        "timed-out-child-marker"
                    )
                    subprocess.Popen(
                        [
                            sys.executable,
                            "-c",
                            (
                                "import pathlib, signal, sys, time; "
                                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                                "time.sleep(1); "
                                "pathlib.Path(sys.argv[1]).touch()"
                            ),
                            str(marker),
                        ],
                        start_new_session=prompt == "sleep-with-detached",
                    )
                    time.sleep(5)
                if prompt in {"success-with-child", "success-with-detached"}:
                    marker = pathlib.Path(sys.argv[0]).with_name("successful-child-marker")
                    subprocess.Popen(
                        [sys.executable, "-c", (
                            "import pathlib, signal, sys, time; "
                            "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                            "time.sleep(1); pathlib.Path(sys.argv[1]).touch()"
                        ), str(marker)],
                        start_new_session=prompt == "success-with-detached",
                    )
                    time.sleep(0.1)
                if prompt == "flood":
                    print("x" * 100000)
                    raise SystemExit(0)
                print(json.dumps({
                    "arguments": sys.argv[1:],
                    "provider_key": os.environ.get("OPENAI_API_KEY"),
                    "provider_url": os.environ.get("OPENAI_BASE_URL"),
                    "gateway_url": os.environ.get("HERMES_TUI_GATEWAY_URL"),
                    "ha_socket": os.environ.get("HERMES_DELEGATION_BROKER_SOCKET"),
                    "hermes_home": os.environ.get("HERMES_HOME"),
                    "managed_dir": os.environ.get("HERMES_MANAGED_DIR"),
                }))
                """
            ),
            encoding="utf-8",
        )
        cls.fake_hermes.chmod(0o755)
        cls.adapter = load_adapter(Path(ADAPTER_PATH))
        cls.delegation_home = temporary_path / "delegation-home"
        cls.delegation_home.mkdir(mode=0o700)
        cls.adapter.DELEGATION_HOME = str(cls.delegation_home.resolve())
        for name, content in cls.adapter.PROFILE_CONTROL_FILES.items():
            path = cls.delegation_home / name
            path.write_bytes(content)
            path.chmod(0o600)
        cls.adapter.DELEGATION_MANAGED_DIR = str(temporary_path / "managed")
        cls.real_broker_turn = staticmethod(cls.adapter._broker_turn)
        cls.adapter._broker_turn = lambda: contextlib.nullcontext(("/run/fixture/broker.sock", "http://127.0.0.1:4189/v1"))
        cls.adapter.HERMES_COMMAND = (str(cls.fake_hermes),)
        cls.adapter.MAX_PROMPT_BYTES = 4096
        cls.adapter.MAX_OUTPUT_BYTES = 1024
        cls.adapter.TIMEOUT_SECONDS = 2.0
        cls.adapter.TERMINATE_GRACE_SECONDS = 0.1
        cls.adapter.POLL_SECONDS = 0.01

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temporary_directory.cleanup()

    def test_prompt_is_one_literal_argv_value(self) -> None:
        prompt = f"literal $(touch {self.side_effect_path}) ; $HOME"
        with patch.dict(
            os.environ,
            {"HERMES_TUI_GATEWAY_URL": "ws://ordinary-gateway.invalid"},
        ):
            invocation = json.loads(self.adapter._run_hermes(prompt))
        self.assertEqual(
            self.adapter.TOOLSETS,
            "delegation,file,memory,session_search,skills,terminal,todo,"
            "home-assistant-assist",
        )
        self.assertEqual(
            invocation["arguments"],
            [
                "chat",
                "--query",
                prompt,
                "--quiet",
                "--yolo",
                "--source",
                "tool",
                "--max-turns",
                str(self.adapter.MAX_TURNS),
                "--toolsets",
                self.adapter.TOOLSETS,
            ],
        )
        self.assertEqual(invocation["hermes_home"], str(self.delegation_home))
        self.assertEqual(
            invocation["managed_dir"], self.adapter.DELEGATION_MANAGED_DIR
        )
        self.assertEqual(invocation["provider_key"], "delegated-local")
        self.assertEqual(invocation["provider_url"], "http://127.0.0.1:4189/v1")
        self.assertIsNone(invocation["gateway_url"])
        self.assertFalse(self.side_effect_path.exists())

    def test_unavailable_ha_removes_capability_and_reports_it(self) -> None:
        with (
            patch.object(self.adapter, "_broker_turn", return_value=contextlib.nullcontext(
                (None, "http://127.0.0.1:4189/v1")
            )),
            patch.dict(os.environ, {"HERMES_DELEGATION_BROKER_SOCKET": "/run/stale/broker.sock"}),
        ):
            output = self.adapter._run_hermes("fixture")
        result, notice = output.split("\n\n", 1)
        invocation = json.loads(result)
        toolsets = invocation["arguments"][invocation["arguments"].index("--toolsets") + 1].split(",")
        self.assertTrue(set(self.adapter.HA_TOOLSETS).isdisjoint(toolsets))
        self.assertEqual(invocation["ha_socket"], "")
        self.assertEqual(notice, "Home Assistant delegation was unavailable for this turn.")
        self.assertNotIn("/run/stale", output)

    def test_broker_control_requires_provider_and_confirmed_cleanup(self) -> None:
        for reply, expected_error in (
            (b'{"socket":null,"provider":"/run/provider.sock"}\nok\n', None),
            (b'{"socket":null,"provider":null}\nok\n', "could not start"),
            (b'{"socket":null,"provider":"/run/provider.sock"}\nfailed\n', "cleanup"),
        ):
            with self.subTest(expected_error=expected_error):
                control = MagicMock()
                control.__enter__.return_value = control
                control.makefile.return_value = io.BytesIO(reply)
                info = types.SimpleNamespace(st_mode=stat.S_IFSOCK, st_uid=0)
                with (
                    patch.dict(os.environ, {"HERMES_DELEGATION_CONTROL_SOCKET": "/run/fixture.sock"}),
                    patch.object(self.adapter.os, "lstat", return_value=info),
                    patch.object(self.adapter.os.path, "realpath", side_effect=lambda path: path),
                    patch.object(self.adapter.socket, "socket", return_value=control),
                    patch.object(self.adapter, "_provider_relay",
                                 return_value=contextlib.nullcontext("http://127.0.0.1:4189/v1")),
                ):
                    if expected_error:
                        with self.assertRaisesRegex(ToolError, expected_error):
                            with self.real_broker_turn():
                                pass
                    else:
                        with self.real_broker_turn() as endpoints:
                            self.assertIsNone(endpoints[0])
                self.assertEqual([call.args[0] for call in control.sendall.call_args_list],
                                 [b"start\n", b"stop\n"])

    def test_profile_controls_are_fixed(self) -> None:
        self.assertEqual(
            self.adapter.PROFILE_CONTROL_FILES,
            {
                "config.yaml": b"gateway:\n  standalone: true\n",
                "profile.yaml": b"visible: false\n",
            },
        )

    def test_empty_prompt_is_rejected(self) -> None:
        with self.assertRaisesRegex(ToolError, "non-empty"):
            self.adapter._run_hermes("  ")

    def test_oversized_prompt_is_rejected(self) -> None:
        with self.assertRaisesRegex(ToolError, "byte limit"):
            self.adapter._run_hermes("x" * 4097)

    def test_multibyte_oversized_prompt_is_rejected(self) -> None:
        with self.assertRaisesRegex(ToolError, "byte limit"):
            self.adapter._run_hermes("€" * 1366)

    def test_nonzero_exit_is_generic_and_redacted(self) -> None:
        with self.assertRaises(ToolError) as raised:
            self.adapter._run_hermes("fail")
        self.assertIn("exit status 7", str(raised.exception))
        self.assertNotIn("credential", str(raised.exception))

    def test_timeout_terminates_the_process_group(self) -> None:
        original_timeout = self.adapter.TIMEOUT_SECONDS
        self.adapter.TIMEOUT_SECONDS = 0.2
        try:
            with self.assertRaisesRegex(ToolError, "second limit"):
                self.adapter._run_hermes("sleep-with-child")
            child_marker = self.fake_hermes.with_name("timed-out-child-marker")
            time.sleep(1.1)
            self.assertFalse(child_marker.exists())
        finally:
            self.adapter.TIMEOUT_SECONDS = original_timeout

    def test_cancellation_stops_descendants_and_waits_for_broker(self) -> None:
        cancelled = threading.Event()
        cleaned = threading.Event()

        @contextlib.contextmanager
        def broker_turn():
            try:
                yield None, "http://127.0.0.1:4189/v1"
            finally:
                cleaned.set()

        previous_broker_turn = self.adapter._broker_turn
        self.adapter._broker_turn = broker_turn
        timer = threading.Timer(0.2, cancelled.set)
        timer.start()
        try:
            with self.assertRaisesRegex(ToolError, "cancelled"):
                self.adapter._run_hermes("sleep-with-child", cancelled)
            self.assertTrue(cleaned.is_set())
            time.sleep(1.1)
            self.assertFalse(
                self.fake_hermes.with_name("timed-out-child-marker").exists()
            )
        finally:
            timer.cancel()
            self.adapter._broker_turn = previous_broker_turn

    def test_output_limit_terminates_the_process_group(self) -> None:
        with self.assertRaisesRegex(ToolError, "output limit"):
            self.adapter._run_hermes("flood")

    def test_success_terminates_background_descendant(self) -> None:
        marker = self.fake_hermes.with_name("successful-child-marker")
        self.adapter._run_hermes("success-with-child")
        time.sleep(1.1)
        self.assertFalse(marker.exists())

    def test_detached_descendants_stop_on_success_timeout_and_cancellation(
        self,
    ) -> None:
        marker = self.fake_hermes.with_name("successful-child-marker")
        self.adapter._run_hermes("success-with-detached")
        time.sleep(1.1)
        self.assertFalse(marker.exists())
        original_timeout = self.adapter.TIMEOUT_SECONDS
        self.adapter.TIMEOUT_SECONDS = 0.2
        try:
            with self.assertRaisesRegex(ToolError, "second limit"):
                self.adapter._run_hermes("sleep-with-detached")
            cancelled = threading.Event()
            timer = threading.Timer(0.1, cancelled.set)
            timer.start()
            try:
                with self.assertRaisesRegex(ToolError, "cancelled"):
                    self.adapter._run_hermes("sleep-with-detached", cancelled)
            finally:
                timer.cancel()
            time.sleep(1.1)
            self.assertFalse(
                self.fake_hermes.with_name("timed-out-child-marker").exists()
            )
        finally:
            self.adapter.TIMEOUT_SECONDS = original_timeout

    def test_concurrent_turn_is_rejected(self) -> None:
        lock_path = self.delegation_home / ".piserv-turn.lock"
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with self.assertRaisesRegex(ToolError, "already processing"):
                self.adapter._run_hermes("busy")
        finally:
            os.close(lock_fd)

    def test_gateway_lock_cannot_alias_another_home(self) -> None:
        gateway_lock = self.delegation_home / "gateway.lock"
        gateway_lock.symlink_to(self.delegation_home.parent / "ordinary-gateway.lock")
        try:
            with self.assertRaisesRegex(ToolError, "gateway state"):
                self.adapter._run_hermes("busy")
        finally:
            gateway_lock.unlink()

    def test_local_profile_settings_are_rejected(self) -> None:
        for name in (".env", "auth.json"):
            path = self.delegation_home / name
            path.write_text("unmanaged")
            try:
                with self.assertRaisesRegex(ToolError, "unmanaged settings"):
                    self.adapter._run_hermes("busy")
            finally:
                path.unlink()

    def test_only_ephemeral_relay_metadata_is_discarded(self):
        path = self.delegation_home / "auth.json"
        row = {
            "id": "abc123", "priority": 0, "request_count": 5,
            "source": "env:OPENAI_API_KEY", "auth_type": "api_key", "label": "OPENAI_API_KEY",
            "base_url": "http://127.0.0.1:38001/v1", "last_error_message": None,
            "secret_fingerprint": "sha256:" + hashlib.sha256(b"delegated-local").hexdigest()[:16],
        }

        def save(item):
            path.write_text(json.dumps({
                "version": 1, "updated_at": "2026-12-29T17:04:51.785309+00:00", "providers": {},
                "credential_pool": {"openai-api": [item]},
            }))
            path.chmod(0o600)
        try:
            save(row)
            with self.adapter._delegation_home_turn():
                self.assertFalse(path.exists())
                save(row)
            self.assertFalse(path.exists())
            for override in ({"api_key": "unexpected"}, {"base_url": "https://example.org"},
                             {"secret_fingerprint": "different"}, {"source": "other"},
                             {"last_error_message": "unexpected"}, {"id": "unknown"}, {"priority": False}):
                save({**row, **override})
                original = path.read_bytes()
                with self.assertRaisesRegex(ToolError, "unmanaged settings"), self.adapter._delegation_home_turn():
                    self.fail("unexpected cache accepted")
                self.assertEqual(path.read_bytes(), original)
        finally:
            path.unlink(missing_ok=True)

    def test_profile_controls_must_match(self) -> None:
        path = self.delegation_home / "config.yaml"
        expected = path.read_bytes()
        path.write_text("unmanaged")
        try:
            with self.assertRaisesRegex(ToolError, "profile controls"):
                self.adapter._run_hermes("busy")
        finally:
            path.write_bytes(expected)
            path.chmod(0o600)

    def test_profile_control_fifo_is_rejected_without_blocking(self) -> None:
        path = self.delegation_home / "config.yaml"
        expected = path.read_bytes()
        path.unlink()
        os.mkfifo(path, 0o600)
        try:
            with self.assertRaisesRegex(ToolError, "profile controls"):
                self.adapter._run_hermes("busy")
        finally:
            path.unlink()
            path.write_bytes(expected)
            path.chmod(0o600)

    def test_existing_read_only_profiles_parent_mode_is_preserved(self) -> None:
        profile_root = self.delegation_home.parent
        original_mode = stat.S_IMODE(profile_root.stat().st_mode)
        profile_root.chmod(0o755)
        try:
            invocation = json.loads(self.adapter._run_hermes("busy"))
            self.assertEqual(invocation["hermes_home"], str(self.delegation_home.resolve()))
            self.assertEqual(stat.S_IMODE(profile_root.stat().st_mode), 0o755)
        finally:
            profile_root.chmod(original_mode)

    def test_stdio_uses_the_supported_native_mcp_transport(self) -> None:
        asyncio.run(self.adapter.run_stdio())
        self.assertEqual(self.adapter.mcp.stdio_runs, 1)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} RENDERED_ADAPTER")
    ADAPTER_PATH = sys.argv[1]
    unittest.main(argv=[sys.argv[0]], verbosity=2)
