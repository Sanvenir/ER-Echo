"""Real route information is local. Only scoped, simulated model picks can move."""
import asyncio
import json
import unittest

from agent.voice_scout import Scout, choices
from agent.voice_tactics import Tactics
from test_role_host import A2
from test_role_tactics import receipt
from test_voice_role import VoiceFixture
from test_voice_scout import ROLE, SCOUT, RECALL, scene


def walking():
    field = scene()
    field["abilities"]["travel_heading"] = True
    field["player"].update(heading_deg=-90, travel_heading_deg=0, action="moving")
    return field


def relative(field, forward, right=0):
    actor, player = field["party"][1], field["player"]
    actor.update(distance_m=(forward ** 2 + right ** 2) ** .5,
                 pos=dict(x=player["pos"]["x"] + right, y=0, z=player["pos"]["z"] + forward))
    return actor


def step(field, delta=.6, dt=300):
    field["context"]["sample_ms"] += dt
    field["context"]["snapshot_seq"] += 1
    field["player"]["pos"] = dict(field["player"]["pos"], z=field["player"]["pos"]["z"] + delta)


class Travel(unittest.TestCase):
    def test_tiny_steps_are_cumulative_without_responding_to_stationary_jitter(self):
        for motion, expected in ((.032, True), (0, False), (.001, False)):
            field, tactics = walking(), Tactics()
            field["player"]["action"] = "unknown"
            for frame in range(25):
                step(field, delta=motion, dt=16)
                tactics.scout.observe(field, frame * 16)
            self.assertEqual(tactics.scout_reason(field, [A2], 384) is None, expected)

    def test_missing_or_unsupported_route_never_falls_back_to_look(self):
        for absent in (True, False):
            field = walking()
            if absent:
                del field["player"]["travel_heading_deg"]
            else:
                field["player"]["travel_heading_deg"] = None
            field["player"]["heading_deg"] = 0
            tactics = Tactics()
            for i in range(8):
                step(field)
                tactics.scout.observe(field, i * 300)
                self.assertEqual(tactics.scout_reason(field, [A2], i * 300), "route")
            field["abilities"].pop("travel_heading")
            for i in range(8, 15):
                step(field)
                tactics.scout.observe(field, i * 300)
            self.assertIsNone(tactics.scout_reason(field, [A2], 4200))

    def test_repeated_look_changes_are_not_route_changes_or_new_samples(self):
        field, tactics = walking(), Tactics()
        scout = tactics.scout
        scout.observe(field, 0)
        for heading in (170, -120, 65, 0):
            field["player"]["heading_deg"] = heading
            scout.observe(field, 150)
        self.assertEqual(tactics.scout_reason(field, [A2], 150), "route")
        step(field)
        scout.observe(field, 300)
        self.assertIsNone(tactics.scout_reason(field, [A2], 300))
        scout.invited(300)
        field["player"]["heading_deg"] = 180
        step(field)
        scout.observe(field, 600)
        self.assertIsNone(tactics.scout_reason(field, [A2], 600, returning=True))
        scout.observe(field, 1300)
        self.assertEqual(tactics.scout_reason(field, [A2], 1300, returning=True), "stale")

    def test_known_dll_safety_conditions_are_checked_before_an_invitation(self):
        field, tactics = walking(), Tactics()
        actor = field["party"][1]
        actor["hp"] = actor["max_hp"] // 2
        self.assertEqual(tactics.scout_reason(field, [A2], 0), "danger")
        actor["hp"] += 1
        field["player"]["hp"] = 500
        self.assertEqual(tactics.scout_reason(field, [A2], 0), "danger")
        field["player"]["hp"] += 1
        field["perception"] = "open"
        field["contacts"] = [dict(enemy_id="E1", hp=1, source="unconfirmed",
                                  pos=dict(x=0, y=0, z=-10), distance_m=10)]
        self.assertEqual(tactics.scout_reason(field, [A2], 0), "danger")
        field["contacts"][0].update(pos=dict(x=0, y=0, z=11), distance_m=11)
        self.assertTrue(tactics.scout_safe(field, [A2], 0))
        actor["formation"] = {"state": "paused"}
        self.assertEqual(tactics.scout_reason(field, [A2], 0), "formation")

    def test_recall_is_offered_for_real_separation_and_grace_is_finite(self):
        for forward, side, grace in ((16, 0, 20000), (0, 11, 6000), (-2, 9, 6000),
                                     (-8, 0, 0), (-4, 8, 0), (22, 0, 0), (0, 13, 0)):
            with self.subTest(forward=forward, side=side):
                field, tactics = walking(), Tactics()
                actor = relative(field, forward, side)
                self.assertAlmostEqual(tactics.scout.lead_m(field, actor), forward)
                self.assertEqual(tactics.travel(field, [A2], 0), not grace)
                if grace:
                    self.assertEqual(tactics.options([RECALL], field, [A2], grace - 1), [])
                self.assertEqual(tactics.options([RECALL], field, [A2], grace), [RECALL])
                self.assertEqual(tactics.options([RECALL], field, [A2], grace + 5000), [RECALL])
                actor["formation"] = {"state": "holding"}
                self.assertFalse(tactics.travel(field, [A2], grace + 9000))

    def test_route_turn_detects_lag_and_arrival_can_use_trip_heading_during_a_stop(self):
        field, tactics = walking(), Tactics()
        scout = tactics.scout
        scout.observe(field, 0)
        step(field)
        scout.observe(field, 300)
        scout.invited(300)
        scout.dispatched()
        actor = relative(field, 16)
        scout.arrived(3000)
        field["player"].pop("travel_heading_deg")
        field["player"].update(heading_deg=180, action="idle")
        self.assertEqual(scout.lead_m(field, actor), 16)
        self.assertFalse(tactics.travel(field, [A2], 4000))
        field["context"]["sample_ms"] += 11000
        self.assertIsNone(scout.lead_m(field, actor))
        field["player"].update(travel_heading_deg=180, action="moving")
        self.assertAlmostEqual(scout.lead_m(field, actor), -16)
        self.assertTrue(tactics.travel(field, [A2], 4300))
        field["player"].update(travel_heading_deg=0)
        self.assertTrue(tactics.travel(field, [A2], 25000))

    def test_first_check_after_arrival_does_not_extend_the_grace_period(self):
        field, tactics = walking(), Tactics()
        tactics.scout.observe(field, 0)
        tactics.scout.arrived(1000)
        self.assertFalse(tactics.travel(field, [A2], 1100))
        relative(field, 16)
        self.assertFalse(tactics.travel(field, [A2], 20000))
        self.assertTrue(tactics.travel(field, [A2], 21000))

    def test_retry_after_passive_cancellation_is_bounded(self):
        scout, field = Scout(), walking()
        actor = field["party"][1]
        for at in (0, 11000, 22000):
            if at:
                step(field, delta=0, dt=10700)
            scout.observe(field, at)
            step(field)
            scout.observe(field, at + 300)
            self.assertTrue(scout.ready(actor, at + 300))
            scout.invited(at + 300)
            scout.aborted(at + 500)
            self.assertEqual(scout.next_invitation, at + 10500)
        self.assertEqual(scout.reason(actor, 36000), "budget")
        self.assertEqual(scout.reason(actor, 60400), "stale")
        scout.declined(61000)
        self.assertEqual(scout.next_invitation, 91000)
        scout.failed(90000)
        self.assertEqual(scout.next_invitation, 102000)
        scout.arrived(103000)
        self.assertEqual(scout.next_invitation, 133000)


