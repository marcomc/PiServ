#!/usr/bin/env python3
"""Exercise owner-only delegation without a running Hermes installation."""
import asyncio
import contextlib
import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

SOURCE = Path(__file__).resolve().parents[2] / "ansible/playbooks/templates/hermes-delegation-mcp.py.j2"


class ToolError(Exception):
    pass


class Server:
    def __init__(self, *args, **kwargs):
        pass

    def tool(self):
        return lambda fn: fn


def load_adapter():
    modules = {}
    for name in ("mcp", "mcp.server", "mcp.server.mcpserver",
                 "mcp.server.mcpserver.exceptions", "hermes_cli",
                 "hermes_cli.gateway_runtime", "hermes_cli.gateway_client",
                 "hermes_cli.gateway_chat_view"):
        modules[name] = types.ModuleType(name)
    modules["hermes_cli.gateway_runtime"].discover_gateway_endpoint = Mock(
        return_value=types.SimpleNamespace(
            state="ready", endpoint=types.SimpleNamespace(sessions_only=False)))
    modules["hermes_cli.gateway_chat_view"].GatewayChatView = Mock()
    modules["mcp.server.mcpserver"].MCPServer = Server
    modules["mcp.server.mcpserver.exceptions"].ToolError = ToolError
    source = SOURCE.read_text()
    import re
    source = re.sub(r"{{[^}]+}}", lambda m: '"/srv/hermes"' if "to_json" in m[0] else "300", source)
    namespace = {"__name__": "adapter", "__file__": str(SOURCE)}
    with patch.dict(sys.modules, modules):
        exec(compile(source, str(SOURCE), "exec"), namespace)
    return namespace, modules


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_unavailable_never_connects(self):
        ns, modules = load_adapter()
        runtime = modules["hermes_cli.gateway_runtime"]
        connect = modules["hermes_cli.gateway_client"].connect_gateway = Mock()
        for state, endpoint in (("absent", None), ("ready", None),
                                ("draining", types.SimpleNamespace(sessions_only=False)),
                                ("ready", types.SimpleNamespace(sessions_only=True))):
            runtime.discover_gateway_endpoint.return_value = types.SimpleNamespace(
                state=state, endpoint=endpoint)
            with self.subTest(state=state, endpoint=endpoint), patch.dict(sys.modules, modules):
                with self.assertRaisesRegex(ToolError, "no task was submitted"):
                    await ns["gateway_turn"]("test")
                connect.assert_not_called()

    async def test_explicit_endpoint_and_native_policy(self):
        ns, modules = load_adapter()
        endpoint = modules["hermes_cli.gateway_runtime"].discover_gateway_endpoint.return_value.endpoint
        client = types.SimpleNamespace(rpc=AsyncMock(side_effect=[
            {"session_create": {"sources": ["oneshot"]}}, {"stored_session_id": "id"}]))
        @contextlib.asynccontextmanager
        async def connect(**kwargs):
            self.assertEqual(kwargs, {"endpoint": endpoint})
            yield client
        modules["hermes_cli.gateway_client"].connect_gateway = connect
        class View:
            session_id = "id"
            generation = 7
            def __init__(self, client, snapshot, quiet):
                self.finite_admission = "a"
                self.completions = {"a": {"outcome": "completed", "text": "marker"}}
            async def run(self, prompt, oneshot):
                self.assertions = (prompt, oneshot)
                return 0
        modules["hermes_cli.gateway_chat_view"].GatewayChatView = View
        with patch.dict(sys.modules, modules):
            self.assertEqual(await ns["gateway_turn"]("test"), "marker")
        self.assertEqual(client.rpc.await_count, 2)
        self.assertEqual(client.rpc.await_args_list[1].kwargs["source"], "oneshot")
        self.assertNotIn("toolsets", client.rpc.await_args_list[1].kwargs)

    async def test_disconnect_never_reconnects(self):
        ns, modules = load_adapter()
        connect = Mock(side_effect=OSError("owner stopped"))
        modules["hermes_cli.gateway_client"].connect_gateway = connect
        with patch.dict(sys.modules, modules), self.assertRaises(OSError):
            await ns["gateway_turn"]("test")
        connect.assert_called_once()

    async def test_cancellation_interrupts_once(self):
        ns, modules = load_adapter()
        client = types.SimpleNamespace(rpc=AsyncMock(side_effect=[
            {"session_create": {"sources": ["oneshot"]}}, {"stored_session_id": "id"}, {}]))
        @contextlib.asynccontextmanager
        async def connect(**kwargs):
            yield client
        modules["hermes_cli.gateway_client"].connect_gateway = connect
        class View:
            session_id = "id"
            generation = 7
            def __init__(self, *args, **kwargs):
                pass
            async def run(self, *args, **kwargs):
                raise asyncio.CancelledError
        modules["hermes_cli.gateway_chat_view"].GatewayChatView = View
        with patch.dict(sys.modules, modules), self.assertRaises(asyncio.CancelledError):
            await ns["gateway_turn"]("test")
        self.assertEqual(client.rpc.await_args_list[-1].args, ("session.interrupt",))
        self.assertEqual(client.rpc.await_args_list[-1].kwargs,
                         {"session_id": "id", "execution_generation": 7})

    async def test_detached_or_lost_submit_interrupts_without_resubmission(self):
        for behavior in ("detached", "lost_ack"):
            with self.subTest(behavior=behavior):
                ns, modules = load_adapter()
                client = types.SimpleNamespace(rpc=AsyncMock(side_effect=[
                    {"session_create": {"sources": ["oneshot"]}},
                    {"stored_session_id": "id"}, {}]))
                @contextlib.asynccontextmanager
                async def connect(**kwargs):
                    yield client
                modules["hermes_cli.gateway_client"].connect_gateway = connect
                class View:
                    session_id = "id"
                    generation = 3
                    finite_admission = None
                    completions = {}
                    def __init__(self, *args, **kwargs):
                        pass
                    async def run(self, prompt, oneshot):
                        if behavior == "lost_ack":
                            raise OSError("connection lost after submit")
                        return 1
                modules["hermes_cli.gateway_chat_view"].GatewayChatView = View
                with patch.dict(sys.modules, modules):
                    with self.assertRaisesRegex(ToolError, "inspect session id"):
                        await ns["gateway_turn"]("once")
                self.assertEqual([x.args[0] for x in client.rpc.await_args_list],
                                 ["runtime.describe", "session.create", "session.interrupt"])

    async def test_prompt_validation_precedes_worker(self):
        ns, _ = load_adapter()
        for prompt in ("", " " * 3, "a" * 301):
            with self.subTest(prompt=len(prompt)):
                with patch.object(asyncio, "create_subprocess_exec", new_callable=AsyncMock) as spawn:
                    with self.assertRaises(ToolError):
                        await ns["run_turn"](prompt)
                    spawn.assert_not_awaited()

    @unittest.skipUnless(os.environ.get("HERMES_GATEWAY_CHAT_VIEW"),
                         "set HERMES_GATEWAY_CHAT_VIEW to an upstream source file")
    async def test_real_gateway_chat_view_detaches_on_approval_then_interrupts(self):
        ns, modules = load_adapter()
        for name in ("agent", "agent.turn_lineage", "hermes_cli.gateway_mutations",
                     "hermes_cli.program_resume", "hermes_cli.terminal_notify"):
            modules[name] = types.ModuleType(name)
        modules["agent.turn_lineage"].launched_by_hermes_turn = lambda: False
        modules["hermes_cli.gateway_client"].GatewayClientError = type(
            "GatewayClientError", (Exception,), {})
        modules["hermes_cli.gateway_client"].cli_reply_surface = lambda client: {}
        modules["hermes_cli.gateway_mutations"].PreparedMutations = lambda: types.SimpleNamespace(
            retire=lambda _: None)
        modules["hermes_cli.program_resume"].ProgramResumeReporter = lambda _: types.SimpleNamespace()
        modules["hermes_cli.terminal_notify"].write_tty = lambda *args: None

        class Client:
            def __init__(self):
                self.events = asyncio.Queue()
                self.calls = []
            async def rpc(self, method, **kwargs):
                self.calls.append((method, kwargs))
                if method == "runtime.describe":
                    return {"session_create": {"sources": ["oneshot"]}}
                if method == "session.create":
                    return {"stored_session_id": "session_123", "execution_generation": 1}
                if method == "prompt.submit":
                    await self.events.put({"params": {
                        "session_id": "session_123", "type": "approval.request",
                        "execution_generation": 1, "admission_id": "turn_1",
                        "payload": {"prompt_id": "approval_1", "kind": "approval"}}})
                    return {"admission_id": "turn_1"}
                if method == "session.interrupt":
                    return {}
                raise AssertionError(method)

        client = Client()
        @contextlib.asynccontextmanager
        async def connect(**kwargs):
            yield client
        modules["hermes_cli.gateway_client"].connect_gateway = connect
        source = os.environ["HERMES_GATEWAY_CHAT_VIEW"]
        spec = importlib.util.spec_from_file_location("real_gateway_chat_view", source)
        real_view = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(real_view)
            modules["hermes_cli.gateway_chat_view"].GatewayChatView = real_view.GatewayChatView
            with self.assertRaisesRegex(ToolError, "inspect session session_123"):
                await asyncio.wait_for(ns["gateway_turn"]("approve needed"), timeout=3)
        self.assertEqual([method for method, _ in client.calls],
                         ["runtime.describe", "session.create", "prompt.submit", "session.interrupt"])


if __name__ == "__main__":
    unittest.main()
