"""Boundary cases supplementing the shared traces. No sockets or game."""
import asyncio
import copy
import json
import unittest
from unittest.mock import patch

from bridge.agent_contract import error, valid_call
from bridge.agent_state import Bridge
from test_bridge_traces import CASES, DATA, FIELD, HELLO, MOVE


QUERY = {"tool": "get_actor", "arguments": {"request_id": "recall_1"}}
WAIT = {"tool": "wait_events", "arguments": dict(session_id=HELLO["session_id"],
                                               world_id="W1", after=1, timeout_ms=30000)}
ACK = next(s["receive"][0] for s in CASES["recall"] if s.get("send"))
RUNNING, DONE = [s["receive"] for s in CASES["recall"] if "call" not in s and "receive" in s]
REJECTED = CASES["overflow"][1]["receive"][0]


def move(**args):
    return dict(MOVE, arguments=dict(MOVE["arguments"], **args))


class BridgeState(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0
        self.out = []
        self.owner = object()
        self.state = Bridge((1, 2), clock=lambda: self.now)
        self.state.attach(self.owner)
        self.state.connect(HELLO["session_id"], self)
        self.out.clear()
        self.state.receive(DATA["frames"]["low"])

    def write(self, raw):
        self.out.append(json.loads(raw))

    async def call(self, call):
        return await self.state.call(self.owner, call)

    async def exchange(self, call, answer):
        pending = asyncio.create_task(self.call(call))
        await asyncio.sleep(0)
        msg = self.out.pop()
        self.assertEqual(msg["type"], "query" if call == QUERY else "command")
        self.state.receive(answer)
        return await pending

    async def test_action_shape_grants_and_ability(self):
        target = MOVE["arguments"]["targets"][0]
        for invalid in (move(ttl_ms=100.0), move(ttl_ms=True), move(ttl_ms=99),
                        move(request_id="trailing\n"), move(debug=True),
                        move(targets=[target, dict(target, actor_id="different")]),
                        {"tool": "debug", "arguments": {}}, {"tool": "get_actor", "arguments": {}}):
            self.assertFalse(valid_call(invalid))
            self.assertEqual(await self.call(invalid), error("invalid"))
        frame = copy.deepcopy(DATA["frames"]["batch"])
        frame["frame"]["context"]["snapshot_seq"] += 1
        frame["frame"]["abilities"] = dict(gesture_ids=[20, 23, 60], recall=False, cancel=False)
        self.state.receive(frame)
        data = (await self.call(FIELD))["data"]
        self.assertEqual(data["abilities"]["gesture_ids"], [60])
        self.assertEqual(await self.call(MOVE), error("unsupported"))
        self.assertEqual(await self.call(move(targets=data["grants"])), error("not_granted"))
        for gid in (20, 23):
            pose = copy.deepcopy(CASES["scope"][2]["call"])
            pose["arguments"]["gesture_id"] = gid
            self.assertEqual(await self.call(pose), error("unsupported"))
        self.assertFalse(self.out)

    async def test_ttl_and_older_observation_use_local_clock(self):
        self.now = 0.1
        self.assertEqual(await self.call(move(ttl_ms=100)), error("stale"))
        self.state.receive(DATA["frames"]["arrived"])
        forged = dict(MOVE["arguments"]["context"], sample_ms=0)
        self.assertEqual(await self.call(move(context=forged)), error("stale"))
        self.now = 2
        self.assertEqual((await self.exchange(MOVE, ACK))["data"], ACK["receipt"])
        self.now = 2.001
        self.assertEqual(await self.call(move(request_id="later")), error("stale"))
        self.assertEqual((await self.call(MOVE))["data"], ACK["receipt"])
        self.assertFalse(self.out)

    async def test_local_capacity_does_not_evict_or_expand(self):
        with patch("bridge.agent_state.MAX_REQUESTS", 1):
            await self.exchange(MOVE, ACK)
            self.assertEqual(await self.call(move(request_id="later")), error("queue_full"))
            self.state.receive(DATA["frames"]["new_world"])
            self.state.receive(DONE)
            self.assertEqual(await self.call(QUERY), error("not_found"))
            ctx = self.state.view["context"]
            self.assertEqual(await self.call(move(context=ctx)), error("id_conflict"))
            self.assertEqual(await self.call(move(context=ctx, request_id="next")), error("queue_full"))
            self.assertFalse(self.out)

    async def test_missing_ack_then_cached_rejection(self):
        with patch("bridge.agent_state.RESULT_TIMEOUT", 0.02):
            self.assertEqual(await self.call(MOVE), error("unknown_result"))
        self.assertEqual(self.out.pop()["type"], "command")
        self.assertEqual(await self.call(MOVE), error("unknown_result"))
        unknown = dict(REJECTED, error=error("not_found"))
        self.assertEqual(await self.exchange(QUERY, unknown), error("not_found"))
        self.assertEqual(await self.exchange(QUERY, REJECTED), error("queue_full"))
        self.assertEqual(await self.call(MOVE), error("queue_full"))
        self.assertEqual(await self.call(QUERY), error("queue_full"))
        self.assertFalse(self.out)

    async def test_query_same_revision_timeout_and_update(self):
        await self.exchange(MOVE, ACK)
        self.assertEqual((await self.exchange(QUERY, ACK))["data"], ACK["receipt"])
        with patch("bridge.agent_state.RESULT_TIMEOUT", 0.02):
            self.assertEqual(await self.call(QUERY), error("unknown_result"))
        self.assertEqual(self.out.pop()["type"], "query")
        self.assertEqual((await self.call(MOVE))["data"], ACK["receipt"])
        self.assertEqual((await self.exchange(QUERY, DONE))["data"], DONE["receipt"])
        self.state.receive(RUNNING)
        self.assertEqual((await self.call(QUERY))["data"], DONE["receipt"])
        self.assertFalse(self.out)

    async def test_receipt_order_and_terminal_guard(self):
        await self.exchange(MOVE, RUNNING)
        bad = copy.deepcopy(DONE)
        bad["receipt"]["outcomes"][0]["target"]["slot"] = 1
        with self.assertRaises(ValueError):
            self.state.receive(bad)
        regression = dict(ACK, receipt=dict(ACK["receipt"], revision=3))
        with self.assertRaises(ValueError):
            self.state.receive(regression)
        self.state.receive(DONE)
        later = dict(RUNNING, receipt=dict(RUNNING["receipt"], revision=4))
        with self.assertRaises(ValueError):
            self.state.receive(later)
        self.assertEqual((await self.call(QUERY))["data"], DONE["receipt"])

    async def test_wait_wakeup_deadline_and_disconnect(self):
        page = await self.call(dict(WAIT, arguments=dict(WAIT["arguments"], timeout_ms=25)))
        self.assertEqual(page["data"]["events"], [])
        self.assertEqual(page["data"]["cursor"], 1)
        pending = asyncio.create_task(self.call(WAIT))
        await asyncio.sleep(0)
        self.state.receive(DATA["frames"]["manual"])
        result = await asyncio.wait_for(pending, 0.3)
        self.assertEqual(result["data"]["events"][0]["kind"], "player_order")
        current = dict(WAIT, arguments=dict(WAIT["arguments"], after=2))
        pending = asyncio.create_task(self.call(current))
        await asyncio.sleep(0)
        world = copy.deepcopy(DATA["frames"]["new_world"])
        world["frame"]["context"]["snapshot_seq"] += 1
        self.state.receive(world)
        self.assertEqual(await asyncio.wait_for(pending, 0.3), error("world_changed"))
        current = dict(WAIT, arguments=dict(WAIT["arguments"], after=0, world_id="W2"))
        pending = asyncio.create_task(self.call(current))
        await asyncio.sleep(0)
        self.state.disconnect()
        self.assertEqual(await asyncio.wait_for(pending, 0.3), error("disconnected"))

    async def test_filtered_contacts_lose_and_regain_evidence(self):
        hidden = copy.deepcopy(DATA["frames"]["hidden"])
        frame = hidden["frame"]
        frame["context"]["snapshot_seq"] += 1
        for candidate in frame["candidates"]:
            candidate["source"] = "unconfirmed"
        self.state.receive(hidden)
        self.assertFalse((await self.call(FIELD))["data"]["contacts"])
        visible = copy.deepcopy(DATA["frames"]["discovered"])
        visible["frame"]["context"]["snapshot_seq"] += 1
        self.state.receive(visible)
        field = await self.call(FIELD)
        self.assertEqual([c["enemy_id"] for c in field["data"]["contacts"]], ["E2", "E1"])
        self.assertNotIn("ref", json.dumps(field))
