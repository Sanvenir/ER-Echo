"""Bridge-local Agent 1.2 history against the original synthetic M1 frames."""
import asyncio
from copy import deepcopy
import json
import unittest

from bridge.agent_contract import error, success, valid
from bridge.agent_state import Bridge
from test_bridge_traces import CASES, DATA, HELLO, MOVE


ACK = next(s["receive"][0] for s in CASES["recall"] if s.get("send"))
MOVING, ARRIVED = [s["receive"] for s in CASES["recall"] if set(s) == {"receive"}]
QUERY = dict(tool="get_actor", arguments=dict(request_id="recall_1"))


def history(limit=64):
    return dict(tool="get_history", arguments=dict(limit=limit))


class BattleHistory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.writer = []
        self.owner = object()
        self.state = Bridge((1, 2), clock=lambda: 0)
        self.state.attach(self.owner)
        self.state.connect(HELLO["session_id"], self, contract="1.2")

    def write(self, raw):
        msg = json.loads(raw)
        if msg["type"] != "lease":
            self.writer.append(msg)

    async def exchange(self, call, response):
        pending = asyncio.create_task(self.state.call(self.owner, call))
        await asyncio.sleep(0)
        self.assertEqual(len(self.writer), 1)
        self.assertEqual(self.writer.pop()["type"], "query" if call == QUERY else "command")
        self.state.receive(response)
        self.assertEqual(await pending, success(response["receipt"]))

    async def entries(self, limit=64, client=None):
        output = await self.state.call(client or self.owner, history(limit))
        self.assertTrue(output["ok"], output)
        self.assertTrue(valid("get_historyOutput", output))
        self.assertFalse(self.writer, "Reading history must not query or command the DLL")
        rows = output["data"]["entries"]
        self.assertLessEqual(len(rows), limit)
        self.assertEqual(rows, sorted(rows, key=lambda item: item["sample_ms"]))
        for row in rows:
            self.assertEqual(set(row), {"sample_ms", "slot", "kind", "code", "request_id"})
        return rows

    async def test_rolling_tail_and_actor_events(self):
        self.state.receive(DATA["frames"]["high"])
        self.state.receive(DATA["frames"]["low"])
        self.state.receive(DATA["frames"]["replacement"])
        repeated = deepcopy(DATA["frames"]["replacement"])
        repeated["frame"]["context"].update(snapshot_seq=12, sample_ms=10200)
        self.state.receive(repeated)
        expected = [
            dict(sample_ms=ms, slot=slot, kind=name, code=name, request_id=None)
            for ms, slot, name in ((10000, 0, "player_low_hp"), (10050, 2, "gone"),
                                   (10100, 2, "summoned"))
        ]
        self.assertEqual(await self.entries(), expected)
        self.assertEqual(await self.entries(2), expected[-2:])
        self.assertEqual(await self.entries(1), expected[-1:])

    async def test_limit_and_no_synthetic_gap_entries(self):
        self.state.receive(DATA["frames"]["high"])
        for n in range(1, 71):
            msg = deepcopy(DATA["frames"]["low"])
            frame = msg["frame"]
            frame["context"].update(snapshot_seq=n+10, sample_ms=10000+n)
            frame.update(cursor=n, events=[dict(seq=n, sample_ms=10000+n, kind="hit",
                                                subject=None, request_id=None)])
            self.state.receive(msg)
        self.assertEqual([e["sample_ms"] for e in await self.entries(64)], list(range(10007, 10071)))
        for limit in (0, -1, 65, True, 1.0):
            self.assertEqual(await self.state.call(self.owner, history(limit)), error("invalid"))
        self.assertFalse(self.writer)

    async def test_receipt_replay_and_private_events(self):
        self.state.receive(DATA["frames"]["low"])
        await self.exchange(MOVE, ACK)
        await self.exchange(QUERY, ACK)
        self.state.receive(MOVING)
        self.state.receive(ACK)
        self.state.receive(ARRIVED)
        self.state.receive(ARRIVED)
        self.state.receive(MOVING)
        self.state.receive(DATA["frames"]["arrived"])
        self.assertEqual(await self.state.call(self.owner, MOVE), success(ARRIVED["receipt"]))
        rows = await self.entries()
        actions = [e for e in rows if e["kind"] == "move"]
        self.assertCountEqual([e["code"] for e in actions], ["queued", "moving", "arrived"])
        self.assertTrue(all(e["slot"] == 2 and e["request_id"] == "recall_1" for e in actions))
        self.assertEqual([e for e in rows if e["kind"] == "result_changed"], [
            dict(sample_ms=11000, slot=2, kind="result_changed", code="result_changed",
                 request_id="recall_1")])
        observer = await self.entries(client=object())
        self.assertTrue(all(e["request_id"] is None and e["kind"] == "player_low_hp" for e in observer))

    async def test_batch_revisions_only_record_changed_rows(self):
        self.state.receive(DATA["frames"]["batch"])
        _, partial, final = CASES["partial"]
        await self.exchange(partial["call"], partial["receive"][0])
        self.state.receive(final["receive"])
        self.state.receive(final["receive"])
        rows = [r for r in await self.entries() if r["request_id"] == "pair_1"]
        self.assertCountEqual([(r["kind"], r["slot"], r["code"]) for r in rows], [
            ("gesture", 1, "busy"), ("gesture", 2, "animation_started"),
            ("gesture", 2, "animation_finished")])

    async def test_owner_change_excludes_old_tail_and_late_receipt(self):
        self.state.receive(DATA["frames"]["low"])
        await self.exchange(MOVE, ACK)
        self.state.detach(self.owner)
        self.owner = object()
        self.state.attach(self.owner)
        self.state.receive(ARRIVED)
        msg = deepcopy(DATA["frames"]["arrived"])
        frame = msg["frame"]
        frame["context"]["control_seq"] += 2
        frame["cursor"] = 3
        frame["events"].append(dict(seq=3, sample_ms=11000, kind="hit", subject=None, request_id=None))
        self.state.receive(msg)
        self.assertEqual(await self.entries(), [
            dict(sample_ms=11000, slot=0, kind="hit", code="hit", request_id=None)])

    async def test_world_and_session_change_reset_ledger_and_cursor(self):
        self.state.receive(DATA["frames"]["low"])
        await self.exchange(MOVE, ACK)
        self.state.receive(DATA["frames"]["new_world"])
        self.state.receive(ARRIVED)
        self.assertEqual(await self.entries(), [])
        msg = deepcopy(DATA["frames"]["low"])
        msg["frame"]["context"].update(world_id="W2", snapshot_seq=12, sample_ms=10200, control_seq=4)
        msg["frame"]["events"][0].update(sample_ms=10200, kind="hit")
        self.state.receive(msg)
        self.assertEqual([r["kind"] for r in await self.entries()], ["hit"])
        self.state.disconnect()
        self.state.connect("a"*32, self, contract="1.2")
        fresh = deepcopy(DATA["frames"]["low"])
        fresh["frame"]["context"]["session_id"] = "a"*32
        self.state.receive(fresh)
        self.assertEqual([r["kind"] for r in await self.entries()], ["player_low_hp"])
