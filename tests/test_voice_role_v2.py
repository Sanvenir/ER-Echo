"""V2 simulated output and receipt races, without audio, providers or game I/O."""
import asyncio
from copy import deepcopy

from agent.role import Role, rule
from agent.voice_feedback import HISTORY_MS
from agent.voice_host import _short
from test_role_host import A1, A2
from test_role_magic import C, MagicTools, magic
from test_role_tactics import receipt
from test_voice_role import VoiceFixture


BOTH = Role((1, 2), "A")
MODES = ("ptt", "wake", "open", "text")


def healers():
    field = magic()
    field["party"][0]["spells"] = deepcopy(field["party"][1]["spells"])
    return field


class Replies(VoiceFixture):
    async def setup_voice(self, *args, **opts):
        await self.begin(*args, local_commands=True, spoken_feedback=True, **opts)

    async def speak(self, line, source="ptt", *, ticks=1):
        self.host.interrupt_playback()
        self.start_turn(source)
        self.assertTrue(self.host.feed(self.event("final", text=line)))
        self.assertFalse(self.host.feed(self.event("final", text=line)))
        await self.tick(ticks)

    def feedback(self):
        lines = self.out("feedback")
        self.assertTrue(lines)
        for line in lines:
            self.assertLessEqual(len(line), 160)
            self.assertTrue(line.isprintable())
            self.assertEqual(_short(line).kind, "chat")
        return lines[-1]

    async def test_private_review_all_modes_and_no_extra_write(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                await self.setup_voice(context_enabled=True)
                self.tools.answers.append(receipt([A2], "completed", "arrived"))
                await self.speak("二号回来", mode)
                self.assertEqual(self.feedback(), "二号已归队。")
                for question in ("刚才你做了什么", "你刚才做了什么？", "二号，刚刚做了什么？",
                                 "执行结果怎么样", "任务完成了吗"):
                    await self.speak(question, mode)
                    self.assertEqual(self.feedback(), "二号已归队。")
                    self.assertEqual(self.out("voice_decision")[-1]["input_turn"], self.index)
                self.assertEqual(len(self.out("feedback")), 6)
                self.assertFalse(self.inputs or self.out("say"))
                self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])
                self.assertNotIn("get_history", [c["tool"] for c in self.tools.calls])

    async def test_partial_results_review_only_named_member_and_no_recast(self):
        await self.setup_voice(field=healers(), role=BOTH, allow_speech_provider=True)
        response = receipt([A1, A2], "completed", "effect_observed")
        response["data"]["outcomes"][1].update(state="failed", code="no_fp")
        self.tools.answers.append(response)
        await self.speak("一号、二号给我加血")
        self.assertEqual(self.feedback(), "一号观察到施法效果。二号蓝量不足，施法失败。")
        await self.speak("刚刚为什么没奶上")
        self.assertEqual(self.out("feedback")[0], self.feedback())
        await self.speak("刚才二号做了什么？")
        self.assertEqual(self.feedback(), "二号蓝量不足，施法失败。")
        await self.speak("刚才三号做了什么？")
        self.assertIn("没有可核实", self.feedback())
        self.assertEqual(len(self.tools.writes), 1)
        self.assertFalse(self.inputs)

    async def test_grouped_cast_combines_two_game_requests_without_assuming_success(self):
        field = healers()
        field["party"][0]["spells"][0]["spell_id"] = 500
        await self.setup_voice(field=field, role=BOTH)
        self.tools.answers.extend([receipt([A1], "completed", "effect_unknown"),
                                   receipt([A2], "running", "casting")])
        await self.speak("全体奶我")
        self.assertEqual(len(self.out("feedback")), 1)
        self.assertEqual(self.feedback(), "一号施法结束，效果尚未确认。二号正在施法，效果尚未确认。")
        key, = self.host.pending
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "failed", "out_of_range", 2))
        await self.speak("刚才结果怎么样", ticks=2)
        self.assertEqual(self.feedback(), "一号施法结束，效果尚未确认。二号超出施法距离。")
        self.assertEqual(len(self.out("feedback")), 2)
        self.assertEqual(len(self.out("submit")), 2)

    async def test_precheck_and_clarification_do_not_invent_receipts(self):
        field = magic()
        field["party"][1]["fp"] = 1
        await self.setup_voice(field=field, role=BOTH)
        await self.speak("全体奶我")
        self.assertIn("一号，没有装备", self.feedback())
        self.assertIn("二号，蓝量不足", self.feedback())
        await self.speak("为什么没奶上")
        self.assertIn("蓝量不足", self.feedback())
        await self.speak("打那个")
        self.assertTrue(self.feedback().endswith("？"))
        self.assertFalse(self.out("receipt") or self.tools.writes or self.inputs)
        await self.setup_voice(role=BOTH)
        await self.speak("全体奶我")
        self.assertIn("没有下达治疗指令", self.feedback())
        self.assertFalse(self.tools.writes)

    async def test_clarifying_question_is_not_a_result_and_review_rejects_mismatches(self):
        await self.setup_voice()
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        await self.speak("二号回来")
        await self.speak("打那个")
        self.assertTrue(self.feedback().endswith("？"))
        await self.speak("刚才你做了什么")
        self.assertEqual(self.feedback(), "二号已归队。")
        for question in ("刚才十二号做了什么", "刚才１２号做了什么", "治疗成功了吗"):
            await self.speak(question)
            self.assertIn("没有可核实", self.feedback())

    async def test_correction_keeps_distinct_stop_and_assignment_evidence(self):
        field = magic()
        field["contacts"] = []
        field["player"].update(enemy_id=None, attacker_id=None)
        await self.setup_voice(field=field, role=BOTH, context_enabled=True)
        self.tools.answers.append(receipt([A1], "running", "following"))
        await self.speak("一号保护我")
        key, = self.host.pending
        self.tools.field["party"][0].update(task_id=key, order_enemy_id=None)
        await self.tick()
        self.tools.answers.extend([receipt([A1], "completed", "cancelled"),
                                   receipt([A2], "running", "following")])
        await self.speak("还是让二号去", ticks=2)
        self.assertEqual(self.feedback(), "一号的任务已取消。二号正在跟随。")
        self.assertEqual([s["tool"] for s in self.out("submit")], ["position", "cancel", "position"])

    async def test_speech_device_invalidates_unplayed_line_without_revoking_order(self):
        await self.setup_voice()
        await self.speak("奶我")
        key, = self.host.pending
        self.host.discard_speech()
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "completed", "effect_unknown", 2))
        await self.tick()
        self.assertEqual(len(self.out("feedback")), 1)
        self.assertEqual(len(self.out("submit")), 1)
        await self.speak("治疗成功了吗")
        self.assertIn("效果尚未确认", self.feedback())

    async def test_queued_unknown_running_and_unchanged_poll(self):
        await self.setup_voice()
        await self.speak("回来")
        self.assertIn("排队", self.feedback())
        key, = self.host.pending
        for result, phrase in (
                (dict(ok=False, code="unknown_result"), "尚未确认"),
                (receipt([A2], "running", "moving", 2), "正在归队"),
                (receipt([A2], "running", "moving", 2), "正在归队"),
                (receipt([A2], "completed", "arrived", 3), "已归队")):
            self.tools.answers.append(result)
            self.tools.events("result_changed", request_id=key)
            await self.tick()
            self.assertIn(phrase, self.feedback())
        self.assertEqual(len(self.out("feedback")), 4)
        self.assertEqual(len(self.out("submit")), 1)

    async def test_interrupt_during_write_preserves_task_and_manual_review(self):
        class Slow(MagicTools):
            async def __call__(inner, tool, **args):
                if tool == "move":
                    self.host.interrupt_playback()
                return await super(Slow, inner).__call__(tool, **args)

        await self.setup_voice(tools=Slow(magic()))
        await self.speak("回来")
        key, = self.host.pending
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "completed", "arrived", 2))
        await self.tick()
        self.assertFalse(self.out("feedback") or self.host.pending)
        await self.speak("刚才你做了什么")
        self.assertEqual(self.feedback(), "二号已归队。")
        self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])
        self.assertEqual([c["arguments"] for c in self.tools.calls if c["tool"] == "get_actor"],
                         [dict(request_id=key)])

    async def test_new_orders_suppress_old_polls_without_cancelling_other_actors(self):
        await self.setup_voice(role=BOTH)
        await self.speak("一号回来")
        key, = self.host.pending
        self.tools.answers.append(receipt([A2], "running", "tracking"))
        await self.speak("二号打这个")
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A1], "completed", "arrived", 2))
        await self.tick()
        self.assertEqual(len(self.out("feedback")), 2)
        await self.speak("刚才你做了什么")
        self.assertEqual(self.feedback(), "二号正在追踪目标。")
        self.assertEqual(len(self.out("submit")), 2)

    async def test_interrupt_inflight_external_line_then_later_valid_input(self):
        future = asyncio.get_running_loop().create_future()
        await self.setup_voice(future)
        await self.speak("在吗", "text")
        self.host.interrupt_playback()
        future.set_result(dict(say="旧台词。"))
        await self.tick(2)
        self.assertFalse(self.out("say"))
        self.assertIn("stale speech", self.out("discard"))
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        await self.speak("回来")
        self.assertEqual(self.feedback(), "二号已归队。")

    async def test_revoke_sentences_and_history_at_control_boundaries(self):
        for change in ("player_order", "role", "actor", "world", "grants", "perception", "gap"):
            with self.subTest(change=change):
                await self.setup_voice(role=BOTH)
                self.tools.answers.append(receipt([A2], "completed", "arrived"))
                await self.speak("二号回来")
                previous = len(self.out("interrupt"))
                self.advance(.1)
                field = self.tools.field
                if change == "player_order":
                    self.tools.events("player_order")
                elif change == "role":
                    self.host.role = Role((1, 2), "A", persona="新角色")
                elif change == "actor":
                    field["grants"][1] = field["party"][1]["target"] = dict(slot=2, actor_id="A4")
                elif change == "world":
                    field["context"]["world_id"] = "W3"
                elif change == "grants":
                    field["grants"] = [A1]
                elif change == "perception":
                    field.update(perception="party", contacts=[])
                else:
                    self.tools.events("hit")
                    self.tools.page["data"]["gap"] = True
                await self.tick()
                self.assertGreater(len(self.out("interrupt")), previous)
                if change == "grants":
                    self.assertFalse(self.host.ready)
                    self.advance(.1)
                    self.tools.field["grants"] = [A1, A2]
                    await self.tick()
                await self.speak("刚才你做了什么")
                self.assertIn("没有可核实", self.feedback())

    async def test_no_old_celebration_after_combat_or_timeout(self):
        for danger in (False, True):
            await self.setup_voice(dict(say="庆祝一下。"), role=C)
            if danger:
                self.tools.events("hit")
            else:
                self.advance(2)
            await self.tick()
            self.assertFalse(self.out("say"))
            self.assertIn("stale speech", self.out("discard"))
        await self.setup_voice(dict(say="庆祝一下。"))
        await self.speak("打得好", "text")
        self.tools.events("hit")
        await self.tick()
        self.assertFalse(self.out("say"))

    async def test_autonomous_line_cannot_replace_uncertain_result_with_success(self):
        await self.setup_voice({}, dict(say="治疗成功了。"), role=C)
        await self.tick()
        self.tools.answers.append(receipt([A2], "completed", "effect_unknown"))
        await self.speak("奶我")
        await self.tick(2)
        self.assertFalse(self.inputs[-1]["view"]["can_speak"])
        self.assertFalse(self.out("say"))
        self.assertIn("效果尚未确认", self.feedback())

    async def test_active_rule_waiting_for_fp_and_one_heal_are_not_completion(self):
        await self.setup_voice(rule(101), role=C)
        self.tools.answers.append(receipt([A2], "running", "waiting_fp"))
        await self.tick()
        self.assertIn("蓝量不足，还在等恢复", self.feedback())
        key, = self.host.pending
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "running", "healed", 2))
        await self.tick()
        self.assertEqual(self.feedback(), "二号观察到一次治疗，规则仍在执行。")
        self.assertEqual(list(self.host.pending), [key])

    async def test_expired_evidence_cannot_be_reviewed(self):
        await self.setup_voice()
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        await self.speak("回来")
        self.advance(HISTORY_MS / 1000)
        await self.tick()
        await self.speak("刚才你做了什么")
        self.assertIn("没有可核实", self.feedback())

    async def test_disabled_path_emits_no_new_notifications(self):
        await self.begin(local_commands=True)
        await self.speak("回来")
        await self.speak("刚才你做了什么")
        await self.host.close()
        self.assertFalse(self.out("feedback") or self.out("interrupt") or self.inputs)
