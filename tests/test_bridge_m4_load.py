"""Agent 1.2 load replay. Real stdio clients + isolated daemon, synthetic game only."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import unittest

from bridge.agent_contract import LIMIT, error, line, valid
from test_bridge_m2_state import result
from test_bridge_m3 import EXAMPLE, action
from test_bridge_traces import DLL, FIELD, Host, KEY, ROOT

SLOTS = range(1, 11)


def full_frame(seq=10):
    message = deepcopy(EXAMPLE)
    frame = message["frame"]
    frame["context"].update(snapshot_seq=seq, sample_ms=seq * 100)
    frame["grants"] = [dict(slot=i, actor_id=f"A{i}") for i in SLOTS]
    actor = frame["party"][0]
    spells = [dict(actor["spells"][i % 4], slot=i, spell_id=1001+i) for i in range(12)]
    frame["party"] = [dict(actor, target=t, name="同名队员", spells=spells)
                      for t in frame["grants"]]
    contact = frame["candidates"][0]
    frame["candidates"] = [
        dict(contact, ref=f"T{i+7}", source="player_lock" if i == 0 else "party_contact",
             engaged_by=list(SLOTS), distance_m=5+i/2) for i in range(32)]
    frame["cursor"] = seq + 32
    frame["events"] = [dict(frame["events"][0], seq=seq+i, sample_ms=seq*100)
                       for i in range(1, 33)]
    return message


class TimedGame(DLL):
    async def _collect(self):
        self.arrivals = []
        while raw := await self.reader.readline():
            received = time.perf_counter_ns()
            msg = json.loads(raw)
            if msg["type"] == "lease":
                self.leases.put_nowait(msg)
            else:
                self.arrivals.append(received)
                self.business.put_nowait(msg)


@asynccontextmanager
async def isolated(mode, timing):
    """No repository path, pip packages, installed endpoint or game data in children."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for src in [*ROOT.glob("bridge/agent_*.py"), ROOT / "docs/agent/v1.schema.json"]:
            target = root / src.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
        (root / "game.key").write_text(KEY.hex(), encoding="ascii")
        env = dict(os.environ, ER_ECHO_AGENT_DIR=tmp)
        env.pop("ER_ECHO_BRIDGE_TIMING", None)
        if timing:
            env["ER_ECHO_BRIDGE_TIMING"] = "1"

        async def start(module, *args):
            return await asyncio.create_subprocess_exec(
                sys.executable, "-E", "-S", "-B", "-m", "bridge.agent_" + module, *args,
                cwd=tmp, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)

        daemon = await start("server", "serve", "--port", "0", "--control", mode,
                             "--slots", *map(str, SLOTS))
        game = TimedGame()
        proc = None
        try:
            status = await asyncio.wait_for(daemon.stdout.readline(), 8)
            port = int(status.split(b"127.0.0.1:")[1].split()[0])
            assert not (await game.connect(port, contract="1.2"))["active"]
            proc = await start("mcp") if mode == "mcp" else await start("cli", "session")
            host = Host(proc, mode)
            if mode == "mcp":
                await host.rpc("initialize", protocolVersion="2025-06-18", capabilities={})
                await host.write(line(dict(jsonrpc="2.0", method="notifications/initialized")))
                assert len((await host.rpc("tools/list"))["tools"]) == 12
            await game.expect_lease(True)
            yield host, game, daemon
        finally:
            if proc:
                proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 4)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
            if hasattr(game, "pump"):
                await game.close()
            if daemon.returncode is None:
                daemon.terminate()
            await daemon.wait()
            if proc:
                log = await proc.stderr.read()
                assert proc.returncode == 0 and not log, log


def p95_ms(values):
    return round(sorted(values)[math.ceil(0.95 * len(values)) - 1] / 1_000_000, 3)


