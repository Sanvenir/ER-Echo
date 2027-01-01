"""One model turn, one checked write, and two separately timed voice lines."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import voice_contract as wire
from agent.role import focus
from test_role_host import A2
from test_role_tactics import receipt
from test_voice_role import VoiceFixture
from voice.presentation import Replies


ACK = "这家伙交给我。"
COMMAND = focus("force", "E1") | {"say": ACK}


class ActionSpeech(VoiceFixture):
    async def prepare(self, response=COMMAND, **options):
        await self.begin(response, local_commands=True, semantic=True,
                         allow_speech_provider=True, context_enabled=True,
                         spoken_feedback=True, coalesce_feedback=True, **options)

    async def ask(self, text="二号，帮我攻击他。"):
        self.start_turn("ptt")
        self.assertTrue(self.host.feed(self.event("final", text=text)))
        await self.tick(5)

    async def update(self, state, code, revision):
        key = self.tools.writes[0]["arguments"]["request_id"]
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], state, code, revision))
        await self.tick(2)

    async def test_speech_begins_after_acceptance_and_reports_only_evidence(self):
        await self.prepare()
        await self.ask()
        write, = self.tools.writes
        self.assertEqual(write["tool"], "focus")
        self.assertEqual(write["arguments"]["policy"], COMMAND["policy"])
        self.assertNotIn("say", write["arguments"])
        self.assertEqual(self.out("acknowledge"), [ACK])
        kinds = [k for k, _ in self.log]
        self.assertLess(kinds.index("receipt"), kinds.index("acknowledge"))
        self.advance(.43)
        await self.tick()
        self.assertFalse(self.out("feedback") or self.out("say"))
        await self.update("running", "tracking", 2)
        self.assertEqual(self.out("feedback"), ["二号正在追踪目标。"])
        await self.update("completed", "target_down", 3)
        self.assertEqual(self.out("feedback")[-1], "二号的目标已倒下。")
        self.assertEqual(len(self.tools.writes), 1)
        self.assertEqual(self.out("acknowledge"), [ACK])
        self.assertEqual(len(self.inputs), 1)

    async def test_single_explicit_slot_is_equivalent_only_for_the_bound_companion(self):
        for n in (2, 1):
            await self.prepare(COMMAND | {"slots": [n]})
            await self.ask()
            self.assertEqual(len(self.tools.writes), int(n == 2))
            self.assertEqual(self.out("acknowledge"), [ACK] if n == 2 else [])
            await self.host.close()

    async def test_initial_terminal_and_refused_orders_skip_ack(self):
        for reply, expected in (
                (receipt([A2], "completed", "target_down"), "目标已倒下"),
                (receipt([A2], "failed", "target_lost"), "失去了目标"),
                (dict(ok=False, code="not_found"), "找不到指定目标"),
                (dict(ok=False, code="unknown_result"), "尚未确认")):
            with self.subTest(expected=expected):
                await self.prepare()
                self.tools.answers.append(reply)
                await self.ask()
                self.assertFalse(self.out("acknowledge") or self.out("say"))
                self.assertIn(expected, "".join(self.out("feedback")))
                self.assertEqual(len(self.tools.writes), 1)
                await self.host.close()

    async def test_filtering_a_bad_line_preserves_action(self):
        for line in ("actions 为空。", "我已经击败了它。"):
            await self.prepare(COMMAND | {"say": line})
            await self.ask()
            self.assertFalse(self.out("acknowledge") or self.out("say"))
            await self.update("failed", "target_lost", 2)
            self.assertIn("失去了目标", self.out("feedback")[-1])
            self.assertEqual(len(self.tools.writes), 1)
            await self.host.close()

    async def test_no_promise_or_inferred_order_in_pure_dialogue(self):
        await self.prepare({"say": "看见了，在你前方八米左右。你血掉了些，我先靠过去。"})
        await self.ask("你能看见我瞄着的敌人吗？")
        self.assertFalse(self.tools.writes or self.out("say") or self.out("acknowledge"))

    async def test_new_target_while_deciding_does_not_get_the_old_order(self):
        result = asyncio.Future()
        await self.prepare(result)
        await self.ask()
        self.advance(.1)
        self.tools.field["player"]["enemy_id"] = None
        result.set_result(COMMAND)
        await self.tick(4)
        self.assertFalse(self.out("acknowledge") or self.tools.writes)
        self.assertEqual(self.out("clarify")[-1]["reason"], "lock_changed")

    async def test_interruption_during_write_revokes_ack_and_prevents_retry(self):
        await self.prepare()
        tools = self.host.call
        async def delayed(tool, **args):
            result = await tools(tool, **args)
            if tool == "focus":
                self.start_turn("ptt")
            return result
        self.host.call = delayed
        await self.ask()
        self.assertFalse(self.out("acknowledge") or self.out("say"))
        self.assertEqual(len(self.tools.writes), 1)


class Presentation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.player = Mock()
        self.player.receive.return_value = True

    def start(self):
        replies = Replies("role", SimpleNamespace(tts="off", subtitles="console", mood="auto"),
                          Mock(), Mock())
        replies.player = self.player
        self.addCleanup(replies.interrupt)
        replies.say(ACK, 0, acknowledgement=True)
        replies.say("二号正在追踪目标。", 0, follow_up=True)
        replies.say("二号的目标已倒下。", 0, follow_up=True)
        self.assertEqual(self.player.receive.call_count, 1)
        self.player.interrupt.assert_not_called()
        return replies

    async def test_fast_result_waits_for_ack_and_replaces_progress(self):
        replies = self.start()
        replies.played(wire.event("played", "role", 1, 0, part=1, status="done"))
        self.assertEqual([call.args[0]["text"] for call in self.player.receive.call_args_list],
                         [ACK, "二号的目标已倒下。"])

    async def test_skip_drops_both_lines(self):
        replies = self.start()
        replies.interrupt()
        replies.played(wire.event("played", "role", 1, 0, part=1, status="done"))
        self.assertEqual(self.player.receive.call_count, 1)
