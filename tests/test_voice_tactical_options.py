"""Tactical voice invitations from the same public samples as the role host."""
from copy import deepcopy
import os
import unittest

import voice_contract as wire
from agent.host import Request
from agent.role import Role, cast, choices, expression, focus, focus_options, observation, position, rule
from agent.voice_semantics import candidates, select
from test_role_host import A1, A2
from test_role_magic import magic
from test_role_tactics import receipt
from test_voice_role import VoiceFixture


ROLE = Role((2,), "C", tactical=True)


def menu(field, *, role=ROLE, pending=None, events=(), lost=False):
    return list(candidates(role, field, pending or {}, events, lost))


def force(options, enemy="E1"):
    return next((a for a in options if a["action"] == "focus"
                 and a["policy"]["mode"] == "force" and a["policy"]["enemy_id"] == enemy), None)


class TacticalMenu(unittest.TestCase):
    def setUp(self):
        self.field = magic()
        self.actor = self.field["party"][1]
        self.lock = self.field["contacts"][0]

    def test_tactical_is_an_explicit_switch_not_a_new_default(self):
        legacy = menu(self.field, role=Role((2,)))
        self.assertNotIn(rule(101), legacy)
        self.assertNotIn(cast(102, "self"), legacy)
        self.assertIsNone(force(legacy, "E2"))
        self.assertEqual(force(legacy), focus("force", "E1"))
        with self.assertRaises(ValueError):
            Role((2,), tactical="yes")

    def test_autonomous_and_conversation_menus_share_real_abilities(self):
        options = menu(self.field)
        self.assertEqual(choices(ROLE, self.field, {}), options)
        for item in (cast(101, "player"), cast(101, "self"), cast(102, "self"),
                     cast(103, "enemy", "E2"), cast(104, "enemy", "E1"), rule(101),
                     focus("force", "E2"), focus("prefer", "E2"), focus("weights"),
                     focus("weights", protect=0, assist=100), expression("point"),
                     expression("rest"), {"action": "recall"}, position("hold", -2)):
            self.assertIn(item, options)
            self.assertEqual(select(item, options, options, bound_slot=2), item)
        self.assertEqual(len(options), len(set(map(str, options))))
        self.assertIn(expression("cheer"), options)
        self.assertNotIn(expression("cheer"), menu(self.field, events=[dict(kind="hit")]))
        pending = {"old": Request("position", [A2], 0, 0, 1,
                                  receipt=receipt([A2], "running", "moving")["data"])}
        self.assertIn(expression("rest"), menu(self.field, pending=pending))
        self.assertNotIn(expression("rest"), menu(self.field, pending=pending, events=[dict(kind="hit")]))
        self.assertNotIn(expression("rest"), choices(ROLE, self.field, pending, explicit=True))

    def test_far_lock_uses_live_leash_without_retargeting_or_parameter_injection(self):
        before = menu(self.field)
        original = force(before)
        self.lock.update(distance_m=22, pos=dict(x=22, y=0, z=0))
        after = menu(self.field)
        current = focus("force", "E1", chase_m=25)
        self.assertEqual(force(after), current)
        self.assertEqual(select(original, before, after), current)
        self.assertEqual(select(dict(original, slots=[2]), before, after, bound_slot=2), current)
        self.assertIsNone(select(dict(original, slots=[1]), before, after, bound_slot=2))
        self.assertIsNone(select(focus("force", "E1", chase_m=35), before, after))
        self.assertIsNone(select(focus("force", "E1", finish=99), before, after))
        self.assertIsNone(select(current, after, menu(self.field, lost=True)))
        self.lock.update(distance_m=35)
        self.assertEqual(force(menu(self.field))["policy"]["chase_m"], 35)
        self.lock.update(distance_m=35.1)
        self.assertIsNone(force(menu(self.field)))
        self.assertFalse(any(o.get("policy", {}).get("assist") for o in menu(self.field)))
        self.assertIsNone(select(original, before, menu(self.field)))

    def test_leash_and_height_use_the_companion_not_just_the_player(self):
        self.actor.update(distance_m=26, pos=dict(x=25, y=7, z=0))
        self.assertIsNone(force(menu(self.field)))
        self.lock["pos"]["y"] = 1
        self.assertEqual(force(menu(self.field))["policy"]["chase_m"], 29)
        self.actor.update(distance_m=37.1)
        self.assertFalse(focus_options(self.field, [A2]))
        self.actor.update(distance_m=2, pos=None)
        self.assertFalse(focus_options(self.field, [A2]))

    def test_unseen_and_dead_contacts_never_become_direct_attack_options(self):
        self.field["player"]["enemy_id"] = None
        self.lock.update(source="unconfirmed")
        options = menu(self.field)
        self.assertIsNone(force(options))
        self.assertIsNotNone(force(options, "E2"))
        self.assertNotIn(cast(103, "enemy", "E1"), options)
        self.field["contacts"][1].update(hp=0)
        for perception in ("shared", "party"):
            self.field["perception"] = perception
            self.assertFalse(any("policy" in a or a.get("spell", {}).get("aim") == "enemy"
                                 for a in menu(self.field)))
        self.field["perception"] = "open"
        self.assertIsNotNone(force(menu(self.field)))
        self.assertIsNone(force(menu(self.field), "E2"))
        self.assertFalse(any("policy" in a or a.get("spell", {}).get("aim") == "enemy"
                             for a in menu(self.field, lost=True)))

    def test_lost_magic_requirements_and_different_bindings_revoke_old_choices(self):
        offered = menu(self.field)
        self.actor.update(distance_m=7)
        self.actor["spells"][1].update(reason="no_catalyst")
        self.actor["spells"][2].update(reason="no_fp")
        actual = menu(self.field)
        for unavailable in (cast(101, "player"), cast(102, "self"), cast(103, "enemy", "E1")):
            self.assertIsNone(select(unavailable, offered, actual))
        self.assertIn(rule(101), actual)
        self.assertIsNone(select(rule(101, hp_pct=85), offered, actual))
        self.assertEqual(menu(self.field, role=Role("all", tactical=True)), [])
        self.field["grants"] = [A1]
        self.assertEqual(menu(self.field), [])
        self.assertEqual(choices(ROLE, self.field, {}), [])

    def test_player_can_plan_during_a_cast_gesture_or_move_without_autonomous_replacement(self):
        for tool, action in (("cast", "casting"), ("gesture", "gesture"), ("move", "moving")):
            with self.subTest(tool=tool):
                self.actor.update(action=action, task_id="job")
                request = Request(tool, [A2], 0, 0, 1, receipt=receipt([A2], "accepted", "queued")["data"])
                pending = {"job": request}
                options = menu(self.field, pending=pending)
                for item in ({"action": "cancel"}, {"action": "recall"}, focus("force", "E1"),
                             position("follow", -2), cast(101, "player")):
                    self.assertIn(item, options)
                if action != "moving":
                    self.assertNotIn(expression("rest"), options)
                self.assertEqual(choices(ROLE, self.field, pending, player_priority=True), [])
                self.assertEqual(choices(ROLE, self.field, pending, explicit=True), [{"action": "cancel"}])
                self.assertFalse(any("policy" in a for a in menu(self.field, pending=pending, lost=True)))

    def test_uncertain_receipts_allow_planning_only_and_an_inflight_cancel_is_never_duplicated(self):
        request = Request("cast", [A2], 0, 0, 1)
        pending = {"job": request}
        options = menu(self.field, pending=pending)
        self.assertIn({"action": "recall"}, options)
        self.assertIn({"action": "cancel"}, options)
        self.assertEqual(choices(ROLE, self.field, pending, explicit=True), [])
        request.cancel_sent = True
        for pair in (pending, dict(pending, stop=Request("cancel", [A2], 0, 0, 2))):
            self.assertNotIn({"action": "cancel"}, menu(self.field, pending=pair))
            self.assertIn({"action": "recall"}, menu(self.field, pending=pair))
        self.assertIsNone(request.receipt)
        self.assertTrue(request.cancel_sent)

    def test_busy_turn_can_still_be_silent_or_conversational_and_does_not_leak_old_task_id(self):
        self.actor.update(action="casting", task_id="private-job", occupancy="spell")
        pending = {"private-job": Request("cast", [A2], 0, 0, 1)}
        state = observation(ROLE, self.field, [A2], [], pending, None)
        state.update(tactical=True, actions=menu(self.field, pending=pending), can_speak=True)
        for source in ("free", "wake", "player"):
            req = wire.event("decide", "sample", 1, 0, source=source, text="二号，刚才那一下挺厉害。",
                             at_ms=100, budget_ms=12000, view=wire.project(state))
            self.assertEqual(req["view"]["in_progress"], ["cast"])
            self.assertNotIn("private-job", str(req))
            for choice in ({}, {"say": "险些就没躲开。"}, {"action": "recall", "say": "我就来。"}):
                reply = wire.respond(req, choice, at_ms=120)
                self.assertEqual(wire.accept(req, reply, at_ms=130), choice)
            with self.assertRaises(ValueError):
                wire.accept(req, wire.respond(req, {"action": "recall", "slots": [1]}, at_ms=125), at_ms=130)

    def test_stale_detached_and_foreign_writes_cannot_grant_a_replacement(self):
        for tool in ("cast", "set_rule"):
            request = Request(tool, [A2], 0, 0, 1, receipt=receipt([A2], "accepted", "queued")["data"])
            for key, value in (("detached", True), ("targets", [A1]), ("targets", [dict(A2, actor_id="A4")])):
                stale = deepcopy(request)
                setattr(stale, key, value)
                self.assertEqual(menu(self.field, pending={"stale": stale}), [])

    def test_voice_can_plan_a_successor_to_an_owned_rule_before_its_receipt(self):
        request = Request("set_rule", [A2], 0, 0, 1)
        pending = {"job": request}
        self.assertIn({"action": "recall"}, menu(self.field, pending=pending))
        self.assertEqual(choices(ROLE, self.field, pending, explicit=True), [])
        request.receipt = receipt([A2], "running", "armed")["data"]
        options = menu(self.field, pending=pending)
        self.assertIn(focus("force", "E1"), options)
        self.assertIn({"action": "cancel"}, options)
        self.assertIn({"action": "recall"}, options)
        self.assertIn(cast(103, "enemy", "E2"), options)
        self.assertEqual(choices(ROLE, self.field, pending), [])
        self.assertEqual(choices(Role((2,)), self.field, pending, explicit=True), [{"action": "cancel"}])

    def test_priority_and_bounded_templates_in_crowded_areas(self):
        self.field["perception"] = "open"
        self.field["contacts"][:0] = [dict(self.lock, enemy_id=f"E{i}", source="unconfirmed",
                                           distance_m=2) for i in range(3, 33)]
        options = menu(self.field)
        self.assertIsNotNone(force(options))
        self.assertIsNotNone(force(options, "E2"))
        self.assertEqual(sum("policy" in a for a in options), 14)
        self.assertEqual(sum(a.get("spell", {}).get("aim") == "enemy" for a in options), 8)
        self.assertIn(cast(103, "enemy", "E1"), options)
        self.assertIn(cast(103, "enemy", "E2"), options)
        self.assertIsNone(select(position("hold", 19, 24), options, options))
        self.assertEqual(select(position("hold", 18, 24), options, options), position("hold", 18, 24))

    def test_protect_role_never_gains_unrequested_attack_or_buff(self):
        options = choices(Role((2,), "B", "protect", tactical=True), self.field, {})
        self.assertEqual([a for a in options if a["action"] == "focus"], [focus("force", "E2")])
        self.assertFalse(any(a.get("spell", {}).get("aim") in ("self", "enemy") for a in options))


