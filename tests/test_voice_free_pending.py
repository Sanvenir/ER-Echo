"""Free capture is tentative. Exercise host races with a fake clock and provider."""
import asyncio

from agent.role import Role, focus
from test_role_host import A1, A2
from test_role_magic import magic
from test_role_tactics import receipt
from test_voice_role import VoiceFixture
from test_voice_tactical_host import quiet_field


class FreePending(VoiceFixture):
    async def launch(self, *answers):
        await self.begin(*answers, role=Role((2,), "C", tactical=True), field=quiet_field(),
                         local_commands=True, context_enabled=True, semantic=True,
                         spoken_feedback=True, coalesce_feedback=True, conversation="B",
                         allow_speech_provider=True)

    def confirm(self, text):
        self.assertTrue(self.host.feed(self.event("final", text=text)))

    async def ask(self, text):
        self.start_turn("free")
        self.confirm(text)
        await self.tick(3)

    def reject(self):
        self.assertTrue(self.host.feed(self.event("abort")))

    async def test_false_onset_keeps_reply_and_does_not_spin(self):
        answer = asyncio.Future()
        await self.launch(answer)
        await self.ask("你看见了吗？")
        version = self.host._feedback.version
        interrupts = self.out("interrupt")
        self.start_turn("free")
        answer.set_result({"say": "我看见了。"})
        await self.tick(4)
        self.assertEqual(self.host._feedback.version, version)
        self.assertEqual(self.out("interrupt"), interrupts)
        self.assertTrue(self.host.turn.task.done())
        self.assertFalse(self.out("say") or self.out("speech_drop") or self.tools.writes)
        self.assertGreater(self.host._wait_timeout(), 0)
        self.reject()
        await self.tick(4)
        self.assertEqual(self.out("say"), ["我看见了。"])
        self.assertEqual(len(self.inputs), 1)

    async def test_queued_final_waits_for_the_next_segment(self):
        await self.launch({"action": "recall"})
        self.start_turn("free")
        self.confirm("回到我身边。")
        self.start_turn("free")
        await self.tick(4)
        self.assertFalse(self.inputs or self.tools.writes)
        self.assertGreater(self.host._wait_timeout(), 0)
        self.reject()
        await self.tick(4)
        self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])
        self.assertEqual(self.out("voice_route")[0]["input_turn"], 1)

    async def test_old_action_waits_and_rechecks_lock_binding_and_age(self):
        for change in ("none", "switch_back", "revoke", "late"):
            with self.subTest(change=change):
                answer = asyncio.Future()
                await self.launch(answer)
                await self.ask("对付我锁定的敌人。")
                self.start_turn("free")
                answer.set_result(focus("force", "E1", chase_m=25))
                await self.tick(3)
                self.assertFalse(self.tools.writes)
                self.advance(4.1 if change == "late" else .3)
                if change == "switch_back":
                    self.tools.events("lock_changed")
                elif change == "revoke":
                    self.tools.field["grants"] = []
                await self.tick()
                self.assertFalse(self.tools.writes)
                if change == "revoke":
                    self.assertIsNone(self.host.turn)
                    self.assertIsNone(self.host._passive)
                else:
                    self.reject()
                await self.tick(3)
                self.assertEqual(len(self.tools.writes), int(change == "none"))
                if change == "none":
                    write, = self.tools.writes
                    self.assertEqual(write["arguments"]["context"], self.tools.field["context"])
                await self.host.close()

    async def test_true_interruption_fences_ready_and_pending_decisions(self):
        for done in (True, False):
            with self.subTest(done=done):
                answer = asyncio.Future()
                await self.launch(answer, {})
                await self.ask("过来。")
                version = self.host._feedback.version
                self.start_turn("free")
                if done:
                    answer.set_result({"action": "recall"})
                await self.tick(3)
                self.assertFalse(answer.cancelled() or self.tools.writes)
                self.confirm("先别回来了。")
                self.assertGreater(self.host._feedback.version, version)
                await self.tick(4)
                self.assertEqual(answer.cancelled(), not done)
                self.assertEqual([r["text"] for r in self.inputs], ["过来。", "先别回来了。"])
                self.assertFalse(self.tools.writes)
                await self.host.close()

    async def test_receipt_polled_once_while_input_pending_and_survives_real_chat(self):
        await self.launch({"action": "recall"}, {})
        await self.ask("过来。")
        key, = self.host.pending
        self.start_turn("free")
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "completed", "arrived", 2))
        await self.tick(3)
        queries = [c["arguments"]["request_id"] for c in self.tools.calls if c["tool"] == "get_actor"]
        self.assertEqual(queries, [key])
        self.assertFalse(self.host.pending)
        self.assertFalse(any("我回来了" in line for line in self.out("feedback")))
        self.confirm("天色真好。")
        await self.tick(4)
        self.assertEqual(sum("我回来了" in line for line in self.out("feedback")), 1)
        self.assertEqual(len(self.tools.writes), 1)

    async def test_expiry_during_pending_is_not_extended_by_abort(self):
        answer = asyncio.Future()
        await self.launch(answer)
        await self.ask("过来。")
        self.start_turn("free")
        answer.set_result({"action": "recall"})
        await self.tick(3)
        self.advance(self.inputs[0]["budget_ms"] / 1000)
        await self.tick()
        self.assertIn("timeout", self.out("discard"))
        self.reject()
        await self.tick(3)
        self.assertFalse(self.tools.writes)

    async def test_manual_input_still_preempts_at_start(self):
        for source in ("ptt", "text"):
            with self.subTest(source=source):
                answer = asyncio.Future()
                await self.launch(answer)
                await self.ask("看见敌人了吗？")
                self.start_turn("free")
                late = self.event("final", text="回来")
                self.start_turn(source)
                await self.tick()
                self.assertTrue(answer.cancelled())
                self.assertFalse(self.host.feed(late))
                self.confirm("二号回来")
                await self.tick(3)
                self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])
                await self.host.close()

    async def test_quoted_stop_cannot_suppress_autonomy(self):
        answer = asyncio.Future()
        await self.launch(answer)
        await self.ask("刚才他说别打了。")
        self.assertFalse(self.inputs[0]["view"]["actions"])
        self.assertLess(self.host._tactics.quiet_until, self.ms + 10000)
        answer.set_result({})
        await self.tick(3)
        self.assertLess(self.host._tactics.quiet_until, self.ms + 10000)
        self.assertFalse(self.tools.writes)

    async def test_onset_between_groups_keeps_only_original_submitted_request(self):
        field = magic()
        field["party"][0]["spells"] = [dict(field["party"][1]["spells"][0], spell_id=303)]
        await self.begin(field=field, role=Role((1, 2), "A"), local_commands=True)

        async def listen_during_write(tool, **arguments):
            reply = await self.tools(tool, **arguments)
            if tool == "cast" and len(self.tools.writes) == 1:
                self.start_turn("free")
            return reply

        self.host.call = listen_during_write
        self.start_turn("ptt")
        self.confirm("全体奶我")
        await self.tick(2)
        original, = self.tools.writes
        self.assertEqual(original["arguments"]["targets"], [A1])
        self.reject()
        await self.tick(3)
        self.assertEqual(self.tools.writes, [original])
        self.assertEqual(set(self.host.pending), {original["arguments"]["request_id"]})
