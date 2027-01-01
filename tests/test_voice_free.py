"""Hands-free speech is a decision request, never a local short order."""
import asyncio
import contextlib
import io
import sys
import unittest
from unittest.mock import patch

import voice_contract as wire
from agent.role import focus
from echo_voice import arguments
from harness._acp import prompt
from harness.speech import filter_intent
from test_role_host import A2
from test_role_tactics import receipt
from test_voice_role import VoiceFixture
from tools.voice_session import voice_args


class Startup(unittest.TestCase):
    def test_real_model_advice_survives_a_separate_unissued_promise(self):
        advice = "前面有个目标，要过去还是绕开？"
        promise = "我跟着你，你定方向就行。"
        for line in (advice + promise, promise + advice):
            self.assertEqual(filter_intent({"say": line}, ambient=True), {"say": advice})
            self.assertFalse(filter_intent({"say": line}))
        for line in (promise, "前面有个目标，我跟着你。", advice + "actions 为空。"):
            self.assertFalse(filter_intent({"say": line}, ambient=True))

    def parse(self, *args):
        with patch.object(sys, "argv", ["echo_voice", *args]), contextlib.redirect_stderr(io.StringIO()):
            return arguments()

    def test_continuous_dsh_uses_tactical_mode_with_the_same_grant(self):
        for mode in ("free", "wake", "ptt"):
            args = self.parse(*voice_args(None, True, "dsh", True, mode))
            self.assertEqual((args.mode, args.slots, args.listen, args.asr),
                             ("A" if mode == "ptt" else "C", (1,), mode, "sensevoice"))
            self.assertEqual(args.conversation, None if mode == "ptt" else "B")
            self.assertTrue(args.share_transcript)
            self.assertEqual(args.tts, "sapi")
        self.assertIsNone(self.parse(*voice_args(None, True, "dsh", False)).listen)
        self.assertEqual(self.parse(*voice_args(None, True, "dsh", True)).listen, "ptt")

    def test_explicit_share_and_compatible_provider_required(self):
        for provider in ("local", "mcode", "dsh"):
            for listen in ("free", "wake"):
                with self.assertRaises(ValueError):
                    voice_args(None, False, provider, False, listen)
        for extra in (("--provider", "dsh"), ("--provider", "mcode", "--share-transcript"),
                      ("--provider", "local")):
            with self.assertRaises(SystemExit):
                self.parse("--mode", "A", "--slots", "2", "--listen", "free", *extra)


