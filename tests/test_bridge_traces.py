"""Black-box tool processes and a simulated DLL, never the installed Bridge."""
import asyncio
from contextlib import asynccontextmanager
import hmac
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from bridge.agent_contract import line
from bridge.agent_server import Server
from bridge.agent_state import Bridge


ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads((ROOT / "tests/fixtures/agent/v1.json").read_text(encoding="utf-8"))
CASES = {case["name"]: case["steps"] for case in DATA["cases"]}
HELLO, _, READY, LEASE = DATA["handshake"]["lines"]
KEY = bytes.fromhex(DATA["handshake"]["test_key_hex"])
MOVE = next(step["call"] for step in CASES["recall"] if step.get("send"))
FIELD = {"tool": "get_battlefield", "arguments": {}}


async def until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.005)


class DLL:
    def __init__(self):
        self.leases = asyncio.Queue()
        self.business = asyncio.Queue()

    async def connect(self, port, session=HELLO["session_id"], key=KEY, split=False, contract="1.0", scoped=False):
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", port)
        self.session = session
        fields = dict(HELLO, session_id=session, contract=contract)
        if scoped:
            fields["scoped"] = True
        hello = line(fields)
        if split:
            self.writer.write(hello[:13])
            await asyncio.sleep(0.02)
            hello = hello[13:]
        self.writer.write(hello)
        welcome = json.loads(await asyncio.wait_for(self.reader.readline(), 2))

        def proof(role):
            text = f"ER-Echo/{contract}|{role}|{session}|{welcome['nonce']}"
            return hmac.digest(key, text.encode("ascii"), "sha256").hex()

        assert welcome == dict(v=2, type="welcome", session_id=session, contract=contract,
                               nonce=welcome["nonce"], proof=proof("bridge"))
        assert len(bytes.fromhex(welcome["nonce"])) == 16
        self.writer.write(line(dict(READY, session_id=session, proof=proof("game"))))
        self.pump = asyncio.create_task(self._collect())
        return await self.next_lease()

    async def _collect(self):
        while raw := await self.reader.readline():
            msg = json.loads(raw)
            queue = self.leases if msg["type"] == "lease" else self.business
            queue.put_nowait(msg)

    async def next_lease(self):
        return await asyncio.wait_for(self.leases.get(), 2)

    async def expect_lease(self, active):
        async with asyncio.timeout(2):
            while (lease := await self.next_lease())["active"] != active:
                pass
            assert lease == dict(LEASE, session_id=self.session, active=active)

    async def close(self):
        self.writer.close()
        await asyncio.gather(self.writer.wait_closed(), self.pump, return_exceptions=True)


class Host:
    def __init__(self, process, mode):
        self.process = process
        self.mode = mode
        self.index = 0

    async def write(self, raw):
        self.process.stdin.write(raw)
        await self.process.stdin.drain()

    async def read(self):
        raw = await asyncio.wait_for(self.process.stdout.readline(), 4)
        return json.loads(raw)

    async def rpc(self, method, **params):
        self.index += 1
        await self.write(line(dict(jsonrpc="2.0", id=self.index, method=method, params=params)))
        reply = await self.read()
        assert reply["jsonrpc"] == "2.0" and reply["id"] == self.index
        return reply["result"]

    async def call(self, call):
        if self.mode != "mcp":
            await self.write(line(call if self.mode == "session" else call["arguments"]))
            return await self.read()
        result = await self.rpc("tools/call", name=call["tool"], arguments=call["arguments"])
        output = result["structuredContent"]
        assert result["isError"] is (not output["ok"])
        assert json.loads(result["content"][0]["text"]) == output
        return output


@asynccontextmanager
async def host(folder, mode="session"):
    entry = (["bridge.agent_mcp"] if mode == "mcp" else
             ["bridge.agent_cli", "session"] if mode == "session" else
             ["bridge.agent_cli", "call", mode])
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-B", "-m", *entry, cwd=ROOT,
        env=dict(os.environ, ER_ECHO_AGENT_DIR=str(folder)),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    client = Host(proc, mode)
    try:
        if mode == "mcp":
            init = await client.rpc("initialize", protocolVersion="2025-06-18",
                                    clientInfo={"name": "test", "version": "1"}, capabilities={})
            assert init["protocolVersion"] == "2025-06-18" and "tools" in init["capabilities"]
            await client.write(line(dict(jsonrpc="2.0", method="notifications/initialized")))
            tools = (await client.rpc("tools/list"))["tools"]
            assert {t["name"] for t in tools} == {
                "get_battlefield", "get_actor", "get_abilities", "wait_events",
                "move", "gesture", "cancel", "focus", "position", "cast", "set_rule", "get_history"}
            assert all(t["inputSchema"]["type"] == "object" and "$ref" not in str(t) for t in tools)
        yield client
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise
        stderr = await proc.stderr.read()
        assert proc.returncode == 0 and not stderr, stderr