class TacticalReplacement(VoiceFixture):
    async def room(self, line):
        self.start_turn("free")
        self.assertTrue(self.host.feed(self.event("final", text=line)))
        await self.tick(5)

    async def test_replace_rule_and_cancel_only_the_new_focus(self):
        answers = [rule(101), focus("force", "E1"), {"action": "cancel"}]

        async def provider(req):
            return wire.respond(req, answers.pop(0) if req["source"] == "free" else {}, at_ms=self.ms)

        await self.begin(provider=provider, role=ROLE, local_commands=True, context_enabled=True,
                         semantic=True, spoken_feedback=True, coalesce_feedback=True,
                         conversation="B", allow_speech_provider=True)
        await self.room("我血量低于四成的时候用治疗法术救我。")
        rule_id = self.tools.writes[0]["arguments"]["request_id"]
        self.tools.events("result_changed", request_id=rule_id)
        self.tools.answers.append(receipt([A2], "running", "armed", 2))
        await self.tick(3)
        await self.room("改变计划，攻击锁定的目标。")
        self.assertEqual([w["tool"] for w in self.tools.writes], ["set_rule", "focus"])
        focus_id = self.tools.writes[1]["arguments"]["request_id"]
        self.tools.events("result_changed", request_id=rule_id)
        self.tools.answers.append(receipt([A2], "preempted", "superseded", 3))
        await self.tick(3)
        self.assertEqual(list(self.host.pending), [focus_id])
        self.tools.answers.extend([receipt([A2], "completed", "cancelled"),
                                   receipt([A2], "preempted", "cancelled", 2)])
        await self.room("撤销当前命令。")
        self.assertEqual([w["tool"] for w in self.tools.writes], ["set_rule", "focus", "cancel"])
        self.assertEqual(self.tools.writes[-1]["arguments"]["cancel_id"], focus_id)
        self.assertFalse(self.host.pending)


