"""Agent 1.1 visibility, identity and dispatch invariants. No sockets or game."""
import asyncio
from copy import deepcopy
import json
import unittest

from bridge.agent_contract import error, success
from bridge.agent_state import Bridge
from test_bridge_traces import DATA, FIELD, HELLO


def snapshot(seq=10, perception="shared", world="W1"):
    msg = deepcopy(DATA["frames"]["batch"])
    frame = msg["frame"]
    frame["context"].update(snapshot_seq=seq, sample_ms=10000 + (seq - 10) * 100, world_id=world)
    frame["perception"] = perception
    frame["abilities"].update(focus=True, position=True)
    for actor in [frame["player"], *frame["party"]]:
        actor.update(stamina=None, max_stamina=100, heading_deg=None, enemy_id="T71",
                     attacker_id="T32", damage=18, damage_age_ms=200)
    frame["party"][0].update(order_enemy_id="T89", heading_deg=-45)
    frame["party"][1].update(enemy_id="T32", attacker_id="T89", order_enemy_id="T71")
    base = dict(frame["candidates"][0], bearing_deg=None, height_m=None, boss=None,
                engaged_by=[], attacking=None)
    # Hidden first, to expose allocating E numbers before applying perception.
    frame["candidates"] = [
        dict(base, ref="T32", source="unconfirmed"),
        dict(base, ref="T71", source="player_lock", bearing_deg=20, height_m=-1.5, boss=False),
        dict(base, ref="T89", source="party_contact", engaged_by=[2], attacking=0),
    ]
    return msg


def focus(view, enemy="E1", key="focus_1", mode="force"):
    policy = dict(mode=mode, enemy_id=enemy, protect=20, assist=50, finish=0, spread=5,
                  hold_ms=800, chase_m=20)
    return dict(tool="focus", arguments=dict(request_id=key, context=view["context"],
                targets=[view["grants"][1]], ttl_ms=3000, policy=policy))


def position(view):
    plan = dict(mode="follow", forward_m=-3, right_m=4, near_m=2, far_m=5, chase_m=10)
    return dict(tool="position", arguments=dict(request_id="formation", context=view["context"],
                targets=view["grants"][::-1], ttl_ms=3000, plan=plan))


def result(call, revision, *statuses):
    args = call["arguments"]
    outcomes = [dict(target=t, state=s, code=c)
                for t, (s, c) in zip(args["targets"], statuses, strict=True)]
    return dict(v=2, type="result", session_id=HELLO["session_id"],
                receipt=dict(request_id=args["request_id"], revision=revision, outcomes=outcomes))


