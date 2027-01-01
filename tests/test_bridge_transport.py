"""Adversarial framing, lifecycle and ownership tests with local ephemeral listeners."""
import asyncio
import copy
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

from bridge.agent_contract import LIMIT, error, line
from bridge.agent_server import Server
from bridge.agent_state import Bridge
from bridge import protocol
from test_bridge_traces import (
    CASES, DATA, DLL, FIELD, HELLO, KEY, LEASE, MOVE, READY, ROOT, host, running, until,
)


LOW = DATA["frames"]["low"]
QUERY = {"tool": "get_actor", "arguments": {"request_id": "recall_1"}}
POLL = {"tool": "wait_events", "arguments": dict(session_id=HELLO["session_id"],
                                                world_id="W1", after=1, timeout_ms=30000)}


async def closed(reader):
    try:
        return await asyncio.wait_for(reader.read(1), 1) == b""
    except ConnectionError:
        return True


async def close_writer(writer):
    writer.close()
    await asyncio.gather(writer.wait_closed(), return_exceptions=True)


class BridgeTransport(unittest.IsolatedAsyncioTestCase):
    async def test_private_install_and_standalone_daemon(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "instance"

            async def process(*args):
                return await asyncio.create_subprocess_exec(
                    sys.executable, "-B", "-m", "bridge.agent_server", *args, cwd=ROOT,
                    env=dict(os.environ, ER_ECHO_AGENT_DIR=str(folder)),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

            # A valid schema ID can still be incompatible with the DLL. Reject
            # it in argument parsing, before reading game.key or opening sockets.
            invalid = await process("serve", "--port", "0", "--controller", "other_role")
            _, err = await asyncio.wait_for(invalid.communicate(), 5)
            self.assertEqual(invalid.returncode, 2, err)
            self.assertIn(b"--controller", err)
            self.assertIn(b"local_role", err)
            self.assertFalse(folder.exists())
            init = await process("init")
            out, err = await init.communicate()
            self.assertEqual(init.returncode, 0, err)
            key = (folder / "game.key").read_text(encoding="ascii")
            self.assertEqual(len(bytes.fromhex(key)), 32)
            again = await process("init")
            await again.communicate()
            self.assertNotEqual(again.returncode, 0)
            self.assertEqual((folder / "game.key").read_text(encoding="ascii"), key)
            daemon = await process("serve", "--port", "0", "--control", "session", "--slots", "2")
            try:
                status = await asyncio.wait_for(daemon.stdout.readline(), 5)
                port = int(status.split(b"127.0.0.1:")[1].split()[0])
                self.assertNotIn(key.encode(), out + status + (folder / "endpoint.json").read_bytes())
                dll = DLL()
                self.assertEqual(await dll.connect(port, key=bytes.fromhex(key)), dict(LEASE, active=False))
                async with host(folder) as client:
                    await dll.expect_lease(True)
                    frame = copy.deepcopy(DATA["frames"]["batch"])
                    frame["frame"]["perception"] = "open"
                    dll.writer.write(line(frame))
                    async with asyncio.timeout(3):
                        while not (field := await client.call(FIELD))["ok"]:
                            await asyncio.sleep(0.01)
                    self.assertEqual(field["data"]["grants"], LOW["frame"]["grants"])
                    self.assertEqual(field["data"]["perception"], "open")
                    self.assertEqual(await client.call(CASES["partial"][1]["call"]), error("not_granted"))
                    self.assertTrue(dll.business.empty())
                await dll.expect_lease(False)
                await dll.close()
                busy = await process("serve", "--port", str(port))
                _, err = await asyncio.wait_for(busy.communicate(), 4)
                self.assertNotEqual(busy.returncode, 0)
                self.assertIn(b"Setup IPC", err)
            finally:
                if daemon.returncode is None:
                    daemon.terminate()
                await daemon.wait()

    @patch("sys.stderr", new_callable=io.StringIO)
    async def test_reject_bad_handshake_and_no_v1_fallback(self, log):
        async with running() as (server, folder):
            for first in (READY, dict(HELLO, v=1), dict(HELLO, v=2.0),
                          dict(HELLO, contract="1.3"), dict(HELLO, extra=1), HELLO, None):
                with self.subTest(first=first), patch("bridge.agent_server.HANDSHAKE_TIMEOUT", 0.15):
                    reader, writer = await asyncio.open_connection("127.0.0.1", server.game_port)
                    if first:
                        writer.write(line(first))
                    if first is HELLO:
                        welcome = json.loads(await reader.readline())
                        self.assertEqual(welcome["type"], "welcome")
                        writer.write(line(dict(READY, proof="0"*64)) + line(LOW))
                    self.assertTrue(await closed(reader))
                    self.assertIsNone(server.bridge.writer)
                    await close_writer(writer)
            self.assertIn("Unsupported v1 DLL", log.getvalue())
            self.assertNotIn(KEY.hex(), log.getvalue())
            # An unauthenticated local client gets no observations or lease.
            reader, writer = await asyncio.open_connection("127.0.0.1", server.endpoint["port"])
            await reader.readexactly(32)
            writer.write(bytes(64) + line(FIELD))
            self.assertTrue(await closed(reader))
            self.assertIsNone(server.bridge.owner)
            await close_writer(writer)

    async def test_split_utf8_coalesced_exact_limit_and_old_snapshot(self):
        async with running() as (server, folder), host(folder) as client:
            dll = DLL()
            await dll.connect(server.game_port, split=True)
            msg = copy.deepcopy(LOW)
            msg["frame"]["party"][1]["name"] = "雪猫"
            encoded = line(msg)
            cut = encoded.index("雪".encode()) + 1
            dll.writer.write(encoded[:cut])
            await asyncio.sleep(0.02)
            self.assertIsNone(server.bridge.view)
            older = line(DATA["frames"]["high"])
            dll.writer.write(encoded[cut:-1] + b" "*(LIMIT+1-len(encoded)) + b"\n" + older)
            await until(lambda: server.bridge.received == 2)
            view = (await client.call(FIELD))["data"]
            self.assertEqual(view["party"][1]["name"], "雪猫")
            self.assertEqual(view["context"]["snapshot_seq"], 10)
            await dll.close()

    @patch("sys.stderr", new_callable=io.StringIO)
    async def test_protocol_error_discards_tail(self, log):
        corrupt = [
            b'x'*(LIMIT+1), b' '*(LIMIT+1) + b'\n', b'\xff\n', b'{}\n',
            line(LOW).replace(b'"hp":320', b'"hp":320,"hp":321'),
            line(LOW).replace(b'"x":0', b'"x":1e999'),
            line(LOW).replace(b'"x":0', b'"x":NaN'),
            line(LOW).replace(b'"slot":2', b'"slot":2.0'),
            line(LOW).replace(b'"Echo"', b'"\\ud800"'),
            line(LOW).replace(HELLO["session_id"].encode(), b"f"*32),
            line(HELLO), line(READY), line(LEASE), line(DATA["frames"]["open"]),
        ]
        for i, bad in enumerate(corrupt):
            with self.subTest(index=i):
                async with running() as (server, folder):
                    dll = DLL()
                    await dll.connect(server.game_port)
                    dll.writer.write(bad + line(LOW))
                    await until(lambda: not server.bridge.writer)
                    self.assertIsNone(server.bridge.view)
                    self.assertEqual(server.bridge.received, 0)
                    await dll.close()
        self.assertNotIn("mob_a", log.getvalue())

    async def test_disconnect_reconnect_never_replays(self):
        async with running() as (server, folder), host(folder) as client:
            state = server.bridge
            dll = DLL()
            await until(lambda: state.owner is not None)
            self.assertEqual(await dll.connect(server.game_port), LEASE)
            await state.send(dll, LOW)
            action = asyncio.create_task(client.call(MOVE))
            self.assertEqual((await asyncio.wait_for(dll.business.get(), 2))["type"], "command")
            await dll.close()
            self.assertEqual(await action, error("unknown_result"))
            self.assertEqual(await client.call(QUERY), error("unknown_result"))
            reader, writer = await asyncio.open_connection("127.0.0.1", server.game_port)
            writer.write(line(HELLO))
            self.assertTrue(await closed(reader))
            await close_writer(writer)
            session = "a"*32
            await dll.connect(server.game_port, session)
            self.assertEqual(await client.call(FIELD), error("unavailable"))
            self.assertEqual(await client.call(MOVE), error("session_changed"))
            msg = copy.deepcopy(LOW)
            msg["frame"]["context"]["session_id"] = session
            await state.send(dll, msg)
            self.assertEqual(await client.call(QUERY), error("not_found"))
            self.assertEqual(await client.call(MOVE), error("session_changed"))
            self.assertEqual(await client.call(POLL), error("session_changed"))
            new = copy.deepcopy(MOVE)
            new["arguments"]["context"]["session_id"] = session
            self.assertEqual(await client.call(new), error("id_conflict"))
            self.assertTrue(dll.business.empty())
            await dll.close()

    async def test_client_eof_releases_live_wait(self):
        for mode in ("session", "mcp"):
            with self.subTest(mode=mode):
                async with running(mode) as (server, folder):
                    dll = DLL()
                    self.assertEqual(await dll.connect(server.game_port), dict(LEASE, active=False))
                    async with host(folder, mode) as client:
                        await dll.expect_lease(True)
                        await server.bridge.send(dll, LOW)
                        pending = asyncio.create_task(client.call(POLL))
                        await dll.expect_lease(True)
                        self.assertFalse(pending.done())
                        client.process.stdin.close()
                        await dll.expect_lease(False)
                        self.assertEqual(await pending, error("disconnected"))
                    await dll.close()

    async def test_host_exit_during_ack_never_forwards_backlog(self):
        async with running() as (server, folder), host(folder) as client:
            dll = DLL()
            await until(lambda: server.bridge.owner is not None)
            await dll.connect(server.game_port)
            await server.bridge.send(dll, LOW)
            await client.write(line(MOVE))
            await asyncio.wait_for(dll.business.get(), 2)
            queued = dict(MOVE, arguments=dict(MOVE["arguments"], request_id="queued"))
            await client.write(line(queued))
            client.process.stdin.close()
            await dll.expect_lease(False)
            self.assertEqual(await client.read(), error("unknown_result"))
            self.assertEqual(await client.read(), error("disconnected"))
            self.assertTrue(dll.business.empty())
            await dll.close()

    async def test_mcp_ping_and_rpc_cancel_do_not_cancel_tactics(self):
        async with running("mcp") as (server, folder), host(folder, "mcp") as client:
            dll = DLL()
            self.assertEqual(await dll.connect(server.game_port), LEASE)
            await server.bridge.send(dll, LOW)
            await client.write(line(dict(jsonrpc="2.0", method="tools/call", id="poll",
                                         params=dict(name="wait_events", arguments=POLL["arguments"]))))
            await dll.expect_lease(True)
            self.assertEqual(await asyncio.wait_for(client.rpc("ping"), 1), {})
            await client.write(line(dict(jsonrpc="2.0", method="notifications/cancelled",
                                         params=dict(requestId="poll"))))
            field = await asyncio.wait_for(client.call(FIELD), 1)
            self.assertEqual(field["data"]["grants"], LOW["frame"]["grants"])
            self.assertTrue(dll.business.empty())
            await dll.close()

    async def test_exclusive_control_and_private_ids(self):
        async with running() as (server, folder):
            dll = DLL()
            await dll.connect(server.game_port)
            async with host(folder) as owner:
                await dll.expect_lease(True)
                await server.bridge.send(dll, LOW)
                submit = asyncio.create_task(owner.call(MOVE))
                self.assertEqual((await asyncio.wait_for(dll.business.get(), 2))["call"], MOVE)
                result = next(s["receive"][0] for s in CASES["recall"] if s.get("send"))
                frame = copy.deepcopy(DATA["frames"]["arrived"])
                frame["frame"]["party"][1]["task_id"] = "recall_1"
                await server.bridge.send(dll, result, frame)
                self.assertTrue((await submit)["ok"])
                self.assertEqual((await owner.call(FIELD))["data"]["party"][1]["task_id"], "recall_1")
                for other in ("session", "mcp", "move"):
                    async with host(folder, other) as observer:
                        self.assertEqual(await observer.call(MOVE), error("not_granted"))
                        if other == "move":
                            continue
                        self.assertEqual(await observer.call(QUERY), error("not_found"))
                        field = (await observer.call(FIELD))["data"]
                        self.assertEqual(field["grants"], [])
                        self.assertIsNone(field["party"][1]["task_id"])
                        events = (await observer.call(POLL))["data"]
                        self.assertTrue(events["gap"])
                        self.assertFalse(events["events"])
            await dll.expect_lease(False)
            async with host(folder) as new:
                await dll.expect_lease(True)
                self.assertEqual(await new.call(QUERY), error("not_found"))
                self.assertFalse((await new.call(FIELD))["data"]["grants"])
                self.assertEqual(await new.call(MOVE), error("id_conflict"))
                await server.bridge.send(dll, CASES["interrupt"][3]["receive"])
                self.assertEqual(await new.call(QUERY), error("not_found"))
                self.assertTrue(dll.business.empty())
            await dll.close()

    async def test_legacy_framing_and_listener_conflict(self):
        async with running() as (server, folder):
            with self.assertRaisesRegex(protocol.ProtocolError, "Agent Bridge"):
                protocol.listen("127.0.0.1", server.game_port, "legacy", timeout=0.1)
            duplicate = Server(Bridge(), KEY)
            with self.assertRaises(OSError):
                await duplicate.start(server.game_port)
        with self.assertRaisesRegex(protocol.ProtocolError, "Agent v2"):
            protocol.check(HELLO, "legacy")
        left, right = socket.socketpair()
        with left, right:
            reader = protocol.LineReader(right)
            left.sendall(protocol.dumps({"type": "state"}) + protocol.dumps({"type": "ack"}))
            self.assertEqual(reader.read_line(0.2)["type"], "state")
            self.assertEqual(reader.read_line(0.2), {"type": "ack", "v": 1})

    async def test_fifo_and_slow_reader(self):
        async with running() as (server, folder), host(folder) as client:
            dll = DLL()
            await dll.connect(server.game_port)
            await server.bridge.send(dll, LOW)
            await client.write(b'{"tool":"move","tool":"move"}\n' + b' '*(LIMIT+1) + b'\n'
                               + line(FIELD) + b'{"tool":"dump_profile","arguments":{}}\n')
            self.assertEqual(await client.read(), error("invalid"))
            self.assertEqual(await client.read(), error("invalid"))
            self.assertTrue((await client.read())["ok"])
            self.assertEqual(await client.read(), error("invalid"))
            await client.write(line(FIELD)*180)
            # Stop reading this process. Neither the game nor another reader is blocked.
            await server.bridge.send(dll, DATA["frames"]["manual"], DATA["frames"]["resumed"])
            async with host(folder, "get_battlefield") as reader:
                result = await reader.call(FIELD)
                self.assertEqual(result["data"]["context"]["control_seq"], 5)
            await dll.expect_lease(True)
            for _ in range(180):
                self.assertTrue((await client.read())["ok"])
            self.assertTrue(dll.business.empty())
            await dll.close()