@unittest.skipUnless(os.getenv("ECHO_LIVE_ACP") == "dsh", "opt-in DSH with synthetic occupied companion")
class LivePriorityOptions(unittest.IsolatedAsyncioTestCase):
    """Only decision requests. No game, tools, microphone or playback."""
    async def test_explicit_replacement_and_ordinary_conversation(self):
        from harness import create_provider

        model = create_provider("dsh")
        self.addAsyncCleanup(model.aclose)
        await model.warmup()
        trials = (("gesture", "gesture", "gesture", "二号，快回我身边。", {"action": "recall"}),
                  ("cast", "spell", "casting", "二号，现在改去打我锁定的敌人。", "locked"),
                  ("focus", "focus", "combat", "二号，换个计划，快用治疗法术救我！", cast(101, "player")),
                  ("move", "recall", "moving", "二号，你身上有哪些法术？", None),
                  ("cast", "spell", "casting", "二号，撤销现在的任务。", {"action": "cancel"}))
        for turn, (tool, occupancy, action, text, expected) in enumerate(trials, 1):
            with self.subTest(tool=tool, turn=turn):
                field = magic()
                field["player"]["hp"] = 200 if tool == "focus" else 900
                field["party"][1].update(action=action, task_id="private-job", occupancy=occupancy,
                                         native_combat=False, exclusive=True, navigation="none")
                pending = {"private-job": Request(tool, [A2], 0, 0, 1)}
                options = list(candidates(ROLE, field, pending, [], False, text=text))
                data = observation(ROLE, field, [A2], [], pending, None)
                data.update(tactical=True, can_speak=True, actions=options)
                req = wire.event("decide", "priority", turn, 1, source="free", text=text,
                                 budget_ms=12000, view=wire.project(data))
                answer = wire.accept(req, await model(req))
                plan, line = wire.split_intent(answer)
                print(turn, tool, model.last_stats["elapsed_ms"], answer, flush=True)
                self.assertFalse(model.last_stats.get("tool_calls"))
                if expected:
                    self.assertTrue(plan)
                    selected = select(plan, options, options, bound_slot=2)
                    if expected == "locked":
                        # The player picked an enemy, not a weapon or spell.
                        self.assertIn(selected, (focus("force", "E1", chase_m=35), cast(103, "enemy", "E1"),
                                                 cast(104, "enemy", "E1")))
                    else:
                        self.assertEqual(selected, expected)
                else:
                    self.assertFalse(plan)
                    self.assertTrue(line)
