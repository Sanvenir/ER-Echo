"""Transport failures, private diagnostics and owner handoff on loopback."""
import asyncio
from copy import deepcopy
import io
import unittest
from unittest.mock import AsyncMock, Mock, patch

from agent.stdio import Session, SessionLost
from bridge.agent_contract import error
from test_bridge_traces import DATA, DLL, FIELD, MOVE, host, running, until


class SessionDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def test_fifo_failures_preserve_write_uncertainty_and_never_replay(self):
        session = Session()
        session.child = Mock()
        for exc, stage in ((TimeoutError(), "tool_timeout"), (EOFError(), "tool_eof"),
                           (OSError("private path"), "tool_io")):
            for call in (FIELD, MOVE):
                with self.subTest(stage=stage, tool=call["tool"]), \
                        patch("agent.stdio._exchange", side_effect=exc) as exchange:
                    with self.assertRaises(SessionLost) as caught:
                        await session(call["tool"], **call["arguments"])
                    fault = caught.exception
                    expected = "disconnected" if call is FIELD else "disconnected: unknown_result"
                    self.assertEqual(str(fault), expected)
                    self.assertEqual((fault.stage, fault.tool), (stage, call["tool"]))
                    self.assertIsInstance(fault.elapsed_ms, int)
                    self.assertGreaterEqual(fault.elapsed_ms, 0)
                    self.assertEqual(set(vars(fault)), {"stage", "tool", "elapsed_ms"})
                    exchange.assert_awaited_once()

    async def test_wire_errors_preserve_contract_and_clear_old_diagnostics(self):
        session = Session()
        session.child = Mock()
        with patch("agent.stdio._exchange", side_effect=[
                error("disconnected"), error("unknown_result"), {}, error("unavailable")]):
            for call, code in ((FIELD, "disconnected"), (MOVE, "unknown_result")):
                self.assertEqual(await session(call["tool"], **call["arguments"]), error(code))
                self.assertEqual(session.last_fault.stage, "tool_reply")
                self.assertEqual(session.last_fault.tool, call["tool"])
            with self.assertRaises(ValueError):
                await session("get_battlefield")
            self.assertEqual(session.last_fault.stage, "tool_invalid")
            self.assertEqual(await session("get_battlefield"), error("unavailable"))
            self.assertIsNone(session.last_fault)


class GameDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def test_unverified_traffic_and_shutdown_are_quiet(self):
        async with running() as (server, _):
            server.on_fault = Mock()
            reader, writer = await asyncio.open_connection("127.0.0.1", server.game_port)
            writer.close()
            await writer.wait_closed()
            await until(lambda: not server.connections)
            dll = DLL()
            await dll.connect(server.game_port)
            await server.close()
            await dll.close()
            server.on_fault.assert_not_called()

    async def test_disconnect_once_per_game_and_ignore_diagnostic_sink_failure(self):
        async with running() as (server, _):
            server.on_fault = Mock(side_effect=OSError("private path"))
            dll = DLL()
            await dll.connect(server.game_port)
            await dll.close()
            await until(lambda: not server.connections)
            server.on_fault.assert_called_once_with("game_eof")
            server.on_fault.reset_mock()
            await dll.connect(server.game_port, "b"*32)
            with patch("sys.stderr", io.StringIO()):
                dll.writer.write(b'{"private":"do not log"}\n')
                await until(lambda: not server.connections)
            await dll.close()
            server.on_fault.assert_called_once_with("game_invalid")

    async def test_heartbeat_failure_is_not_double_counted_as_eof(self):
        async with running() as (server, _):
            server.on_fault = Mock()
            dll = DLL()
            await dll.connect(server.game_port)
            with patch.object(server.bridge.writer, "drain", AsyncMock(side_effect=TimeoutError())):
                await until(lambda: not server.connections)
            await dll.close()
            server.on_fault.assert_called_once_with("game_heartbeat")

    async def test_overlap_never_promotes_a_second_cli_without_fresh_attach(self):
        async with running() as (server, folder):
            dll = DLL()
            await dll.connect(server.game_port)
            try:
                async with host(folder) as old, host(folder) as other:
                    # Either process may complete authentication first.
                    await dll.expect_lease(True)
                    await server.bridge.send(dll, DATA["frames"]["low"])
                    if not (await old.call(FIELD))["data"]["grants"]:
                        old, other = other, old
                    self.assertTrue((await old.call(FIELD))["data"]["grants"])
                    self.assertEqual((await other.call(FIELD))["data"]["grants"], [])
                    old.process.stdin.close()
                    await dll.expect_lease(False)
                    self.assertEqual((await other.call(FIELD))["data"]["grants"], [])
                    self.assertIsNone(server.bridge.owner)
                async with host(folder) as fresh:
                    await dll.expect_lease(True)
                    self.assertEqual((await fresh.call(FIELD))["data"]["grants"], [])
                    update = deepcopy(DATA["frames"]["low"])
                    update["frame"]["context"]["snapshot_seq"] += 1
                    await server.bridge.send(dll, update)
                    self.assertTrue((await fresh.call(FIELD))["data"]["grants"])
                self.assertTrue(dll.business.empty())
            finally:
                await dll.close()
