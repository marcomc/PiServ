#!/usr/bin/env python3
"""Exercise the rendered Hermes delegation MCP adapter without MCP packages."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import sys
import tempfile
import textwrap
import threading
import time
import types
import unittest
from pathlib import Path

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
                print(json.dumps(sys.argv[1:]))
                """
            ),
            encoding="utf-8",
        )
        cls.fake_hermes.chmod(0o755)
        cls.adapter = load_adapter(Path(ADAPTER_PATH))
        cls.adapter._broker_turn = lambda: contextlib.nullcontext(None)
        cls.adapter.HERMES_BINARY = str(cls.fake_hermes)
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
        arguments = json.loads(self.adapter._run_hermes(prompt))
        self.assertEqual(
            self.adapter.TOOLSETS,
            "delegation,file,memory,session_search,skills,terminal,todo,"
            "home-assistant-assist",
        )
        self.assertEqual(
            arguments,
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
        self.assertFalse(self.side_effect_path.exists())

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
                yield None
            finally:
                cleaned.set()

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
            self.adapter._broker_turn = lambda: contextlib.nullcontext(None)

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
        self.adapter._delegation_lock.acquire()
        try:
            with self.assertRaisesRegex(ToolError, "already processing"):
                self.adapter._run_hermes("busy")
        finally:
            self.adapter._delegation_lock.release()

    def test_stdio_uses_the_supported_native_mcp_transport(self) -> None:
        asyncio.run(self.adapter.run_stdio())
        self.assertEqual(self.adapter.mcp.stdio_runs, 1)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} RENDERED_ADAPTER")
    ADAPTER_PATH = sys.argv[1]
    unittest.main(argv=[sys.argv[0]], verbosity=2)