class FullParty(unittest.IsolatedAsyncioTestCase):
    async def test_full_party_cli_latency(self):
        samples = max(2, int(os.environ.get("ER_ECHO_TEST_SAMPLES", 8)))
        self.assertTrue(valid("fromGame", full_frame()))
        views, delivery, round_trips, intervals = [], [], [], []
        async with isolated("session", timing=True) as (host, game, daemon):
            due = time.perf_counter_ns()
            for i in range(samples):
                message = full_frame(10 + i)
                raw = line(message)
                self.assertLess(len(raw), LIMIT)
                await asyncio.sleep(max(0, due - time.perf_counter_ns()) / 1e9)
                start = time.perf_counter_ns()
                if i:
                    intervals.append(start - last)
                last = start
                due = start + 100_000_000
                game.writer.write(raw)
                await game.writer.drain()
                async with asyncio.timeout(3):
                    while True:
                        output = await host.call(FIELD)
                        if output["ok"] and output["data"]["context"] == message["frame"]["context"]:
                            break
                        await asyncio.sleep(0.001)
                views.append(time.perf_counter_ns() - start)
                data = output["data"]
                self.assertEqual(data["grants"], message["frame"]["grants"])
                self.assertEqual([len(a["spells"]) for a in data["party"]], [12] * 10)
                self.assertEqual(len(data["contacts"]), 32)
                self.assertEqual(data["player"]["enemy_id"], "E1")
                self.assertNotIn(b'"ref"', line(output))
                key = f"batch_{i}"
                call = action("gesture", key, data, gesture_id=22)
                before = time.perf_counter_ns()
                await host.write(line(call))
                command = await asyncio.wait_for(game.business.get(), 2)
                self.assertEqual(command, dict(v=2, type="command", call=call))
                ack = result(call, 1, *(("accepted", "queued"),) * 10)
                game.writer.write(line(ack))
                self.assertEqual((await host.read())["data"], ack["receipt"])
                round_trips.append(time.perf_counter_ns() - before)
                log = await asyncio.wait_for(daemon.stderr.readline(), 2)
                parsed = re.fullmatch(rb"agent_send request_id=(\w+) qpc_ns=(\d+)\r?\n", log)
                self.assertIsNotNone(parsed, log)
                self.assertEqual(parsed[1], key.encode("ascii"))
                sent = int(parsed[2])
                self.assertLessEqual(before, sent)
                self.assertLessEqual(sent, game.arrivals[-1])
                delivery.append(game.arrivals[-1] - sent)
            # A duplicate, a failed precheck and an explicit refresh are not commands.
            self.assertEqual((await host.call(call))["data"], ack["receipt"])
            self.assertEqual(await host.call(action("gesture", "bad", data, gesture_id=999)),
                             error("unsupported"))
            await host.write(line(dict(tool="get_actor", arguments=dict(request_id=key))))
            self.assertEqual((await asyncio.wait_for(game.business.get(), 2))["type"], "query")
            game.writer.write(line(ack))
            self.assertEqual((await host.read())["data"], ack["receipt"])
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(daemon.stderr.readline(), 0.15)
        if "ER_ECHO_TEST_SAMPLES" in os.environ:
            print(f"synthetic n={samples} bytes={len(raw)} P95 ms "
                  f"sample_interval={p95_ms(intervals)} view={p95_ms(views)} "
                  f"send_to_sim={p95_ms(delivery)} cli_ack={p95_ms(round_trips)}")

    async def test_full_party_mcp_no_timing_by_default(self):
        async with isolated("mcp", timing=False) as (host, game, daemon):
            game.writer.write(line(full_frame()))
            async with asyncio.timeout(3):
                while not (reply := await host.call(FIELD))["ok"]:
                    await asyncio.sleep(0.005)
            view = reply["data"]
            self.assertEqual(len(view["party"]), 10)
            self.assertEqual(len(view["contacts"]), 32)
            call = action("gesture", "default", view, gesture_id=22)
            pending = asyncio.create_task(host.call(call))
            self.assertEqual((await asyncio.wait_for(game.business.get(), 2))["call"], call)
            ack = result(call, 1, *(("completed", "animation_finished"),) * 10)
            game.writer.write(line(ack))
            self.assertEqual((await pending)["data"], ack["receipt"])
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(daemon.stderr.readline(), 0.15)
