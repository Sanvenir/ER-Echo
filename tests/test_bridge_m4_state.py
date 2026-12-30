"""Freshness and control boundaries while the game connection stays writable."""
import asyncio
from copy import deepcopy
import json
import unittest

from bridge.agent_contract import error, success
from bridge.agent_state import Bridge
from test_bridge_traces import CASES, DATA, FIELD, HELLO, MOVE


LOW = DATA["frames"]["low"]
DONE = [s["receive"] for s in CASES["recall"] if set(s) == {"receive"}][-1]
QUERY = dict(tool="get_actor", arguments=dict(request_id="recall_1"))
READS = (FIELD, dict(tool="get_actor", arguments=dict(target=LOW["frame"]["grants"][0])),
         dict(tool="get_abilities", arguments={}),
         dict(tool="wait_events", arguments=dict(session_id=HELLO["session_id"], world_id="W1",
                                                after=0, timeout_ms=0)))


class SnapshotFreshness(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0
        self.sent = []
        self.owner = object()
        self.state = Bridge((2,), clock=lambda: self.now)
        self.state.attach(self.owner)
        self.state.connect(HELLO["session_id"], self)
        self.state.receive(LOW)

    def write(self, raw):
        self.sent.append(json.loads(raw))

    async def call(self, request):
        return await self.state.call(self.owner, request)

    def assert_lease(self, active):
        self.state.lease()
        self.assertEqual(self.sent[-1]["type"], "lease")
        self.assertIs(self.sent[-1]["active"], active)

    async def test_duplicate_old_frames_and_receipts_do_not_prolong_control(self):
        pending = asyncio.create_task(self.call(MOVE))
        await asyncio.sleep(0)
        self.assertEqual(self.sent[-1]["call"], MOVE)
        self.now = 1.99
        self.state.receive(LOW)
        self.state.receive(DATA["frames"]["high"])
        self.state.receive(DONE)
        self.assertEqual(await pending, success(DONE["receipt"]))
        self.sent.clear()
        self.now = 2
        self.assert_lease(True)
        for request in READS:
            self.assertTrue((await self.call(request))["ok"], request)
        self.now = 2.001
        self.assert_lease(False)
        for request in READS:
            self.assertEqual(await self.call(request), error("unavailable"), request)
        fresh_id = dict(MOVE, arguments=dict(MOVE["arguments"], request_id="new"))
        self.assertEqual(await self.call(fresh_id), error("stale"))
        for request in (MOVE, QUERY):
            self.assertEqual(await self.call(request), success(DONE["receipt"]))
        self.assertTrue(all(m["type"] == "lease" for m in self.sent))

    async def test_long_poll_ends_on_silence_without_a_wakeup(self):
        self.now = 1.98
        wait = dict(READS[-1], arguments=dict(READS[-1]["arguments"], after=1, timeout_ms=30000))
        pending = asyncio.create_task(self.call(wait))
        await asyncio.sleep(0)
        self.assertFalse(pending.done())
        self.now = 2.01
        self.assertEqual(await asyncio.wait_for(pending, 1), error("unavailable"))

    async def test_recovery_requires_new_frame_and_rechecks_grants(self):
        self.now = 3
        self.state.detach(self.owner)
        self.owner = object()
        self.state.attach(self.owner)
        self.assert_lease(False)
        self.state.receive(LOW)
        self.assertEqual(await self.call(FIELD), error("unavailable"))
        new = deepcopy(DATA["frames"]["batch"])
        new["frame"]["context"].update(snapshot_seq=11, sample_ms=13000)
        new["frame"]["grants"] = new["frame"]["grants"][:1]  # only slot 1, not authorized locally
        self.state.receive(new)
        self.assert_lease(True)
        field = (await self.call(FIELD))["data"]
        self.assertEqual(field["grants"], [])
        self.assertEqual(await self.call(MOVE), error("stale"))
        action = dict(MOVE, arguments=dict(MOVE["arguments"], context=field["context"]))
        self.assertEqual(await self.call(action), error("not_granted"))
        self.assertTrue(all(m["type"] == "lease" for m in self.sent))

    async def test_reconnect_does_not_make_previous_frame_fresh(self):
        self.now = 3
        self.state.disconnect()
        session = "c" * 32
        self.state.connect(session, self)
        self.assertEqual(await self.call(FIELD), error("unavailable"))
        self.assertEqual(await self.call(MOVE), error("session_changed"))
        self.now += 2.01
        self.assert_lease(False)
        new = deepcopy(DATA["frames"]["high"])
        new["frame"]["context"]["session_id"] = session
        self.state.receive(new)
        self.assert_lease(True)
        self.assertEqual((await self.call(FIELD))["data"]["context"], new["frame"]["context"])
        self.assertEqual(await self.call(READS[-1]), error("session_changed"))
