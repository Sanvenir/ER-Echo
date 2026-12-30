"""Public synthetic receipts and VAD races. No hardware or external providers."""
import asyncio

from test_role_host import A1, A2
from test_role_magic import C, magic
from test_role_tactics import receipt
from test_voice_role import VoiceFixture
from test_voice_role_v2 import BOTH, healers


class InterruptionRaces(VoiceFixture):
    async def setup_voice(self, *args, context=True, **opts):
        await self.begin(*args, local_commands=True, context_enabled=context, spoken_feedback=True,
                         coalesce_feedback=True, **opts)

    async def issue(self, text, source="ptt"):
        self.start_turn(source)
        self.assertTrue(self.host.feed(self.event("final", text=text)))
        await self.tick()

    def probe(self, source, *, notify=True):
        if notify:
            self.host.interrupt_playback(tentative=True)
        self.start_turn(source)

    def abort(self):
        self.assertTrue(self.host.feed(self.event("abort")))

    async def poll(self, key, result):
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(result)
        await self.tick()

    async def test_echo_during_or_before_poll_delivers_new_evidence_once(self):
        for mode in ("wake", "open"):
            for during in (True, False):
                for notify in (True, False):
                    with self.subTest(mode=mode, during=during, notify=notify):
                        await self.setup_voice()
                        await self.issue("二号回来")
                        key, = self.host.pending
                        self.probe(mode, notify=notify)
                        if not during:
                            self.abort()
                        await self.poll(key, receipt([A2], "completed", "arrived", 2))
                        if during:
                            self.assertFalse(self.out("feedback"))
                            self.abort()
                        await self.tick()
                        self.probe(mode)
                        self.abort()
                        await self.tick()
                        self.assertEqual(self.out("feedback"), ["二号已归队。"])
                        self.assertEqual(len(self.out("submit")), 1)
                        self.assertFalse(self.inputs)

    async def test_explicit_skip_and_switch_do_not_revive_during_echo(self):
        for when in ("before", "during", "after", "device"):
            with self.subTest(when=when):
                await self.setup_voice()
                await self.issue("奶我")
                key, = self.host.pending
                if when == "before":
                    self.host.interrupt_playback()
                self.probe("wake")
                if when == "during":
                    self.host.interrupt_playback()
                await self.poll(key, receipt([A2], "completed", "effect_unknown", 2))
                if when == "after":
                    self.host.interrupt_playback()
                if when == "device":
                    self.host.discard_speech()
                    self.assertFalse(self.host.feed(self.event("abort")))
                else:
                    self.abort()
                await self.tick()
                self.assertFalse(self.out("feedback"))
                await self.issue("治疗成功了吗")
                self.assertEqual(self.out("feedback"), ["二号施法结束，效果尚未确认。"])
                self.assertEqual(len(self.out("submit")), 1)

    async def test_verified_open_input_takes_precedence_over_first_member_result(self):
        await self.setup_voice(role=BOTH)
        await self.issue("一号回来")
        key, = self.host.pending
        self.probe("open")
        await self.poll(key, receipt([A1], "completed", "arrived", 2))
        self.assertFalse(self.out("feedback"))
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        self.assertTrue(self.host.feed(self.event("final", text="二号回来")))
        await self.tick(2)
        self.assertEqual(self.out("feedback"), ["二号已归队。"])
        self.assertEqual([w["targets"] for w in self.out("submit")], [[A1], [A2]])

    async def test_missing_abort_does_not_hold_back_a_fresh_result_forever(self):
        await self.setup_voice()
        await self.issue("二号回来")
        key, = self.host.pending
        self.probe("open")
        self.advance(30.1)
        await self.poll(key, receipt([A2], "expired", "deadline", 2))
        self.assertEqual(self.out("feedback"), ["二号的指令已过期。"])
        self.assertFalse(self.host.feed(self.event("abort")))

    async def test_two_passive_starts_cannot_consume_or_duplicate_receipt(self):
        await self.setup_voice()
        await self.issue("二号回来")
        key, = self.host.pending
        self.probe("wake")
        old_abort = self.event("abort")
        await self.poll(key, receipt([A2], "completed", "arrived", 2))
        self.probe("wake")
        self.assertFalse(self.host.feed(old_abort))
        await self.tick()
        self.assertFalse(self.out("feedback"))
        self.abort()
        await self.tick(2)
        self.assertEqual(self.out("feedback"), ["二号已归队。"])

    async def test_stale_or_detached_receipt_is_not_spoken_on_abort(self):
        for mode in ("old", "gesture", "actor"):
            await self.setup_voice()
            await self.issue("二号回来")
            key, = self.host.pending
            self.probe("wake")
            await self.poll(key, receipt([A2], "completed", "arrived", 2))
            if mode == "old":
                self.advance(2.1)
                self.abort()
            elif mode == "gesture":
                self.tools.events("player_order")
            else:
                self.advance(.1)
                f = self.tools.field
                f["grants"][1] = f["party"][1]["target"] = dict(slot=2, actor_id="A8")
            await self.tick()
            self.assertFalse(self.out("feedback"))
            await self.issue("刚才你做了什么")
            if mode == "old":
                self.assertEqual(self.out("feedback"), ["二号已归队。"])
            else:
                self.assertIn("没有可核实", self.out("feedback")[-1])

    async def test_late_model_line_never_returns_after_false_wake_or_device_change(self):
        for switch in (True, False):
            future = asyncio.get_running_loop().create_future()
            await self.setup_voice(future, role=C)
            self.probe("open")
            if switch:
                self.host.discard_speech()
            else:
                self.abort()
            future.set_result(dict(say="旧台词。"))
            await self.tick(2)
            self.assertFalse(self.out("say") or self.out("feedback") or self.out("submit"))
            self.assertIn("stale speech", self.out("discard"))

    async def test_mode_c_inflight_action_under_false_wake_has_one_receipt(self):
        future = asyncio.get_running_loop().create_future()
        await self.setup_voice(future, {}, role=C)
        self.probe("open")
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        future.set_result(dict(action="recall"))
        await self.tick(4)
        self.assertEqual([w["targets"] for w in self.out("submit")], [[A2]])
        self.assertFalse(self.out("feedback"))
        self.assertEqual(len(self.inputs), 1)
        self.abort()
        await self.tick(2)
        self.assertEqual(self.out("feedback"), ["二号已归队。"])
        self.assertFalse(self.out("say"))

    async def test_mixed_terminal_result_does_not_wait_for_teammate_progress(self):
        for code, state, expected in (("no_fp", "failed", "蓝量不足"),
                                       ("effect_observed", "completed", "观察到施法效果"),
                                       ("effect_unknown", "completed", "效果尚未确认")):
            await self.setup_voice(role=BOTH, field=healers())
            result = receipt([A1, A2], state, code)
            result["data"]["outcomes"][1].update(state="accepted", code="queued")
            self.tools.answers.append(result)
            await self.issue("全体奶我")
            self.assertIn(expected, self.out("feedback")[-1])
            self.assertIn("二号的施法指令还在排队", self.out("feedback")[-1])
            key, = self.host.pending
            self.probe("wake")
            result["data"]["revision"] = 2
            result["data"]["outcomes"][1].update(state="completed", code="effect_unknown")
            await self.poll(key, result)
            self.abort()
            await self.tick()
            self.assertIn(expected, self.out("feedback")[-1])
            self.assertIn("效果尚未确认", self.out("feedback")[-1])
            await self.issue("刚才二号治疗成功了吗")
            self.assertEqual(self.out("feedback")[-1], "二号施法结束，效果尚未确认。")
            self.assertEqual(len(self.out("submit")), 1)

    async def test_precheck_reason_is_bound_to_the_requested_task(self):
        field = magic()
        field["party"][1]["fp"] = 0
        await self.setup_voice(field=field)
        await self.issue("奶我")
        await self.issue("刚才归队成功了吗")
        self.assertIn("没有可核实", self.out("feedback")[-1])
        await self.issue("刚才二号为什么没奶上")
        self.assertIn("蓝量不足", self.out("feedback")[-1])
        self.assertFalse(self.inputs or self.out("submit"))

    async def test_deduplicated_order_keeps_receipt_with_or_without_dialogue(self):
        for context in (True, False):
            await self.setup_voice(context=context)
            self.tools.answers.append(receipt([A2], "running", "tracking"))
            await self.issue("打这个")
            await self.issue("打这个")
            await self.issue("刚才二号做了什么")
            self.assertEqual(self.out("feedback"), ["二号正在追踪目标。"] * 2)
            self.assertEqual(len(self.out("submit")), 1)

    async def test_duplicate_after_lost_lookup_cannot_reuse_stale_tracking_as_evidence(self):
        await self.setup_voice()
        self.tools.answers.append(receipt([A2], "running", "tracking"))
        await self.issue("二号打这个")
        second, = self.host.pending
        await self.poll(second, dict(ok=False, code="unknown_result"))
        await self.issue("二号打这个")
        await self.issue("刚才二号做了什么")
        self.assertIn("尚未确认", self.out("feedback")[-1])
        self.assertEqual(len(self.out("submit")), 1)

    async def test_group_expansion_keeps_old_slot_and_narrowing_excludes_other_slots(self):
        await self.setup_voice(role=BOTH)
        self.tools.answers.extend([receipt([A2], "running", "tracking"),
                                   receipt([A1], "running", "tracking")])
        await self.issue("二号打这个")
        second, = self.host.pending
        await self.issue("全体打这个")
        self.assertEqual(self.out("feedback")[-1], "一号、二号正在追踪目标。")
        await self.issue("刚才二号做了什么")
        self.assertEqual(self.out("feedback")[-1], "二号正在追踪目标。")
        await self.issue("二号打这个")
        await self.poll(second, receipt([A2], "failed", "target_lost", 2))
        self.assertEqual(self.out("feedback")[-1], "二号失去了目标。")
        await self.issue("刚才一号做了什么")
        self.assertIn("没有可核实", self.out("feedback")[-1])
        self.assertEqual([w["targets"] for w in self.out("submit")], [[A2], [A1]])