class TacticalState(unittest.IsolatedAsyncioTestCase):
    async def test_cease_needs_idle_native_combat_on_original_and_latest_frame(self):
        old = await self.observe(snapshot())
        call = position(old)
        call["arguments"]["plan"].update(mode="cease", forward_m=0, right_m=0)
        call["arguments"]["targets"] = [old["grants"][1]]
        self.assertEqual(await self.call(call), error("unsupported"))
        native = snapshot(11)
        native["frame"]["party"][1]["native_combat"] = True
        live = await self.observe(native)
        self.assertEqual(await self.call(call), error("unsupported"))
        call["arguments"]["context"] = live["context"]
        blocked = snapshot(12)
        blocked["frame"]["party"][1].update(native_combat=True, task_id="newer")
        await self.observe(blocked)
        self.assertEqual(await self.call(call), error("unsupported"))
        self.assertFalse(self.out)
        latest = snapshot(13)
        latest["frame"]["party"][1]["native_combat"] = True
        call["arguments"]["context"] = (await self.observe(latest))["context"]
        await self.submit(call, result(call, 1, ("running", "holding")))

    def setUp(self):
        self.now = 0
        self.owner = object()
        self.out = []
        self.connect("shared")

    def connect(self, mode):
        self.state = Bridge((1, 2), perception=mode, clock=lambda: self.now)
        self.state.attach(self.owner)
        self.state.connect(HELLO["session_id"], self, contract="1.1")
        self.out.clear()

    def write(self, raw):
        self.out.append(json.loads(raw))

    async def call(self, call):
        return await self.state.call(self.owner, call)

    async def observe(self, msg):
        self.state.receive(msg)
        return (await self.call(FIELD))["data"]

    async def submit(self, call, reply):
        pending = asyncio.create_task(self.call(call))
        await asyncio.sleep(0)
        if pending.done():
            self.fail(f"rejected before dispatch: {pending.result()}")
        self.assertEqual(len(self.out), 1)
        wire = self.out.pop()
        self.assertEqual(wire["type"], "command")
        self.state.receive(reply)
        self.assertEqual(await pending, success(reply["receipt"]))
        return wire["call"]

    async def test_all_player_and_actor_refs_use_only_current_visible_contacts(self):
        for mode, ids in (("party", (None, None, None)), ("shared", ("E1", None, "E2")),
                          ("open", ("E2", "E1", "E3"))):
            with self.subTest(mode=mode):
                self.connect(mode)
                field = await self.observe(snapshot(perception=mode))
                lock, hidden, contact = ids
                self.assertEqual([c["enemy_id"] for c in field["contacts"]],
                                 [v for v in (hidden, lock, contact) if v])
                player = field["player"]
                self.assertEqual((player["enemy_id"], player["attacker_id"]), (lock, hidden))
                self.assertIsNone(player["heading_deg"])
                self.assertIsNone(player["stamina"])
                self.assertEqual(player["damage"], 18)
                for actor, expected in zip(field["party"], [(lock, hidden, contact),
                                                             (hidden, contact, lock)]):
                    lookup = dict(tool="get_actor", arguments=dict(target=actor["target"]))
                    self.assertEqual((await self.call(lookup))["data"]["actor"], actor)
                    self.assertEqual((actor["enemy_id"], actor["attacker_id"],
                                      actor["order_enemy_id"]), expected)
                self.assertNotRegex(json.dumps(field), r'T71|T32|T89|"ref"|"candidates"')
                if mode == "party":
                    self.assertEqual(await self.call(focus(field)), error("not_found"))
                    self.assertFalse(self.out)

    async def test_hidden_and_missing_candidates_are_indistinguishable(self):
        with_hidden = await self.observe(snapshot())
        self.connect("shared")
        absent = snapshot()
        absent["frame"]["candidates"].pop(0)
        self.assertEqual(await self.observe(absent), with_hidden)
        self.assertEqual(await self.call(focus(with_hidden, "E3")), error("not_found"))
        self.assertFalse(self.out)

    async def test_disappearance_and_rediscovery_require_two_visible_frames(self):
        original = await self.observe(snapshot())
        lost = snapshot(11)
        lost["frame"]["candidates"][1]["source"] = "unconfirmed"
        hidden = await self.observe(lost)
        self.assertEqual([c["enemy_id"] for c in hidden["contacts"]], ["E2"])
        self.assertIsNone(hidden["player"]["enemy_id"])
        self.assertIsNone(hidden["party"][1]["order_enemy_id"])
        self.assertEqual(await self.call(focus(original)), error("not_found"))
        restored = await self.observe(snapshot(12))
        self.assertEqual(restored["contacts"], original["contacts"])
        self.assertEqual(await self.call(focus(hidden, mode="prefer")), error("not_found"))
        self.assertFalse(self.out)
        action = focus(restored, mode="prefer")
        wire = await self.submit(action, result(action, 1, ("running", "targeting")))
        self.assertEqual(wire["arguments"]["policy"]["enemy_id"], "T71")

    async def test_wire_translation_keeps_public_retry_and_receipt_identity(self):
        first = await self.observe(snapshot())
        newer = snapshot(11)
        newer["frame"]["candidates"].reverse()
        await self.observe(newer)
        action = focus(first, "E2")
        public = deepcopy(action)
        ack = result(action, 1, ("running", "targeting"))
        wire = await self.submit(action, ack)
        self.assertEqual(wire["arguments"]["policy"]["enemy_id"], "T89")
        self.assertEqual(action, public)
        self.assertEqual(self.state.requests["focus_1"].call, public)
        self.assertEqual(await self.call(public), success(ack["receipt"]))
        self.assertEqual(await self.call(focus(first, "E1")), error("id_conflict"))
        gone = snapshot(12)
        gone["frame"]["candidates"].pop()
        await self.observe(gone)
        terminal = result(action, 2, ("failed", "target_lost"))
        self.state.receive(terminal)
        self.assertEqual(await self.call(public), success(terminal["receipt"]))
        self.assertFalse(self.out)

    async def test_world_change_restarts_ids_without_retargeting_old_orders(self):
        old = await self.observe(snapshot())
        world = snapshot(11, world="W2")
        world["frame"]["candidates"].reverse()
        new = await self.observe(world)
        self.assertEqual(new["player"]["enemy_id"], "E2")
        self.assertEqual(await self.call(focus(old)), error("world_changed"))
        action = focus(new, key="new")
        wire = await self.submit(action, result(action, 1, ("running", "targeting")))
        self.assertEqual(wire["arguments"]["policy"]["enemy_id"], "T89")

    async def test_weights_send_null_and_position_preserves_per_actor_outcomes(self):
        view = await self.observe(snapshot())
        weighted = focus(view, None, mode="weights")
        wire = await self.submit(weighted, result(weighted, 1, ("running", "tracking")))
        self.assertEqual(wire, weighted)
        formation = position(view)
        ack = result(formation, 1, ("running", "following"), ("failed", "unreachable"))
        self.assertEqual(await self.submit(formation, ack), formation)
        self.state.receive(result(weighted, 2, ("preempted", "superseded")))
        terminal = result(formation, 2, ("expired", "deadline"), ("failed", "unreachable"))
        self.state.receive(terminal)
        lookup = dict(tool="get_actor", arguments=dict(request_id="formation"))
        self.assertEqual(await self.call(lookup), success(terminal["receipt"]))
        self.assertEqual(await self.call(formation), success(terminal["receipt"]))
        self.assertFalse(self.out)

    async def test_invalidated_observations_and_disabled_tools_never_dispatch(self):
        old = await self.observe(snapshot())
        disabled = snapshot(11)
        disabled["frame"]["abilities"].update(focus=False, position=False)
        await self.observe(disabled)
        for make in (focus, position):
            self.assertEqual(await self.call(make(old)), error("unsupported"))
        await self.observe(snapshot(12))
        self.now = 2.1
        for make in (focus, position):
            self.assertEqual(await self.call(make(old)), error("stale"))
        manual = snapshot(13)
        manual["frame"]["control"] = "player"
        manual["frame"]["context"]["control_seq"] += 1
        await self.observe(manual)
        for make in (focus, position):
            self.assertEqual(await self.call(make(old)), error("preempted"))
        self.assertFalse(self.out)
