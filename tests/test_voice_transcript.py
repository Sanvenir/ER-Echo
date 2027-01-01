"""V3.2.1. A transcript is fallible language, never an extra game writer."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from agent.role import Role, position
from echo_session import SessionOptions, profiles
from test_role_magic import magic
from test_role_host import A2
from test_role_tactics import receipt
from test_voice_role import VoiceFixture
import voice_contract as wire
from voice.live import Settings, Speech


NAMES = ("小兰", "晓岚")


class RoleSettings(unittest.TestCase):
    def test_local_spelling_list_is_scoped_to_the_current_role(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "roles.json"
            args = SimpleNamespace(roles=path, provider="console", role="scout", command="config",
                                   context="on", share_transcript=True)

            def write(names):
                path.write_text(json.dumps(dict(scout=dict(name="小岚", speech_context=names),
                                               guard=dict(name="小蓝"))), encoding="utf8")

            for names in (None, "小兰", ["小蓝"], ["回来"], ["二号"], ["小兰", "小兰"],
                          ["小蓝莓"], [1], ["别岚"], ["名字"], ["小/"], {"api": "test"}):
                write(names)
                with self.assertRaises(ValueError):
                    profiles(args)
            write(NAMES)
            cli = SimpleNamespace(args=args, host=SimpleNamespace(conversation="C"))
            session = SessionOptions(cli)
            self.assertEqual(session.speech_context(), NAMES)
            session.key = "guard"
            self.assertIsNone(session.speech_context())
            session.key = "scout"
            for key, value in (("context", "off"), ("share_transcript", False), ("provider", "stdio")):
                original = getattr(args, key)
                setattr(args, key, value)
                self.assertIsNone(session.speech_context())
                setattr(args, key, original)
            cli.host.conversation = "A"
            self.assertIsNone(session.speech_context())


class SpeechInput(unittest.IsolatedAsyncioTestCase):
    async def test_name_gate_passes_the_original_only_to_opted_in_host(self):
        for names in (NAMES, None):
            display, host = Mock(), Mock(epoch=0, conversation="C")
            host.feed.return_value = True
            args = SimpleNamespace(provider="console", asr="sensevoice", context="on",
                                   share_transcript=True, ptt_diagnostics=True)
            cli = SimpleNamespace(player=display, sid="speech", input_turn=0, quit=asyncio.Event(),
                                  host=host, interrupt=Mock(), report=Mock(), args=args, options=Mock())
            cli.options.speech_context.return_value = names
            speech = Speech(cli, Settings(engine="sensevoice", name="小岚"), "ptt", ("dummy.wav",))
            self.addAsyncCleanup(speech.close)
            speech.loop = asyncio.get_running_loop()
            text = "小兰二号跟着我"
            speech.backend = Mock()
            speech.backend.recognize_candidates.return_value = ((text, None),)
            speech.start()
            speech.capture(0, "start", b"", wire.now_ms())
            speech.capture(0, "end", bytes(3200), wire.now_ms())
            await speech.pending
            message = host.feed.call_args.args[0]
            if names is None:
                self.assertEqual(message["kind"], "abort")
            else:
                self.assertEqual(message["text"], text)
                self.assertEqual(host.feed.call_args.kwargs, dict(speech_names=NAMES, uncertain_name=True))
            display.transcript.assert_called_once_with(text, "accepted" if names else "unclear_name", 1)
            self.assertNotIn(text, str(cli.report.call_args_list))


class Reading(VoiceFixture):
    async def setup(self, *answers, **kw):
        replies = iter(answers)
        async def provider(req):
            # Initial low health can independently invite a warning.
            answer = {} if req["source"] == "event" else next(replies)
            return wire.respond(req, answer, at_ms=self.ms)
        await self.begin(provider=provider, conversation="C", context_enabled=True,
                         local_commands=True, allow_speech_provider=True, **kw)
        self.assertTrue(all(r["source"] == "event" and not r["text"] for r in self.inputs))
        self.inputs.clear()

    async def hear(self, text, *, near=False, source="ptt", after=None):
        self.start_turn(source)
        options = dict(speech_names=NAMES, uncertain_name=near) if source == "ptt" else {}
        self.assertTrue(self.host.feed(self.event("final", text=text), **options))
        if after:
            after()
        async with asyncio.timeout(2):
            while self.host._input or self.host.turn:
                await self.tick()
                await asyncio.sleep(.002)

    async def test_known_name_and_direction_keep_raw_text_and_exact_candidate(self):
        for text, expected in (("小兰二号跟着我", position("follow", -2, 0)),
                               ("晓岚，去又干一点", position("once", 0, 2)),
                               ("我去引怪你绕道又敢等我", position("hold", 0, 2)),
                               ("二号去左编三米", position("once", 0, -3))):
            await self.setup(expected)
            await self.hear(text, near=text.startswith(NAMES))
            self.assertEqual(self.inputs[0]["text"], text)
            self.assertEqual(self.inputs[0]["view"]["actions"], [expected])
            self.assertEqual(len(self.tools.writes), 1)
            action = self.tools.writes[0]["arguments"]
            self.assertEqual(action["plan"], expected["plan"])
            self.assertEqual(action["targets"], [A2])
            self.assertFalse(self.out("clarify"))
            self.assertNotIn(text, str(self.out("speech_context")))

    async def test_heal_requires_both_low_hp_observations_and_same_binding(self):
        for phase in ("both", "neither", "recovered", "sudden"):
            f = magic()
            f["player"]["hp"] = 120 if phase in ("both", "recovered") else 750
            await self.setup(dict(say="好，我留意着呢。"), field=f)

            def change():
                if phase == "recovered":
                    self.tools.field["player"]["hp"] = 750
                if phase == "sudden":
                    self.tools.field["player"]["hp"] = 120
            await self.hear("二号乃我", after=change)
            if phase == "both":
                self.assertEqual([a["tool"] for a in self.tools.writes], ["cast"])
                self.assertEqual(self.tools.writes[0]["arguments"]["targets"], [A2])
                self.assertFalse(self.inputs)
            else:
                self.assertFalse(self.tools.writes)
                self.assertEqual(self.inputs[0]["view"]["actions"], [])
            self.assertFalse(self.out("clarify"))

    async def test_review_uses_matching_evidence_or_returns_to_chat_without_actions(self):
        f = magic()
        f["player"]["hp"] = 120
        f["party"][1]["fp"] = 0
        await self.setup(dict(say="这次还没看到治疗记录。"), field=f)
        await self.hear("二号乃我")
        self.assertEqual(self.out("clarify")[-1]["reason"], "no_fp")
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        await self.hear("二号回来")
        await self.hear("小兰，你刚才为什么没来我")
        self.assertIn("蓝量不足", self.out("feedback")[-1])
        self.assertFalse(self.inputs)
        self.host.reconfigure(reset=True)
        await self.hear("你刚才为什么没来我")
        self.assertEqual(self.inputs[0]["text"], "你刚才为什么没来我")
        self.assertEqual(self.inputs[0]["view"]["actions"], [])
        self.assertEqual([c["tool"] for c in self.tools.writes], ["move"])
        self.assertNotIn("unclear_review", str(self.out("clarify")))

    async def test_unrelated_pending_move_cannot_answer_a_healing_question(self):
        await self.setup(dict(say="我没看到治疗记录。"))
        await self.hear("二号回来")
        self.assertTrue(self.host.pending)
        await self.hear("你刚才怎么没来我")
        self.assertEqual([c["tool"] for c in self.tools.writes], ["move"])
        self.assertEqual(self.inputs[0]["view"]["actions"], [])
        self.assertEqual([r["kind"] for r in self.out("speech_context")], ["conversation"])
        self.assertFalse(self.out("clarify"))

    async def test_spoken_alias_cannot_shadow_an_actual_party_member(self):
        for at_start in (True, False):
            f = magic()
            if at_start:
                f["party"][0]["name"] = "小兰"
            await self.setup(dict(say="我在。"), field=f)
            await self.hear("小兰二号回来", near=True,
                            after=lambda: self.tools.field["party"][0].update(name="小兰"))
            self.assertEqual(self.inputs[0]["view"]["actions"], [])
            self.assertFalse(self.tools.writes or self.out("clarify"))

    async def test_typed_words_conditions_unknown_names_and_groups_do_not_become_orders(self):
        for text, near in (("小林二号跟着我", True), ("小兰二号别回来", False),
                           ("他说去又干一点", False), ("去又干一点？", False),
                           ("如果小兰二号回来呢", False), ("小兰二号回来不对停下", False),
                           ("小兰二号一号跟着我", False), ("哪我", False),
                           ("小兰全部回来", True), ("小兰一和二号停下", True),
                           ("你刚才为什么没来我家", False), ("小兰去又干", False)):
            f = magic()
            f["player"]["hp"] = 120
            await self.setup(dict(say="嗯。"), field=f)
            await self.hear(text, near=near)
            self.assertFalse(self.tools.writes, text)
            self.assertEqual(self.inputs[0]["view"]["actions"], [], text)
        for text in ("乃我", "去又干一点", "小兰二号跟着我", "你刚才为什么没来我"):
            await self.setup(dict(say="嗯。"))
            await self.hear(text, source="text")
            self.assertEqual(self.inputs[0]["text"], text)
            self.assertFalse(self.out("speech_context") or self.tools.writes)
        await self.setup(dict(say="嗯。"), role=Role((1, 2), "A"))
        await self.hear("小兰去右侧两米")
        self.assertFalse(self.tools.writes)
        self.assertEqual(self.inputs[0]["view"]["actions"], [])

    async def test_no_authority_for_another_slot_and_no_new_action_from_model(self):
        await self.setup()
        await self.hear("小兰一号跟着我", near=True)
        self.assertEqual(self.out("clarify")[-1]["reason"], "not_granted")
        self.assertFalse(self.inputs or self.tools.writes)
        await self.setup(position("once", 0, -2))
        await self.hear("去又干一点")
        self.assertFalse(self.tools.writes)
        await self.setup(position("once", 0, 2))
        await self.hear("你刚才为什么没来我")
        self.assertFalse(self.tools.writes)

    async def test_profile_cannot_override_share_confidence_or_source(self):
        for source in ("text", "wake", "open", "ptt"):
            await self.begin(conversation="C", context_enabled=True, allow_speech_provider=source != "ptt")
            self.start_turn(source)
            self.assertFalse(self.host.feed(self.event("final", text="小兰二号回来"), speech_names=NAMES))
            self.assertFalse(self.tools.writes or self.inputs)
        await self.setup()
        self.start_turn("ptt")
        self.assertFalse(self.host.feed(self.event("final", text="乃我"), speech_names=NAMES,
                                       uncertain=True, alternatives=(("乃我", .4),)))
        self.assertFalse(self.tools.writes or self.inputs)
