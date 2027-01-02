"""A real VoiceHost with a fake clock, fake provider and public synthetic replies."""
import asyncio
import json

from agent.role import Role, cast, position
from agent.voice_scout import choices
from agent.voice_semantics import candidates
from harness._acp import prompt, resolve
from test_role_host import A2
from test_role_tactics import receipt
from test_voice_role import VoiceFixture
from test_voice_tactical_host import quiet_field


ROLE = Role((2,), "C", tactical=True)
SCOUT = position("scout", 16, 0)
RECALL = {"action": "recall"}


def scene():
    field = quiet_field()
    field["abilities"].update(formation=True, scout=True)
    field["player"].update(enemy_id=None, heading_deg=0)
    field["contacts"].clear()
    field["party"][0].update(order_enemy_id=None)
    field["party"][1].update(exclusive=True, native_combat=True, occupancy="free",
                              combat_order="free", navigation="none", distance_m=1,
                              pos=dict(x=0, y=0, z=-1))
    return field


class ScoutHost(VoiceFixture):
    async def launch(self, *answers, field=None, role=ROLE, conversation="B"):
        await self.begin(*answers, field=field or scene(), role=role, semantic=True,
                         local_commands=True, conversation=conversation, allow_speech_provider=True)
        await self.tick()

    async def move(self, count=5, *, dx=0, dz=.75, dt=.25, distance=None, heading=0):
        for _ in range(count):
            self.advance(dt)
            field = self.tools.field
            player = field["player"]
            player.update(action="moving" if dx or dz else "idle", heading_deg=heading)
            p = player["pos"]
            p.update(x=p["x"] + dx, z=p["z"] + dz)
            actor = field["party"][1]
            if distance is not None:
                actor["pos"].update(x=p["x"], z=p["z"] - distance)
            a = actor["pos"]
            actor["distance_m"] = ((p["x"] - a["x"])**2 + (p["z"] - a["z"])**2)**.5
            await self.tick()

    async def test_only_a_model_selected_one_shot_can_be_written(self):
        for choice in choices():
            with self.subTest(plan=choice["plan"]):
                await self.launch(choice)
                await self.move(4)
                self.assertFalse(self.inputs or self.tools.writes)
                await self.move(1)
                await self.tick(3)
                req, = self.inputs
                self.assertEqual((req["source"], req["text"], req["budget_ms"]), ("event", "", 4000))
                self.assertFalse(req["view"]["can_speak"])
                self.assertEqual(req["view"]["actions"], [SCOUT, position("scout", 12, -3),
                                                         position("scout", 12, 3)])
                self.assertNotIn('"pos"', json.dumps(req))
                self.assertNotIn("heading_deg", json.dumps(req))
                message = prompt(req)
                self.assertIn("前探一次", message)
                self.assertNotIn("无需重新跟随", message)
                self.assertNotIn('"offset"', message)
                for key, item in zip(json.loads(message.splitlines()[-1])["picks"], choices()):
                    self.assertEqual(resolve(req, {"pick": key}), item)
                    with self.assertRaises(ValueError):
                        resolve(req, {"pick": key, "offset": [12, 0]})
                write, = self.tools.writes
                self.assertEqual(write["tool"], "position")
                self.assertEqual(write["arguments"]["plan"], choice["plan"])
                self.assertEqual(write["arguments"]["ttl_ms"], 8000)
                self.assertEqual(write["arguments"]["targets"], [A2])
                self.assertFalse(self.out("say"))
                await self.host.close()

    async def test_silence_and_invalid_replies_do_not_dispatch_or_prompt_again(self):
        for answer in ({}, RECALL, position("once", 16), position("scout", 12),
                       SCOUT | {"slots": [2]}, SCOUT | {"say": "我先去看看。"}):
            with self.subTest(reply=answer):
                await self.launch(answer, {})
                await self.move(10, distance=2)
                self.assertEqual(len(self.inputs), 1)
                self.assertFalse(self.tools.writes or self.out("say"))
                self.advance(27)
                await self.tick()
                await self.move(5, distance=2)
                self.assertEqual(len(self.inputs), 1)
                await self.move(5, distance=2)
                self.assertEqual(len(self.inputs), 2)
                self.assertFalse(self.tools.writes)
                await self.host.close()

    async def test_no_movement_from_idle_chat_backpedaling_or_turns(self):
        await self.launch({}, {}, conversation="C")
        await self.move(7, dz=0)
        await self.move(7, dz=-.6, distance=2)
        await self.move(7, dx=.75, dz=0, distance=2)
        for i in range(8):
            await self.move(1, distance=2, heading=(i % 2) * 60)
        self.assertFalse(self.inputs)
        self.start_turn("free")
        self.host.feed(self.event("final", text="这附近看起来真安静。"))
        await self.tick(4)
        self.assertEqual(self.inputs[0]["source"], "free")
        self.assertFalse(any(a in choices() for a in self.inputs[0]["view"]["actions"]))
        self.advance(61)
        await self.move(1, dz=0)
        await self.tick(3)
        self.assertEqual(self.inputs[1]["view"]["actions"], [])
        self.assertFalse(self.tools.writes)

    async def test_actor_control_capabilities_and_existing_orders_are_required(self):
        for change in (
                lambda f: f["abilities"].pop("scout"),
                lambda f: f["abilities"].update(position=False),
                lambda f: f["party"][1].update(combat_order="cease"),
                lambda f: f["party"][1].update(combat_order="retreat"),
                lambda f: f["party"][1].update(exclusive=False),
                lambda f: f["party"][1].update(native_combat=False),
                lambda f: f["party"][1].update(task_id="ongoing"),
                lambda f: f["party"][1].update(occupancy="animation"),
                lambda f: f["party"][1].update(formation=dict(forward_m=15, right_m=0, state="paused")),
                lambda f: f["player"].update(damage=5, damage_age_ms=200)):
            f = scene()
            change(f)
            await self.launch(SCOUT, field=f)
            await self.move(distance=2)
            await self.tick(3)
            self.assertFalse(self.inputs or self.tools.writes)
            await self.host.close()
        await self.launch(SCOUT, role=Role((2,), "A", tactical=True))
        await self.move()
        await self.tick(3)
        self.assertFalse(self.inputs or self.tools.writes)
        self.assertFalse(any(a in choices() for a in candidates(ROLE, scene(), {}, [], False, text="去前面看看")))

    async def test_changing_direction_lock_actor_or_authority_prevents_a_late_write(self):
        for change in ("turn", "lock", "stance", "distance", "revoke", "passive", "cease", "expired"):
            with self.subTest(change=change):
                answer = asyncio.Future()
                await self.launch(answer)
                await self.move()
                self.assertEqual(self.inputs[0]["view"]["actions"], choices())
                actor = self.tools.field["party"][1]
                if change == "turn":
                    self.tools.field["player"]["heading_deg"] = 60
                elif change == "lock":
                    self.tools.field["contacts"] = quiet_field()["contacts"]
                    self.tools.field["player"]["enemy_id"] = "E1"
                elif change == "stance":
                    actor["formation"] = dict(forward_m=15, right_m=0, state="holding")
                elif change == "distance":
                    actor["distance_m"] = 13
                elif change == "revoke":
                    self.tools.field["grants"] = []
                elif change == "passive":
                    self.start_turn("free")
                elif change == "cease":
                    actor["combat_order"] = "cease"
                elif change == "expired":
                    await self.move(16, distance=2)
                if not answer.done():
                    answer.set_result(SCOUT)
                await self.tick(2)
                self.assertFalse(self.tools.writes)
                await self.host.close()

    async def test_short_stop_is_allowed_but_waiting_and_lag_are_bounded(self):
        for idle_count, allowed in ((2, True), (5, False)):
            answer = asyncio.Future()
            await self.launch(answer)
            await self.move()
            await self.move(2, distance=11)
            await self.move(idle_count, distance=11, dz=0)
            if not answer.done():
                answer.set_result(SCOUT)
            await self.tick(3)
            self.assertEqual(bool(self.tools.writes), allowed)
            await self.host.close()

    async def test_tentative_room_noise_never_commits_or_cancels_a_valid_scout(self):
        for when in ("walking", "thinking"):
            with self.subTest(when=when):
                answer = asyncio.Future()
                await self.launch(answer)
                await self.move(3 if when == "walking" else 5, distance=2)
                self.start_turn("free")
                answer.set_result(SCOUT)
                await self.move(3, distance=2)
                self.assertFalse(self.tools.writes)
                self.assertEqual(len(self.inputs), int(when == "thinking"))
                self.assertTrue(self.host.feed(self.event("abort")))
                await self.move(1, distance=2)
                await self.tick(3)
                self.assertEqual(len(self.inputs), 1)
                self.assertEqual([w["arguments"]["plan"] for w in self.tools.writes], [SCOUT["plan"]])
                self.assertNotIn("scout changed", self.out("discard"))
                await self.host.close()

    async def test_noise_cannot_mask_a_real_turn_lock_lease_loss_or_deadline(self):
        for reason in ("turn", "lock", "control", "late"):
            with self.subTest(reason=reason):
                answer = asyncio.Future()
                await self.launch(answer)
                await self.move(5, distance=2)
                self.start_turn("free")
                answer.set_result(SCOUT)
                if reason == "lock":
                    self.tools.field["player"]["enemy_id"] = "E1"
                if reason == "control":
                    self.tools.field["grants"] = []
                await self.move(17 if reason == "late" else 1, distance=2,
                                heading=120 if reason == "turn" else 0)
                self.assertFalse(self.tools.writes)
                self.host.feed(self.event("abort"))
                await self.tick(3)
                self.assertFalse(self.tools.writes)
                self.assertIsNone(self.host.turn)
                await self.host.close()

    async def test_route_continues_during_noise_and_rechecks_before_dispatch(self):
        for scenario in ("noise", "redirect", "turn"):
            with self.subTest(scenario=scenario):
                f = scene()
                f["abilities"]["travel_heading"] = True
                f["player"].update(travel_heading_deg=0, action="moving")
                answer = asyncio.Future()
                await self.launch(answer, RECALL, field=f)
                await self.move(2, distance=2, heading=-80)
                self.assertEqual(self.inputs[0]["view"]["actions"], choices())
                self.start_turn("free")
                answer.set_result(SCOUT)
                if scenario == "turn":
                    self.tools.field["player"]["travel_heading_deg"] = 95
                await self.move(2, distance=2, heading=60)
                self.assertFalse(self.tools.writes)
                if scenario == "redirect":
                    self.assertTrue(self.host.feed(self.event("final", text="回来")))
                else:
                    self.assertTrue(self.host.feed(self.event("abort")))
                await self.tick(4)
                expected = {"noise": ["position"], "redirect": ["move"], "turn": []}
                self.assertEqual([w["tool"] for w in self.tools.writes], expected[scenario])
                if scenario == "noise":
                    self.assertEqual(len(self.inputs), 1)
                    chosen, = [row for row in self.out("scout") if row["stage"] == "chosen"]
                    self.assertEqual(chosen["lead_m"], -2)
                await self.host.close()

    async def test_automatic_recall_does_not_block_initial_walk(self):
        f = scene()
        f["party"][1].update(distance_m=14, pos=dict(x=0, y=0, z=-14))
        await self.launch(RECALL, SCOUT, field=f)
        key = self.tools.writes[0]["arguments"]["request_id"]
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "completed", "arrived", 2))
        await self.tick(3)
        await self.move(10, distance=2)
        self.assertEqual([w["tool"] for w in self.tools.writes], ["move", "position"])
        self.assertLess(self.ms, 6000)

    async def test_arrival_ahead_is_not_immediate_separation(self):
        await self.launch(SCOUT, RECALL)
        await self.move()
        await self.tick(2)
        key = self.tools.writes[0]["arguments"]["request_id"]
        self.tools.field["party"][1].update(task_id=key, occupancy="position", native_combat=False,
                                           distance_m=11, pos=dict(x=0, y=0, z=15))
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "running", "moving", 2))
        await self.tick(3)
        self.assertEqual(len(self.inputs), 1)
        self.tools.field["party"][1].update(task_id=None, occupancy="free", native_combat=True,
                                           distance_m=16, pos=dict(x=0, y=0, z=19.75))
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "completed", "arrived", 3))
        await self.tick(4)
        await self.move(1, dz=0, dt=9)
        await self.tick(3)
        self.assertEqual(len(self.inputs), 1)
        await self.move(1, dz=0, dt=12)
        await self.tick(3)
        self.assertEqual([w["tool"] for w in self.tools.writes], ["position", "move"])

    async def test_new_player_command_wins_and_preserves_explicit_recall_cooldown(self):
        answer = asyncio.Future()
        await self.launch(answer, RECALL, SCOUT)
        await self.move()
        self.start_turn("free")
        self.host.feed(self.event("final", text="回来"))
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        await self.tick(5)
        await self.move(10, distance=2)
        self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])
        self.assertEqual(len(self.inputs), 2)

    async def start_leg(self, *answers):
        await self.launch(SCOUT, *answers)
        await self.move()
        await self.tick(2)
        key = self.tools.writes[0]["arguments"]["request_id"]
        self.tools.field["party"][1].update(task_id=key, occupancy="position", native_combat=False,
                                            navigation="approaching")
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "running", "moving", 2))
        await self.tick(3)
        return key

    async def test_confirmed_scout_yields_to_low_health_without_waiting_for_cooldown(self):
        await self.start_leg(cast(101, "player"))
        self.tools.field["player"]["hp"] = 280
        self.tools.events("player_low_hp")
        await self.tick(4)
        self.assertIn(cast(101, "player"), self.inputs[-1]["view"]["actions"])
        self.assertEqual([w["tool"] for w in self.tools.writes], ["position", "cast"])
        self.assertFalse(self.out("say"))

    async def test_player_formation_can_replace_a_confirmed_scout(self):
        plan = position("formation", 0, 3)
        await self.start_leg(plan)
        self.start_turn("free")
        self.host.feed(self.event("final", text="保持在我右边三米"))
        await self.tick(4)
        self.assertEqual(self.inputs[-1]["view"]["actions"], [plan])
        self.assertEqual([w["arguments"]["plan"] for w in self.tools.writes], [SCOUT["plan"], plan["plan"]])

    async def test_interruption_is_not_arrival_and_does_not_launch_a_second_probe(self):
        key = await self.start_leg(RECALL)
        self.tools.field["party"][1].update(task_id=None, occupancy="free", native_combat=True,
                                            navigation="none", distance_m=10, pos=dict(x=0, y=0, z=13.75))
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "failed", "interrupted", 3))
        await self.tick(3)
        self.advance(3)
        await self.tick(4)
        self.assertEqual(self.inputs[-1]["view"]["actions"], [RECALL])
        self.assertEqual([w["tool"] for w in self.tools.writes], ["position", "move"])
