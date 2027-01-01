"""V3 role isolation and pacing. In-memory tools, synthetic inputs and a fake clock."""
import asyncio
import itertools
import json

import voice_contract as wire
from agent.host import Stopped
from agent.role import Role, expression
from test_role_host import A1, A2
from test_role_magic import A, B, C, MagicTools, magic
from test_role_tactics import receipt
from test_voice_role import FOLLOW, PLAN, RECALL, VoiceFixture


class Companion(VoiceFixture):
    async def setup_voice(self, *answers, conversation="C", role=A, **kwargs):
        await self.begin(*answers, role=role, conversation=conversation, local_commands=True, **kwargs)

    async def hear(self, text, source="text", ticks=2):
        self.start_turn(source)
        final = self.event("final", text=text)
        self.assertTrue(self.host.feed(final))
        self.assertFalse(self.host.feed(final))
        await self.tick(ticks)

    async def routine(self, *events):
        self.tools.events(*events)
        await self.tick()
        self.advance(.24)
        await self.tick(2)

    async def freeze(self, stage, sample):
        """Fail one read, then exercise recovery on the same simulated connection."""
        online, epoch = self.host.call, self.host.epoch
        interrupted, reads = False, 0

        async def bridge(tool, **args):
            nonlocal interrupted, reads
            if not interrupted:
                if tool != stage:
                    return await online(tool, **args)
                interrupted = True
                return dict(ok=False, code="unavailable")
            self.assertEqual(tool, "get_battlefield")
            self.assertGreater(self.host.epoch, epoch)
            self.assertIsNone(self.host.turn)
            self.index += 1
            self.assertFalse(self.host.feed(self.event("start", source="ptt")))
            reads += 1
            error = sample(reads)
            if error:
                return dict(ok=False, code=error)
            return await online(tool, **args)

        self.host.call = bridge
        try:
            await self.tick()
        finally:
            self.host.call = online
        return reads

    async def test_freeze_discards_input_and_rebinds_only_on_a_new_snapshot(self):
        for stage in ("wait_events", "get_battlefield"):
            with self.subTest(stage=stage):
                await self.setup_voice()
                self.say("二号回来")
                new_actor = dict(slot=2, actor_id="A4")

                def sample(n):
                    if n == 1:
                        self.now += 2  # Time lost while the game did not publish frames.
                        return "unavailable"
                    if n == 2:
                        return None  # Bridge still has the old cached snapshot.
                    self.advance(.1)
                    field = self.tools.field
                    field["context"]["sample_ms"] += 2000
                    field["cursor"] += 4
                    field["party"][1]["target"] = field["grants"][1] = new_actor

                self.assertEqual(await self.freeze(stage, sample), 3)
                self.assertEqual(self.host.cursor, self.tools.field["cursor"])
                self.assertEqual(self.host.targets, [new_actor])
                await self.tick(2)
                self.assertFalse(self.tools.writes or self.out("say") or self.out("feedback"))
                await self.hear("二号回来")
                write, = self.tools.writes
                self.assertEqual(write["arguments"]["targets"], [new_actor])
                self.assertEqual(write["arguments"]["context"], self.tools.field["context"])

    async def test_freeze_rejects_completed_and_pending_decisions_on_the_same_binding(self):
        slow = asyncio.get_running_loop().create_future()
        for answer in (PLAN, dict(say="旧台词。"), slow):
            with self.subTest(answer=answer):
                await self.setup_voice(answer)
                await self.hear(FOLLOW, ticks=1)
                self.assertIsNotNone(self.host.turn)
                self.assertEqual(await self.freeze("wait_events", lambda n: self.advance(.1)), 1)
                await self.tick(2)
                self.assertEqual(len(self.inputs), 1)
                self.assertFalse(self.tools.writes or self.out("say") or self.out("feedback"))
        self.assertTrue(slow.cancelled())

    async def test_freeze_never_replays_an_inflight_write_or_speaks_its_late_receipt(self):
        await self.setup_voice()
        await self.hear("二号回来")
        key, = self.host.pending
        self.log.clear()
        self.assertEqual(await self.freeze("get_battlefield", lambda n: self.advance(.2)), 1)
        self.tools.answers.append(receipt([A2], "completed", "arrived", 2))
        self.tools.events("result_changed", request_id=key)
        await self.tick(3)
        self.assertFalse(self.out("say") or self.out("feedback"))
        self.assertEqual(len(self.tools.writes), 1)
        self.assertNotIn(key, self.host.pending)
        await self.hear("刚才你做了什么")
        self.assertIn("没有可核实", self.out("feedback")[-1])

    async def test_freeze_stops_on_changed_owner_disconnection_pause_or_revocation(self):
        for reason in ("session_id", "controller_id", "disconnected", "paused", "inactive",
                       "not_granted", "grants"):
            with self.subTest(reason=reason):
                await self.setup_voice()
                self.say("二号回来")
                reads = []

                def sample(n):
                    reads.append(n)
                    self.advance(.1)
                    field = self.tools.field
                    if reason in ("disconnected", "not_granted"):
                        return reason
                    if reason in ("paused", "inactive"):
                        field["control"] = reason
                    elif reason == "grants":
                        field["grants"] = [A1]
                    else:
                        field["context"][reason] = "f" * 32 if reason == "session_id" else "other"

                with self.assertRaises(Stopped):
                    await self.freeze("wait_events", sample)
                self.assertEqual(reads, [1])
                self.assertFalse(self.tools.writes or self.out("say"))
                with self.assertRaises(Stopped):
                    await self.tick()

    async def test_freeze_has_a_deadline_even_if_the_cached_snapshot_is_readable(self):
        for response in ("unavailable", "cached", "fresh_at_deadline"):
            with self.subTest(response=response):
                await self.setup_voice()
                self.say("二号回来")

                def sample(n):
                    self.assertLessEqual(n, 3)
                    if response == "fresh_at_deadline" and n == 3:
                        self.advance(1)
                    else:
                        self.now += 1  # Advance only the host clock. The game frame is frozen.
                    return "unavailable" if response == "unavailable" else None

                with self.assertRaises(Stopped):
                    await self.freeze("get_battlefield", sample)
                self.assertEqual(self.now, 3)
                self.assertFalse(self.tools.writes or self.out("say"))
                with self.assertRaises(Stopped):
                    await self.tick()

    async def test_27_independent_combinations(self):
        async def model(req):
            view = req["view"]
            if req["source"] == "player":
                answer = dict(say="我在。")
            elif "player_low_hp" in view["events"]:
                answer = RECALL if view["actions"] else dict(say="小心，血量低。")
            else:
                answer = {}
            return wire.respond(req, answer, at_ms=self.ms)

        for role, talk, source in itertools.product((A, B, C), "ABC", ("ptt", "wake", "open")):
            with self.subTest(tactics=role.mode, conversation=talk, source=source):
                await self.setup_voice(provider=model, role=role, conversation=talk,
                                       allow_speech_provider=True, context_enabled=True)
                await self.tick()
                await self.hear("你在吗", source, ticks=4)
                self.assertEqual(self.out("say"), [] if talk == "A" else ["我在。"])
                before = len(self.inputs)
                await self.hear("我在自言自语，二号回来", source, ticks=4)
                self.assertEqual(len(self.inputs), before)
                self.assertEqual(self.host.activity()["asides"], 1)
                self.assertFalse(self.out("submit"))
                self.tools.answers.append(receipt([A2], "completed", "arrived"))
                self.low()
                await self.tick(2)
                writes = self.out("submit")
                self.assertEqual(len(writes), int(role.proactive))
                if role.proactive:
                    self.assertEqual((writes[0]["tool"], writes[0]["targets"]), ("move", [A2]))
                    self.assertEqual(self.inputs[-1]["view"]["can_speak"], talk != "A")
                    self.tools.answers.append(receipt([A2], "completed", "arrived"))
                elif talk != "A":
                    self.assertEqual(self.inputs[-1]["view"]["actions"], [])
                    self.assertIn("血量低", self.out("say")[-1])
                before = len(self.inputs)
                await self.hear("二号回来", source, ticks=1)
                self.assertEqual(len(self.out("submit")), 1 + int(role.proactive))
                self.assertEqual(self.out("feedback")[-1], "二号已归队。")
                self.assertEqual(before, len(self.inputs))
                self.assertFalse(self.out("error") or self.out("discard"))
                await self.host.close()

    async def test_no_tactical_authority_from_social_events_or_chat(self):
        for role in (A, Role((2,), "B")):
            await self.setup_voice(RECALL, RECALL, role=role)
            self.low()
            await self.tick(2)
            await self.hear("小心身后")
            self.assertEqual([i["view"]["actions"] for i in self.inputs], [[], []])
            self.assertFalse(self.out("submit") or self.out("say"))
            self.assertEqual(self.host.activity()["warnings"], 1)
            self.assertEqual(self.out("discard"), ["model_error", "model_error"])

    async def test_communication_a_blocks_external_speech_but_keeps_tactics_and_gestures(self):
        await self.setup_voice({"say": "无权说话。"}, RECALL, role=C, conversation="A")
        await self.tick()
        self.assertFalse(self.inputs[0]["view"]["can_speak"])
        self.assertFalse(self.out("say"))
        self.low()
        await self.tick(2)
        self.assertEqual(self.out("submit")[0]["targets"], [A2])
        await self.setup_voice(expression("beckon"), conversation="A")
        await self.hear("二号招手")
        self.assertEqual(self.out("submit")[0]["tool"], "gesture")
        self.assertFalse(self.inputs[0]["view"]["can_speak"])

    async def test_long_gesture_keeps_its_request_and_only_extends_animation_time(self):
        await self.setup_voice(expression("beckon"))
        self.tools.answers.extend([receipt([A2], "running", "animation_started"),
                                   receipt([A2], "running", "ending", 2),
                                   receipt([A2], "completed", "animation_finished", 3)])
        await self.hear("二号招手")
        write, = self.tools.writes
        self.assertEqual((write["tool"], write["arguments"]["ttl_ms"]), ("gesture", 15000))
        key = write["arguments"]["request_id"]
        self.advance(7)
        await self.tick()
        self.assertEqual(list(self.host.pending), [key])
        self.assertNotIn("动作已结束", "".join(self.out("feedback")))
        self.advance(7)
        await self.tick()
        self.assertFalse(self.host.pending)
        self.assertIn("动作已结束", self.out("feedback")[-1])
        polls = [c["arguments"]["request_id"] for c in self.tools.calls if c["tool"] == "get_actor"]
        self.assertEqual(polls, [key, key])
        await self.hear("二号回来")
        self.assertEqual([(w["tool"], w["arguments"]["ttl_ms"]) for w in self.tools.writes],
                         [("gesture", 15000), ("move", 6000)])
        for tool in ("focus", "position", "cast", "cancel"):
            self.assertEqual(self.host._ttl(tool), 6000)
        self.assertEqual(self.host._ttl("set_rule"), 60000)

    async def test_gesture_execution_window_does_not_extend_decision_freshness_or_timeout(self):
        for seconds, reason in ((1.9, "stale"), (12, "timeout")):
            with self.subTest(seconds=seconds):
                await self.setup_voice(expression("beckon"))
                await self.hear("二号招手", ticks=1)
                self.assertEqual(self.inputs[0]["budget_ms"], 12000)
                self.advance(seconds)
                await self.tick(2)
                self.assertIn(reason, self.out("discard"))
                self.assertFalse(self.tools.writes or self.out("reconsider"))

    async def test_private_speech_and_self_talk_never_leak_to_provider(self):
        await self.setup_voice(dict(say="可以聊。"), conversation="B")
        for phrase in ("让我想想", "我看看", "嗯……", "我该走哪", "随口说说，不用回复"):
            await self.hear(phrase)
        await self.hear("你觉得这条路安全吗", "open")
        self.assertFalse(self.inputs)
        await self.hear("你觉得这条路安全吗")
        self.assertEqual(len(self.inputs), 1)
        self.assertEqual(self.out("say"), ["可以聊。"])
        self.assertFalse(self.out("submit"))
        self.assertNotIn("这条路", json.dumps(self.host.activity(), ensure_ascii=False))

    async def test_chat_does_not_interrupt_live_tracking_or_authorize_a_new_action(self):
        await self.setup_voice(dict(say="我在。"), RECALL)
        self.tools.answers.append(receipt([A2], "running", "tracking"))
        await self.hear("二号打这个")
        key, = self.host.pending
        await self.hear("你在吗")
        await self.hear("讲个笑话")
        self.assertEqual(self.out("say"), ["我在。"])
        self.assertTrue(all(r["view"]["actions"] == [] for r in self.inputs))
        self.assertEqual(list(self.host.pending), [key])
        self.assertEqual(len(self.out("submit")), 1)

    async def test_event_merge_and_speech_interval(self):
        for talk, interval in (("B", 30), ("C", 12)):
            await self.setup_voice(dict(say="小心。"), dict(say="又来了。"), conversation=talk)
            self.tools.events("hit", "hit")
            await self.tick()
            self.advance(.1)
            self.tools.events("lock_changed", "contacts_changed")
            await self.tick()
            self.assertFalse(self.inputs)
            self.advance(.13)
            await self.tick(2)
            self.assertEqual(self.inputs[0]["view"]["events"], ["hit", "lock_changed", "contacts_changed"])
            self.assertEqual(self.host.activity()["merged_events"], 2)
            self.advance(3)
            await self.routine("hit")
            self.assertEqual(self.out("say"), ["小心。"])
            self.advance(interval - 3)
            await self.routine("hit")
            self.assertEqual(self.out("say"), ["小心。", "又来了。"])
            self.assertEqual(self.host.activity()["proactive_lines"], 2)
            self.assertNotIn("get_history", [c["tool"] for c in self.tools.calls])

    async def test_quiet_ticks_do_not_trigger_frames_or_allow_idle_combat(self):
        for talk in "ABC":
            await self.setup_voice({}, RECALL, role=C, conversation=talk)
            await self.tick(12)
            self.assertEqual(len(self.inputs), 1)
            self.advance(61)
            await self.tick(4)
            self.assertEqual(len(self.inputs), 2 if talk == "C" else 1)
            if talk == "C":
                self.assertEqual(self.inputs[-1]["view"]["actions"], [])
                self.assertIn("model_error", self.out("discard"))
            self.assertFalse(self.out("submit"))

    async def test_quiet_invitation_does_not_repeat_until_new_activity(self):
        await self.setup_voice(dict(say="看看风景吧。"), {})
        self.advance(61)
        await self.tick(2)
        self.assertEqual(self.out("say"), ["看看风景吧。"])
        for _ in range(30):
            self.host.reset_provider()
            self.advance(61)
            await self.tick(2)
        self.assertEqual(len(self.inputs), 1)
        await self.hear("嗯")
        self.advance(61)
        await self.tick(2)
        self.assertEqual(len(self.inputs), 2)
        self.assertFalse(self.out("submit"))

    async def test_low_health_preempts_slow_ordinary_chat_without_waiting(self):
        slow = asyncio.get_running_loop().create_future()
        await self.setup_voice({}, slow, RECALL, role=C)
        await self.tick()
        await self.hear("跟我讲讲这里的故事", ticks=1)
        self.low()
        await self.tick(2)
        self.assertTrue(slow.cancelled())
        self.assertEqual(self.out("submit")[0]["tool"], "move")
        self.assertFalse(self.out("say"))

    async def test_low_warning_during_task_no_right_to_cancel(self):
        for answer in (dict(say="小心，血量低。"), dict(action="cancel")):
            await self.setup_voice(answer)
            self.tools.answers.append(receipt([A2], "running", "tracking"))
            await self.hear("打这个")
            original, = self.host.pending
            self.low()
            await self.tick(2)
            view = self.inputs[-1]["view"]
            self.assertTrue(view["can_speak"])
            self.assertEqual(view["actions"], [])
            self.assertEqual(self.out("say"), [answer["say"]] if "say" in answer else [])
            self.assertEqual(list(self.host.pending), [original])
            self.assertEqual(len(self.out("submit")), 1)

    async def test_event_call_budget_reserves_low_hp_and_never_applies_to_player(self):
        await self.setup_voice(*([{}] * 12), dict(say="快撤。"), dict(say="我在。"))
        for _ in range(20):
            self.advance(2)
            await self.routine("contacts_changed")
        self.assertEqual(self.host.activity()["autonomous_calls"], 12)
        self.assertGreater(self.host.activity()["throttled"], 0)
        self.low()
        await self.tick(2)
        self.assertEqual(self.out("say"), ["快撤。"])
        await self.hear("你在吗")
        await self.hear("回来", "ptt", ticks=1)
        self.assertEqual(self.out("say")[-1], "我在。")
        self.assertEqual(self.out("submit")[0]["tool"], "move")

    async def test_budget_for_repeated_low_alerts_even_if_health_oscillates(self):
        await self.setup_voice({}, {}, {}, {}, role=C)
        await self.tick()
        for _ in range(6):
            self.low()
            await self.tick(2)
            self.advance(.1)
            self.tools.field["player"]["hp"] = 900
            await self.tick()
        self.assertEqual(self.host.activity()["autonomous_calls"], 4)
        self.assertEqual(self.host.activity()["throttled"], 3)

    async def test_slow_proactive_provider_cannot_delay_an_emergency(self):
        slow = asyncio.get_running_loop().create_future()
        await self.setup_voice(slow, role=C)
        await self.hear("二号回来", "ptt", ticks=1)
        self.assertEqual(self.out("submit")[0]["targets"], [A2])
        self.assertTrue(slow.cancelled())
        self.assertFalse(self.out("say"))

    async def test_runtime_configuration_validates_before_switch_and_never_widens_slots(self):
        await self.setup_voice()
        start = self.host.activity()
        for opts in (dict(role=Role("all", "A")), dict(role=Role((1,), "C")),
                     dict(role="untrusted"), dict(conversation="invalid"), dict(paused="false")):
            with self.assertRaises(ValueError):
                self.host.reconfigure(**opts)
            self.assertEqual(self.host.activity(), start)
        self.assertFalse(self.host.reconfigure(role=A, conversation="C"))
        self.assertTrue(self.host.reconfigure(role=C, conversation="B"))
        self.assertEqual(self.host.activity()["mode"], "C")
        self.assertEqual(self.host.epoch, 1)
        self.assertEqual(self.host.conversation, "B")
        self.assertEqual(self.out("voice_reset")[-1]["epoch"], 1)
        self.assertTrue(self.host.reconfigure(reset=True))
        self.assertEqual(self.host.epoch, 2)

    async def test_role_change_cancels_ignored_model_and_isolates_receipts(self):
        gate = asyncio.Event()

        async def provider(req):
            if req["view"]["persona"] == "甲":
                try:
                    await gate.wait()
                except asyncio.CancelledError:
                    await gate.wait()
            return wire.respond(req, dict(say=req["view"]["persona"]), at_ms=self.ms)

        await self.setup_voice(provider=provider, role=Role((2,), "A", persona="甲"))
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        await self.hear("回来")
        await self.hear("在吗", ticks=1)
        previous = self.host.epoch
        self.host.reconfigure(role=Role((2,), "A", persona="乙"))
        self.assertGreater(self.host.epoch, previous)
        gate.set()
        await self.tick()
        await self.hear("刚才你做了什么")
        self.assertIn("没有可核实", self.out("feedback")[-1])
        await self.hear("在吗")
        self.assertEqual(self.out("say"), ["乙"])
        self.assertEqual(self.inputs[-1]["view"]["history"], [])
        self.assertEqual(len(self.out("submit")), 1)

    async def test_pause_stops_inputs_keeps_polling_and_resume_has_no_replay(self):
        await self.setup_voice()
        await self.hear("回来")
        key, = self.host.pending
        self.host.reconfigure(paused=True)
        self.index += 1
        self.assertFalse(self.host.feed(self.event("start", source="ptt")))
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "completed", "arrived", 2))
        await self.tick()
        self.assertFalse(self.host.pending)
        self.assertNotIn("二号已归队。", self.out("feedback"))
        self.host.reconfigure(paused=False)
        await self.tick()
        self.assertEqual(len(self.out("submit")), 1)
        await self.hear("刚才你做了什么")
        self.assertIn("没有可核实", self.out("feedback")[-1])
        await self.hear("二号回来")
        self.assertEqual(len(self.out("submit")), 2)

    async def test_provider_reset_preserves_start_final_local_action_and_review(self):
        await self.setup_voice(dict(say="新的连接。"), context_enabled=True)
        self.start_turn("wake")
        self.host.reset_provider()
        self.assertTrue(self.host.feed(self.event("final", text="二号回来")))
        self.host.reset_provider()
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        await self.tick()
        self.host.reset_provider()
        self.assertEqual((self.host.epoch, len(self.out("submit"))), (0, 1))
        await self.hear("刚才二号做了什么", "ptt")
        self.assertEqual(self.out("feedback")[-1], "二号已归队。")
        await self.hear("在吗", ticks=4)
        self.assertEqual(self.inputs[-1]["view"]["history"], [])
        self.assertEqual(self.out("say"), ["新的连接。"])

    async def test_provider_reset_discards_queued_conversation_before_delivery(self):
        await self.setup_voice(dict(say="新会话。"), allow_speech_provider=True)
        self.start_turn("ptt")
        self.assertTrue(self.host.feed(self.event("final", text="旧控制台的转写")))
        self.host.reset_provider()
        await self.tick(2)
        self.assertFalse(self.inputs)
        await self.hear("你好")
        self.assertEqual(self.out("say"), ["新会话。"])
        self.assertNotIn("旧控制台", json.dumps(self.inputs, ensure_ascii=False))

    async def test_switch_during_inflight_game_reply_cannot_speak_in_new_mode(self):
        class SwitchDuringWrite(MagicTools):
            async def __call__(inner, tool, **args):
                if tool == "move":
                    self.host.reconfigure(conversation="B")
                return await super(SwitchDuringWrite, inner).__call__(tool, **args)

        await self.setup_voice(tools=SwitchDuringWrite(magic()))
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        await self.hear("回来")
        self.assertFalse(self.out("feedback") or self.host.pending)
        self.assertEqual(self.host.conversation, "B")
        await self.hear("刚才做了什么")
        self.assertIn("没有可核实", self.out("feedback")[-1])

    async def test_detached_actor_does_not_delay_new_local_order_to_other_slot(self):
        await self.setup_voice(role=Role((1, 2), "A", persona="甲"))
        self.tools.answers.append(receipt([A2], "running", "tracking"))
        await self.hear("二号打这个")
        old, = self.host.pending
        self.host.reconfigure(role=Role((1, 2), "A", persona="乙"))
        self.tools.answers.extend([receipt([A1], "completed", "arrived"),
                                   receipt([A2], "completed", "target_down", 2)])
        await self.hear("一号回来", "ptt", ticks=1)
        self.assertEqual(self.out("submit")[-1]["targets"], [A1])
        self.assertEqual(self.out("feedback")[-1], "一号已归队。")
        await self.tick()
        self.assertNotIn(old, self.host.pending)
        self.assertNotIn("目标已倒下", "".join(self.out("feedback")))

    async def test_provider_reset_stops_model_but_not_explicit_game_work(self):
        future = asyncio.get_running_loop().create_future()
        await self.setup_voice(future)
        await self.hear(FOLLOW, ticks=1)
        self.host.reset_provider()
        await self.tick()
        self.assertTrue(future.cancelled())
        self.assertFalse(self.out("submit"))

        class ResetDuringMove(MagicTools):
            async def __call__(inner, tool, **args):
                if tool == "move":
                    self.host.reset_provider()
                return await super(ResetDuringMove, inner).__call__(tool, **args)

        await self.setup_voice(tools=ResetDuringMove(magic()))
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        await self.hear("二号回来")
        self.assertEqual(self.out("feedback"), ["二号已归队。"])
        self.assertEqual(len(self.out("submit")), 1)

    async def test_lifecycle_events_and_rest_control_drop_prior_intents(self):
        for event in ("world", "loading", "control_changed", "gone", "summoned", "death", "perception"):
            with self.subTest(event=event):
                await self.setup_voice(PLAN)
                await self.hear(FOLLOW, ticks=1)
                self.advance(.1)
                if event == "world":
                    self.tools.field["context"]["world_id"] = "W3"
                elif event == "loading":
                    self.tools.field["control"] = "loading"
                elif event == "perception":
                    self.tools.field.update(perception="party", contacts=[])
                else:
                    self.tools.events(event, subject=A2 if event in ("gone", "summoned") else None)
                await self.tick()
                self.assertGreater(self.host.epoch, 0)
                self.assertFalse(self.out("submit") or self.out("say"))
