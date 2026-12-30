"""Exercise blocked game, diagnostic and stdio writers separately."""
import asyncio
import threading
import unittest
from unittest.mock import patch

from bridge.agent_contract import error, line
from bridge.agent_server import _SendTiming
from test_bridge_m3 import action
from test_bridge_m4_load import SLOTS, full_frame
from test_bridge_traces import DLL, FIELD, host, running, until


class Pressure(unittest.IsolatedAsyncioTestCase):
    async def test_full_stdin_queue_behind_poll_releases_control(self):
        async with running(slots=SLOTS) as (server, folder), host(folder) as client:
            dll = DLL()
            await dll.connect(server.game_port, contract="1.2")
            await dll.expect_lease(True)
            try:
                msg = full_frame()
                await server.bridge.send(dll, msg)
                frame = msg["frame"]
                wait = dict(tool="wait_events", arguments=dict(session_id=dll.session,
                            world_id="W1", after=frame["cursor"], timeout_ms=30000))
                # The clock is frozen so snapshot expiry cannot revoke the lease for us.
                backlog = [action("gesture", f"pending{i}", frame, gesture_id=22)
                           for i in range(36)]
                await client.write(line(wait) + b"".join(map(line, backlog)))
                async with asyncio.timeout(8):
                    while (await dll.next_lease())["active"]:
                        pass
                for _ in range(1 + len(backlog)):
                    self.assertEqual(await client.read(), error("disconnected"))
                self.assertTrue(dll.business.empty())
            finally:
                await dll.close()

    async def test_unread_stdout_releases_lease_and_never_sends_backlog(self):
        for mode in ("session", "mcp"):
            with self.subTest(mode=mode):
                async with running(mode, SLOTS) as (server, folder), host(folder, mode) as client:
                    dll = DLL()
                    await dll.connect(server.game_port, contract="1.2")
                    await dll.expect_lease(True)
                    try:
                        message = full_frame()
                        await server.bridge.send(dll, message)
                        action_call = action("gesture", "queued", message["frame"], gesture_id=22)
                        calls = [FIELD] * 24 + [action_call]
                        if mode == "mcp":
                            calls = [dict(jsonrpc="2.0", method="tools/call", id=i+10,
                                          params=dict(name=c["tool"], arguments=c["arguments"]))
                                     for i, c in enumerate(calls)]
                        # Exceed the parent's stdout pipe high water mark while staying
                        # below the client's 32-item stdin queue. Stdin remains open.
                        await client.write(b"".join(map(line, calls)))
                        await dll.expect_lease(True)
                        async with host(folder, "get_battlefield") as observer:
                            read = await observer.call(FIELD)
                            self.assertEqual(read["data"]["grants"], [])
                            self.assertEqual(len(read["data"]["party"]), 10)
                        async with asyncio.timeout(8):
                            while (await dll.next_lease())["active"]:
                                pass
                        self.assertIsNone(server.bridge.owner)
                        for i in range(len(calls)):
                            reply = await client.read()
                            if mode == "mcp":
                                self.assertEqual(reply["id"], i+10)
                                reply = reply["result"]["structuredContent"]
                            if i == len(calls)-1:
                                self.assertEqual(reply, error("disconnected"))
                        self.assertTrue(dll.business.empty())
                    finally:
                        await dll.close()

    async def test_stalled_game_writer_disconnects_without_replaying(self):
        async with running(slots=SLOTS) as (server, folder), host(folder) as client:
            dll = DLL()
            await dll.connect(server.game_port, contract="1.2")
            await dll.expect_lease(True)
            frame = full_frame()
            await server.bridge.send(dll, frame)
            state = server.bridge
            self.assertEqual(state.writer.transport.get_write_buffer_limits(), (0, 0))
            blocked = asyncio.Event()
            # Simulate a full kernel send buffer without depending on OS socket sizes.
            with patch.object(state.writer, "drain", blocked.wait), \
                    patch("bridge.agent_server.LEASE_INTERVAL", 0.05):
                call = action("gesture", "stalled", frame["frame"], gesture_id=22)
                await client.write(line(call))
                self.assertEqual((await asyncio.wait_for(dll.business.get(), 2))["call"], call)
                self.assertEqual(await client.read(), error("unknown_result"))
                await until(lambda: state.writer is None)
            self.assertEqual(await client.call(FIELD), error("disconnected"))
            await dll.close()
            await dll.connect(server.game_port, "b" * 32, contract="1.2")
            try:
                self.assertEqual(await client.call(FIELD), error("unavailable"))
                self.assertEqual(await client.call(call), error("session_changed"))
                self.assertTrue(dll.business.empty())
            finally:
                await dll.close()

    async def test_blocked_stderr_drops_only_timing_samples(self):
        entered, release = threading.Event(), threading.Event()
        lines = []

        def slow_write(fd, raw):
            entered.set()
            release.wait(5)
            lines.append((fd, raw))

        timing = _SendTiming(slow_write)
        try:
            timing("first", 123)
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            for i in range(2048):
                timing("extra", i)
            self.assertTrue(timing.pending.full())
            self.assertFalse(lines)
            async with running(slots=SLOTS) as (server, folder), host(folder) as client:
                server.bridge.timing = timing
                dll = DLL()
                await dll.connect(server.game_port, contract="1.2")
                await dll.expect_lease(True)
                try:
                    frame = full_frame()
                    await server.bridge.send(dll, frame)
                    call = action("gesture", "live", frame["frame"], gesture_id=22)
                    await client.write(line(call))
                    received = await asyncio.wait_for(dll.business.get(), 2)
                    self.assertEqual(received["call"], call)
                    self.assertFalse(lines)
                    self.assertTrue(timing.pending.full())
                finally:
                    await dll.close()
                self.assertEqual(await client.read(), error("unknown_result"))
        finally:
            timing.close()
            release.set()
            await asyncio.to_thread(timing.worker.join, 2)
        self.assertFalse(timing.worker.is_alive())
        self.assertEqual(lines[0], (2, b"agent_send request_id=first qpc_ns=123\n"))
        self.assertEqual(len(lines), 1025)