class TravelHost(VoiceFixture):
    async def start_walk(self, answer):
        await self.begin(answer, field=walking(), role=ROLE, semantic=True, local_commands=True,
                         conversation="B", allow_speech_provider=True)
        await self.tick()
        self.advance(.3)
        self.tools.field["player"]["pos"]["z"] += .8
        await self.tick()
        self.assertEqual(self.inputs[0]["view"]["actions"], choices())
        self.assertNotIn("heading_deg", json.dumps(self.inputs[0]))

    async def test_turn_while_deciding_does_not_dispatch_even_after_turning_back(self):
        answer = asyncio.Future()
        await self.start_walk(answer)
        self.advance(.1)
        self.tools.field["player"]["travel_heading_deg"] = 75
        await self.tick()
        self.tools.field["player"]["travel_heading_deg"] = 0
        if not answer.done():
            answer.set_result(SCOUT)
        await self.tick(3)
        self.assertFalse(self.tools.writes)
        self.assertEqual(self.host._tactics.scout.next_invitation, self.ms + 10000)
        self.assertTrue(any(d["reason"] == "turn" for d in self.out("scout")))

    async def test_model_can_choose_during_a_short_stop_without_repeating_a_failed_leg(self):
        answer = asyncio.Future()
        await self.start_walk(answer)
        self.tools.field["player"].update(heading_deg=180, action="idle")
        for _ in range(3):
            self.advance(.25)
            await self.tick()
        self.tools.answers.append(receipt([A2], "failed", "interrupted"))
        answer.set_result(SCOUT)
        await self.tick(4)
        self.assertEqual([w["arguments"]["plan"] for w in self.tools.writes], [SCOUT["plan"]])
        self.assertEqual(self.host._tactics.scout.next_invitation, self.ms + 12000)
        self.assertEqual(len(self.inputs), 1)