class ObservedBridge(Bridge):
    """Synchronize fixture steps with actual reads, without sleeping to guess ordering."""
    received = 0
    now = 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._fixture_writer = asyncio.Lock()

    def receive(self, msg):
        super().receive(msg)
        self.received += 1

    async def send(self, dll, *messages):
        # Snapshot, receipt and query fixtures share one simulated DLL stream.
        # Concurrent sends could otherwise skip another writer's exact count.
        async with self._fixture_writer:
            count = self.received + len(messages)
            dll.writer.write(b"".join(line(msg) for msg in messages))
            await until(lambda: self.received == count)


@asynccontextmanager
async def running(mode="session", slots=(1, 2), perception="shared"):
    with tempfile.TemporaryDirectory() as temp:
        state = ObservedBridge(slots, perception, clock=lambda: state.now)
        server = Server(state, KEY, mode)
        await server.start(0)
        try:
            folder = Path(temp)
            (folder / "endpoint.json").write_bytes(line(server.endpoint))
            yield server, folder
        finally:
            await server.close()


class BridgeTraces(unittest.IsolatedAsyncioTestCase):
    async def test_scoped_game_only_receives_authorized_slots_and_releases_owner(self):
        async with running(slots=[2], perception="open") as (server, folder):
            dll = DLL()
            first = await dll.connect(server.game_port, contract="1.2", scoped=True)
            try:
                self.assertEqual(first, dict(LEASE, active=False, slots=[2]))
                async with host(folder) as client:
                    await client.call(FIELD)
                    await dll.expect_lease(True)
                await dll.expect_lease(False)
                self.assertTrue(dll.business.empty())
            finally:
                await dll.close()

    async def replay(self, name, steps, mode):
        first = DATA["frames"][steps[0]["snapshot"]]["frame"]
        async with running(mode, perception=first["perception"]) as (server, folder):
            state = server.bridge
            dll = DLL()
            async with host(folder, mode) as client:
                self.assertEqual(await client.call(FIELD), {"ok": False, "code": "disconnected"})
                self.assertEqual(await dll.connect(server.game_port), LEASE)
                for index, step in enumerate(steps):
                    where = (mode, name, index)
                    if "snapshot" in step:
                        msg = DATA["frames"][step["snapshot"]]
                        state.now = msg["frame"]["context"]["sample_ms"] / 1000
                        await state.send(dll, msg)
                    elif "advance_ms" in step:
                        state.now += step["advance_ms"] / 1000
                    elif "withhold_lease_ms" in step:
                        # Observe but do not deliver heartbeats to the simulated game.
                        delay = step["withhold_lease_ms"] / 1000
                        await asyncio.sleep(delay)
                        state.now += delay
                        self.assertGreaterEqual(dll.leases.qsize(), 3)
                        while not dll.leases.empty():
                            self.assertEqual(await dll.next_lease(), LEASE)
                    elif "disconnect" in step:
                        await dll.close()
                        await until(lambda: not state.writer)
                    elif "call" in step:
                        pending = asyncio.create_task(client.call(step["call"]))
                        if step["send"]:
                            sent = await asyncio.wait_for(dll.business.get(), 2)
                            self.assertEqual(sent, step["send"], where)
                            if step["receive"]:
                                await state.send(dll, *step["receive"])
                        self.assertEqual(await pending, step["reply"], where)
                        self.assertTrue(dll.business.empty(), where)
                    else:
                        await state.send(dll, step["receive"])
            if state.writer:
                await dll.expect_lease(False)
                await dll.close()
            self.assertTrue(dll.business.empty())

    async def test_cli_all_traces(self):
        self.assertEqual(len(CASES), 23)
        self.assertEqual(sum("call" in step for steps in CASES.values() for step in steps), 66)
        for name, steps in CASES.items():
            with self.subTest(name=name):
                await self.replay(name, steps, "session")

    async def test_mcp_all_traces(self):
        for name, steps in CASES.items():
            with self.subTest(name=name):
                await self.replay(name, steps, "mcp")
