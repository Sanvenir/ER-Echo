"""Exercise the real decision, revalidation and receipt paths with a synthetic game."""
import asyncio

from agent.role import Role, cast, focus, position
from test_role_host import A2
from test_role_magic import magic
from test_role_tactics import receipt
from test_voice_role import VoiceFixture


def quiet_field():
    f = magic()
    f["player"].update(attacker_id=None, damage=0, damage_age_ms=None)
    f["contacts"] = f["contacts"][:1]
    f["contacts"][0].update(distance_m=22, pos=dict(x=22, y=0, z=0))
    f["party"][0]["enemy_id"] = None
    return f


class TacticalHost(VoiceFixture):
    async def launch(self, *answers, field=None, mode="C"):
        await self.begin(*answers, role=Role((2,), mode, tactical=True), field=field or quiet_field(),
                         local_commands=True, semantic=True, conversation="B",
                         allow_speech_provider=True, spoken_feedback=True)

    async def speak(self, text, source="free"):
        self.start_turn(source)
        self.assertTrue(self.host.feed(self.event("final", text=text)))
        await self.tick(4)

    async def test_select_22m_and_refresh_while_model_decides(self):
        answer = asyncio.Future()
        await self.launch(answer)
        await self.speak("你去把我盯着的那家伙解决一下")
        invitation, = self.inputs
        plan = focus("force", "E1", chase_m=25)
        self.assertIn(plan, invitation["view"]["actions"])
        self.tools.field["contacts"][0]["distance_m"] = 26
        self.advance(2.3)
        answer.set_result(plan | {"say": "我去追。"})
        await self.tick(4)
        write, = self.tools.writes
        self.assertEqual(write["arguments"]["policy"]["chase_m"], 29)
        self.assertEqual(write["arguments"]["targets"], [A2])
        self.assertEqual(write["arguments"]["ttl_ms"], 15000)
        self.assertEqual(write["arguments"]["context"], self.tools.field["context"])

    async def test_direct_f3_also_handles_longer_leash_and_height(self):
        await self.launch()
        await self.speak("二号打这个", "ptt")
        self.assertEqual(self.tools.writes[0]["arguments"]["policy"]["chase_m"], 25)
        self.tools.field["contacts"][0]["pos"]["y"] = 8
        await self.speak("二号打这个", "ptt")
        self.assertEqual(len(self.tools.writes), 1)
        self.assertEqual(self.out("clarify")[-1]["reason"], "height_gap")

    async def test_unreachable_lock_never_permits_a_different_target(self):
        f = magic()
        f["contacts"][0].update(distance_m=43, pos=dict(x=43, y=0, z=0))
        await self.launch(focus("force", "E2"), field=f, mode="A")
        await self.speak("快去打我刚锁定的那个。")
        self.assertEqual(self.inputs[0]["view"]["actions"], [])
        self.assertFalse(self.tools.writes)

    async def test_lock_reference_excludes_preferences_and_other_enemy_spells(self):
        await self.launch(focus("force", "E1"), field=magic(), mode="A")
        await self.speak("帮我收拾瞄着的家伙")
        options = self.inputs[0]["view"]["actions"]
        self.assertIn(focus("force", "E1"), options)
        self.assertTrue(all(a.get("policy", {}).get("mode") == "force"
                            or a.get("spell", {}).get("enemy_id") == "E1" for a in options))
        self.assertEqual(len(self.tools.writes), 1)

    async def test_combat_autonomy_uses_only_known_threats_and_no_background_chatter(self):
        await self.launch(cast(103, "enemy", "E2"), field=magic())
        await self.tick(3)
        request, = self.inputs
        self.assertEqual(request["source"], "event")
        self.assertTrue(request["view"]["tactical"])
        self.assertNotIn(focus("force", "E1"), request["view"]["actions"])
        write, = self.tools.writes
        self.assertEqual(write["arguments"]["spell"]["enemy_id"], "E2")
        self.assertFalse(self.out("feedback"))
        self.tools.events("result_changed", request_id=write["arguments"]["request_id"])
        self.tools.answers.append(receipt([A2], "completed", "effect_observed", 2))
        await self.tick(4)
        self.assertFalse(self.out("feedback"))
        self.assertEqual(len(self.inputs), 1)
        self.assertIn("效果", self.host._feedback.review("刚刚施法了吗", self.ms))

    async def test_stale_threat_and_player_priority(self):
        late = asyncio.Future()
        await self.launch(late, {}, field=magic())
        self.tools.field = quiet_field()
        late.set_result(focus("force", "E2"))
        await self.tick(4)
        self.assertFalse(self.tools.writes)
        await self.speak("等一下，别打了")
        self.tools.field = magic()
        self.advance(6)
        await self.tick(5)
        self.assertEqual(len(self.inputs), 2)
        self.assertFalse(self.tools.writes)

    async def test_stop_can_only_cancel_active_order_and_stops_automatic_pursuit(self):
        f = quiet_field()
        f["party"][1]["native_combat"] = True
        await self.launch(focus("force", "E1", chase_m=25), {"action": "cancel"}, field=f)
        await self.speak("追上我锁定的这个人")
        self.tools.answers.append(receipt([A2], "completed", "cancelled"))
        self.tools.answers.append(receipt([A2], "preempted", "cancelled", 2))
        await self.speak("先别打了")
        self.assertEqual(self.inputs[-1]["view"]["actions"], [{"action": "cancel"}])
        self.assertEqual([r["tool"] for r in self.tools.writes], ["focus", "cancel"])
        self.assertGreater(self.host._tactics.quiet_until, self.ms + 10000)

    async def test_room_native_stop_needs_model_and_uses_in_place_receipts(self):
        f = quiet_field()
        f["party"][1]["native_combat"] = True
        await self.launch({}, position("cease"), field=f)
        await self.speak("先别打了")
        self.assertEqual(self.inputs[-1]["view"]["actions"], [position("cease")])
        self.assertTrue(self.inputs[-1]["view"]["party"][1]["native_combat"])
        self.assertFalse(self.tools.writes)
        self.tools.answers.append(receipt([A2], "running", "holding"))
        await self.speak("二号，先别打了", "wake")
        write, = self.tools.writes
        self.assertEqual(write["arguments"]["plan"], position("cease")["plan"])
        self.assertIn("停手", self.host._feedback.review("刚刚停手了吗", self.ms))
        self.assertGreater(self.host._tactics.quiet_until, self.ms + 10000)
        self.tools.events("result_changed", request_id=write["arguments"]["request_id"])
        self.tools.answers.append(receipt([A2], "expired", "deadline", 2))
        await self.tick(4)
        self.assertIn("结束了", self.host._feedback.review("刚刚停手了吗", self.ms))
        self.assertNotIn("结束", "".join(self.out("feedback")))
        self.assertFalse(self.host._tactics.fallback)

    async def test_direct_ptt_cease_checks_native_permission_and_pending_task(self):
        f = quiet_field()
        await self.launch(field=f, mode="A")
        await self.speak("二号停手", "ptt")
        self.assertFalse(self.tools.writes)
        self.tools.field["party"][1].update(native_combat=True, task_id="other")
        await self.tick(3)
        await self.speak("二号停下", "ptt")
        self.assertFalse(self.tools.writes)
        self.tools.field["party"][1].update(task_id=None)
        await self.tick(3)
        await self.speak("二号停手", "ptt")
        write, = self.tools.writes
        self.assertEqual(write["arguments"]["plan"], position("cease")["plan"])
        self.assertFalse(self.inputs)

    async def test_native_permission_withdrawn_during_model_turn(self):
        f = quiet_field()
        f["party"][1].update(native_combat=True)
        answer = asyncio.Future()
        await self.launch(answer, field=f)
        await self.speak("别追了")
        self.assertEqual(self.inputs[-1]["view"]["actions"], [position("cease")])
        self.tools.field["party"][1]["native_combat"] = False
        answer.set_result(position("cease"))
        await self.tick(4)
        self.assertFalse(self.tools.writes)

    async def test_failure_opens_one_alternative_not_duplicate_or_chain(self):
        await self.launch(focus("force", "E1", chase_m=25), {"action": "recall"})
        self.tools.answers.append(receipt([A2], "failed", "no_progress"))
        await self.speak("追上我锁定的这个人")
        self.tools.answers.append(receipt([A2], "failed", "busy"))
        self.advance(3)
        await self.tick(6)
        self.assertEqual([r["tool"] for r in self.tools.writes], ["focus", "move"])
        self.assertFalse(any(a["action"] == "focus" for a in self.inputs[-1]["view"]["actions"]))
        self.advance(12)
        await self.tick(6)
        self.assertEqual(len(self.inputs), 2)

    async def test_expiring_during_confirmed_combat_can_invite_a_fresh_attack(self):
        plan = focus("force", "E1", chase_m=25)
        await self.launch(plan, plan)
        await self.speak("攻击我锁定的敌人")
        original = self.tools.writes[0]["arguments"]["request_id"]
        self.advance(15.1)
        self.tools.field["contacts"][0].update(engaged_by=[2], attacking=2)
        self.tools.events("result_changed", request_id=original)
        self.tools.answers.append(receipt([A2], "expired", "deadline", 2))
        await self.tick(5)
        self.assertFalse(self.out("feedback"))
        # Once the agent starts a new attack, review must describe that order.
        self.assertIn("还没动手", self.host._feedback.review("刚才追击了吗", self.ms))
        self.assertEqual(self.inputs[-1]["source"], "event")
        self.assertEqual(self.inputs[-1]["view"]["result"][0]["code"], "deadline")
        self.assertIn(plan, self.inputs[-1]["view"]["actions"])
        self.assertEqual(len(self.tools.writes), 2)
        self.assertNotEqual(original, self.tools.writes[-1]["arguments"]["request_id"])

    async def test_another_ally_fighting_does_not_confirm_our_pursuit(self):
        plan = focus("force", "E1", chase_m=25)
        await self.launch(plan, {})
        await self.speak("攻击我锁定的敌人")
        original = self.tools.writes[0]["arguments"]["request_id"]
        self.advance(15.1)
        self.tools.field["contacts"][0].update(engaged_by=[1], attacking=1)
        self.tools.events("result_changed", request_id=original)
        self.tools.answers.append(receipt([A2], "expired", "deadline", 2))
        await self.tick(5)
        self.assertFalse(self.out("feedback"))
        self.assertNotIn("交过手", self.host._feedback.review("刚才追击了吗", self.ms))
        self.assertNotIn(plan, self.inputs[-1]["view"]["actions"])
        self.assertEqual(len(self.tools.writes), 1)

    async def test_peace_and_explicit_mode_never_order_on_their_own(self):
        await self.launch()
        await self.tick(3)
        self.host.reconfigure(role=Role((2,), "A", tactical=True))
        self.tools.field = magic()
        self.advance(9)
        await self.tick(3)
        self.assertFalse(self.inputs or self.tools.writes)

    async def test_exclusive_travel_needs_a_model_choice_with_fresh_separation(self):
        f = quiet_field()
        f["party"][1].update(exclusive=True, occupancy="free", navigation="none", distance_m=11)
        answer = asyncio.Future()
        await self.launch(answer, {}, field=f)
        await self.tick(3)
        view = self.inputs[0]["view"]
        self.assertTrue(view["party"][1]["exclusive"])
        self.assertEqual(view["actions"], [{"action":"recall"}, position("follow", -2, 0)])
        self.tools.field["party"][1]["distance_m"] = 2
        answer.set_result(position("follow", -2, 0))
        await self.tick(4)
        self.assertFalse(self.tools.writes)
        self.advance(8)
        self.tools.field["party"][1]["distance_m"] = 11
        await self.tick(4)
        self.assertEqual(len(self.inputs), 2)
        self.assertFalse(self.tools.writes)

    async def test_automatic_travel_finishes_on_arrival_to_allow_native_combat(self):
        f = quiet_field()
        f["party"][1].update(exclusive=True, occupancy="free", navigation="none",
                             distance_m=12, native_combat=True)
        await self.launch({"action": "recall"}, field=f)
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        await self.tick(4)
        self.assertEqual(self.inputs[0]["view"]["actions"], [{"action": "recall"}])
        self.assertEqual([item["tool"] for item in self.tools.writes], ["move"])
        self.assertFalse(self.host.pending)

    async def test_exclusive_follow_can_yield_to_live_threat_only_with_confirmed_order(self):
        f = quiet_field()
        f["party"][1].update(exclusive=True, occupancy="free", navigation="none", distance_m=12)
        plan = focus("force", "E1", chase_m=35)
        await self.launch(position("follow", -2, 0), plan, field=f)
        await self.tick(3)
        key = self.tools.writes[0]["arguments"]["request_id"]
        self.tools.field["party"][1].update(task_id=key, navigation="approaching", occupancy="position")
        self.tools.field["contacts"][0].update(attacking=2)
        self.tools.answers.append(receipt([A2], "running", "moving", 2))
        self.advance(7)
        await self.tick(6)
        self.assertEqual(self.inputs[-1]["view"]["in_progress"], ["position"])
        self.assertEqual(self.inputs[-1]["view"]["party"][1]["navigation"], "approaching")
        self.assertIn(plan, self.inputs[-1]["view"]["actions"])
        self.assertEqual([r["tool"] for r in self.tools.writes], ["position", "focus"])

    async def test_explicit_formation_is_not_an_autonomous_follow(self):
        f = quiet_field()
        f["party"][1].update(exclusive=True, occupancy="free", navigation="none", native_combat=True)
        await self.launch(position("follow", -2, 0), field=f)
        await self.speak("在我身后跟紧")
        key = self.tools.writes[0]["arguments"]["request_id"]
        self.tools.field["party"][1].update(task_id=key, navigation="holding", occupancy="position")
        self.tools.field["contacts"][0].update(attacking=2)
        self.tools.answers.append(receipt([A2], "running", "following", 2))
        self.advance(8)
        await self.tick(6)
        self.assertEqual(len(self.inputs), 1)
        self.assertEqual(len(self.tools.writes), 1)
