"""Interactive, synthetic single-recall DLL for a host using the real stdio tools."""
import argparse
import asyncio
import copy
from pathlib import Path
import sys
import time
import unittest

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_bridge_traces import DATA, DLL, FIELD, MOVE, host, running, until


async def simulate(server, delay=1.5):
    """One client, one low-HP crossing, one recall. No support for other actions."""
    dll = DLL()
    state = server.bridge
    state.clock = time.monotonic
    initial = await dll.connect(server.game_port)
    assert not initial["active"]
    try:
        idle = copy.deepcopy(DATA["frames"]["high"])
        idle["frame"].update(control="inactive", grants=[])
        idle["frame"]["context"].update(snapshot_seq=1, sample_ms=0, control_seq=2)
        await state.send(dll, idle)
        while not (await dll.leases.get())["active"]:
            pass
        start = time.monotonic()
        seq = 1
        request = receipt = None
        while True:
            while not dll.leases.empty():
                if not (await dll.leases.get())["active"]:
                    return
            elapsed = time.monotonic() - start
            sample = int(elapsed * 1000)
            low = elapsed >= delay
            if request and receipt["revision"] < 3:
                if sample >= ended and ended == deadline:
                    rev, status, code = 3, "expired", "deadline"
                elif sample >= ended:
                    rev, status, code = 3, "completed", "arrived"
                else:
                    rev, status, code = 2, "running", "moving"
                if rev > receipt["revision"]:
                    receipt = dict(receipt, revision=rev, outcomes=[
                        dict(target=request["targets"][0], state=status, code=code)])
                    await state.send(dll, dict(v=2, type="result", session_id=dll.session, receipt=receipt))
            arrived = receipt and receipt["outcomes"][0]["code"] == "arrived"
            name = "arrived" if arrived else "low" if low else "high"
            msg = copy.deepcopy(DATA["frames"][name])
            frame = msg["frame"]
            seq += 1
            frame["context"].update(snapshot_seq=seq, sample_ms=sample)
            frame["abilities"] = dict(recall=low and not request, gesture_ids=[], cancel=False)
            if low:
                frame["events"][0]["sample_ms"] = int(delay * 1000)
            if request:
                actor = frame["party"][1]
                if receipt["revision"] < 3:
                    actor.update(action="moving", distance_m=4.5, task_id=request["request_id"])
                    actor["pos"]["x"] = 4.5
                else:
                    if frame["cursor"] == 1:
                        frame["events"].append(copy.deepcopy(DATA["frames"]["arrived"]["frame"]["events"][1]))
                        frame["cursor"] = 2
                    frame["events"][1].update(request_id=request["request_id"], sample_ms=ended)
            await state.send(dll, msg)
            try:
                incoming = await asyncio.wait_for(dll.business.get(), 0.1)
            except asyncio.TimeoutError:
                continue
            if incoming["type"] == "command":
                assert incoming["call"]["tool"] == "move" and not request
                request = incoming["call"]["arguments"]
                issued = int((time.monotonic() - start) * 1000)
                deadline = request["context"]["sample_ms"] + request["ttl_ms"]
                ended = min(issued + 400, deadline)
                receipt = dict(request_id=request["request_id"], revision=1,
                               outcomes=[dict(target=request["targets"][0], state="accepted", code="queued")])
            else:
                assert incoming["request_id"] == request["request_id"]
            await state.send(dll, dict(v=2, type="result", session_id=dll.session, receipt=receipt))
    finally:
        await dll.close()


async def demo(mode):
    async with running(mode, slots=(2,)) as (server, folder):
        task = asyncio.create_task(simulate(server))
        await until(lambda: server.bridge.view)
        print(f"Synthetic DLL, {mode}, slot 2. Set in the host's PowerShell window:", flush=True)
        print(f"$env:ER_ECHO_AGENT_DIR = '{folder}'", flush=True)
        await task


class LiveRecall(unittest.IsolatedAsyncioTestCase):
    async def test_interactive_recall_with_dynamic_request_id(self):
        async with running(slots=(2,)) as (server, folder):
            task = asyncio.create_task(simulate(server, delay=0.5))
            await until(lambda: server.bridge.view)
            async with host(folder) as client:
                await until(lambda: server.bridge.view["control"] == "ready")
                high = (await client.call(FIELD))["data"]

                async def wait(cursor):
                    ctx = high["context"]
                    args = dict(session_id=ctx["session_id"], world_id=ctx["world_id"],
                                after=cursor, timeout_ms=2000)
                    return (await client.call(dict(tool="wait_events", arguments=args)))["data"]

                low_event = await wait(high["cursor"])
                self.assertEqual(low_event["events"][0]["kind"], "player_low_hp")
                low = (await client.call(FIELD))["data"]
                action = dict(MOVE, arguments=dict(MOVE["arguments"], context=low["context"],
                                                   targets=low["grants"], request_id="host_id"))
                self.assertEqual((await client.call(action))["data"]["revision"], 1)
                event = (await wait(low["cursor"]))["events"][0]
                self.assertEqual(event["request_id"], "host_id")
                result = await client.call(dict(tool="get_actor", arguments=dict(request_id="host_id")))
                self.assertEqual(result["data"]["outcomes"][0]["code"], "arrived")
                final = (await client.call(FIELD))["data"]
                self.assertEqual(high["party"][0], final["party"][0])
                self.assertEqual(final["party"][1]["distance_m"], 2.8)
            await asyncio.wait_for(task, 2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", choices=("session", "mcp"), default="session")
    try:
        asyncio.run(demo(parser.parse_args().control))
    except KeyboardInterrupt:
        pass