class FreeTurns(VoiceFixture):
    async def prepare(self, *answers, share=True):
        await self.begin(*answers, local_commands=True, context_enabled=True, semantic=True,
                         spoken_feedback=True, coalesce_feedback=True, conversation="B",
                         allow_speech_provider=share)

    async def room(self, line, source="free"):
        self.start_turn(source)
        self.assertTrue(self.host.feed(self.event("final", text=line)))
        await self.tick(5)

    async def test_short_phrases_do_not_bypass_agent_even_if_they_are_commands(self):
        for source in ("free", "wake"):
            await self.prepare({}, {}, {}, {"say": "你说，我在听。"})
            for text in ("二号回来", "打这个", "停下", "我在想要不要先撤。"):
                await self.room(text, source)
            self.assertEqual([r["source"] for r in self.inputs], [source]*4)
            self.assertIn("持续拾音", prompt(self.inputs[0]))
            self.assertEqual(self.out("say"), ["你说，我在听。"])
            self.assertFalse(self.tools.writes or self.out("acknowledge"))
            await self.host.close()

    async def test_reply_silence_order_and_verified_result(self):
        await self.prepare({"say": "我看见了。"}, {}, focus("force", "E1") | {"say": "我来。"})
        await self.room("你看得见他吗？")
        await self.room("我刚才是跟旁边的人聊天。")
        await self.room("你能帮忙对付我瞄着的那个家伙吗？")
        self.assertEqual(self.out("say"), ["我看见了。"])
        self.assertEqual(self.out("acknowledge"), ["我来。"])
        write, = self.tools.writes
        self.assertEqual(write["arguments"]["targets"], [A2])
        self.assertEqual(write["arguments"]["policy"]["enemy_id"], "E1")
        self.tools.events("result_changed", request_id=write["arguments"]["request_id"])
        self.tools.answers.append(receipt([A2], "completed", "target_down", 2))
        await self.tick(3)
        self.assertIn("目标已倒下", self.out("feedback")[-1])

    async def test_negated_quoted_and_ungranted_are_read_only(self):
        for text in ("刚才他说回来。", "二号别打这个", "一号过来", "如果让你打他呢？"):
            await self.prepare({"action": "recall"})
            await self.room(text)
            self.assertFalse(self.inputs[0]["view"]["actions"])
            self.assertFalse(self.tools.writes)
            await self.host.close()

    async def test_cold_recall_rebuilds_only_for_current_speaker_and_actor(self):
        for change in ("same", "revoked", "interrupted", "no_frame", "late_attack"):
            with self.subTest(change=change):
                answer = asyncio.Future()
                await self.prepare(answer)
                attack = change == "late_attack"
                await self.room("二号帮我对付他。" if attack else "二号，马上归队，回到我身边。")
                self.assertEqual(len(self.inputs), 1)
                if change == "no_frame":
                    self.now += 6.5
                else:
                    self.advance(6.5)
                if change == "revoked":
                    self.tools.field["grants"] = []
                if change == "interrupted":
                    await self.tick(2)
                    self.start_turn("free")
                if not answer.cancelled():
                    answer.set_result(focus("force", "E1") if attack else {"action": "recall"})
                await self.tick(4)
                self.assertEqual(len(self.tools.writes), int(change == "same"))
                if change == "same":
                    write, = self.tools.writes
                    self.assertEqual(write["arguments"]["context"], self.tools.field["context"])
                    self.assertEqual(write["arguments"]["targets"], [A2])
                await self.host.close()

    async def test_no_share_and_no_fallback_on_provider_failure(self):
        for share in (True, False):
            await self.prepare(OSError(), share=share)
            await self.room("回来")
            self.assertEqual(len(self.inputs), int(share))
            self.assertFalse(self.tools.writes)
            await self.room("回来", "ptt")
            self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])
            await self.host.close()

    async def test_background_silence_does_not_forget_inflight_receipt(self):
        await self.prepare({"action":"recall", "say":"我这就来。"}, {})
        await self.room("来我身边。")
        await self.room("这是我自己嘀咕的。")
        key, = self.host.pending
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "completed", "arrived", 2))
        await self.tick(2)
        self.assertIn("已归队", self.out("feedback")[-1])
        self.assertEqual(len(self.tools.writes), 1)

    async def test_agent_can_decline_a_review_or_ask_for_verified_feedback(self):
        await self.prepare({"action": "recall"}, {}, {"review": True})
        await self.room("来找我吧。")
        key, = self.host.pending
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "completed", "arrived", 2))
        await self.tick(4)
        previous = len(self.out("feedback"))
        await self.room("怎么样了？")
        self.assertEqual(self.inputs[-1]["source"], "free")
        self.assertFalse(self.inputs[-1]["view"]["actions"])
        self.assertEqual(len(self.out("feedback")), previous)
        await self.room("交代你的那件事，办妥了没？")
        self.assertEqual(len(self.out("feedback")), previous + 1)
        self.assertIn("已归队", self.out("feedback")[-1])
        self.assertEqual(len(self.tools.writes), 1)
        self.assertFalse(self.out("say"))

    async def test_review_is_a_standalone_request_only_for_allowed_ambient_speech(self):
        await self.prepare({})
        await self.room("执行了吗？")
        req, = self.inputs
        stamp = req["at_ms"]
        review = wire.respond(req, {"review": True}, at_ms=stamp)
        self.assertEqual(wire.accept(req, review, at_ms=stamp), {"review": True})
        for changed in (dict(source="player"), dict(source="review"),
                        dict(view=req["view"] | {"can_speak": False})):
            with self.assertRaises(ValueError):
                wire.accept(req | changed, review, at_ms=stamp)
        for intent in ({"review": 1}, {"review": True, "say": "我到了。"},
                       {"review": True, "action": "recall"}, {"review": False}):
            with self.assertRaises(ValueError):
                wire.accept(req, review | {"intent": intent}, at_ms=stamp)

    async def test_interrupt_and_recheck_lock(self):
        result = asyncio.Future()
        await self.prepare(result)
        await self.room("帮我对付锁定的敌人。")
        self.advance(.2)
        self.tools.field["player"]["enemy_id"] = None
        result.set_result(focus("force", "E1") | {"say": "我来。"})
        await self.tick(3)
        self.assertFalse(self.tools.writes or self.out("acknowledge"))
