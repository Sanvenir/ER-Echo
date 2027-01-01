"""Synthetic PTT turns through the same single-writer loop as DSH. No live I/O."""
import asyncio
from copy import deepcopy

import voice_contract as wire
from agent.role import focus, position
from harness._acp import prompt
from test_role_host import A2
from test_role_magic import magic
from test_voice_role import VoiceFixture
from voice.player import PlayerDisplay


class NaturalOrders(VoiceFixture):
    async def setup_turn(self, answer, *, field=None, shared=True, semantic=True):
        await self.begin(answer, field=field, local_commands=True, semantic=semantic,
                         allow_speech_provider=shared, context_enabled=True,
                         spoken_feedback=True, coalesce_feedback=True)

    async def speak(self, text, *, duration=0, source="ptt"):
        self.start_turn(source)
        if duration:
            self.advance(duration)
            await self.tick()
        self.assertTrue(self.host.feed(self.event("final", text=text)))
        await self.tick(5)

    async def test_agent_selects_real_lock_for_paraphrases_with_long_ptt(self):
        for text in ("二号，帮我攻击他。", "二号，你去打我锁定的目标。",
                     "二号，攻击我锁定的敌人。", "把我瞄着的那家伙收拾一下。"):
            with self.subTest(text=text):
                await self.setup_turn(focus("force", "E1"))
                await self.speak(text, duration=3.5)
                req, = self.inputs
                self.assertEqual(req["text"], text)
                self.assertIn(text, prompt(req))
                self.assertEqual([a["policy"]["enemy_id"] for a in req["view"]["actions"]
                                  if a.get("policy", {}).get("enemy_id")], ["E1"])
                write, = self.tools.writes
                self.assertEqual(write["tool"], "focus")
                self.assertEqual(write["arguments"]["targets"], [A2])
                self.assertEqual(write["arguments"]["context"], self.tools.field["context"])
                self.assertEqual(write["arguments"]["policy"]["enemy_id"], "E1")
                await self.host.close()

    async def test_relative_move_recall_and_natural_reply(self):
        for text, answer, tool in (
                ("沿我的左手边往前挪三步。", position("once", 2, -1), "position"),
                ("到我这里集合一下。", {"action": "recall"}, "move"),
                ("这儿风景真好。", {"say": "是啊，慢慢走。"}, None)):
            await self.setup_turn(answer)
            await self.speak(text, source="text")
            self.assertEqual([w["tool"] for w in self.tools.writes], [tool] if tool else [])
            self.assertEqual(self.out("say"), [] if tool else [answer["say"]])
            await self.host.close()

    async def test_plain_questions_reports_other_slots_and_negation_expose_no_actions(self):
        for text in ("二号，别打这个。", "他刚才说帮我攻击他。", "如果我让你攻击他就好了。",
                     "二号，你看见我锁定的敌人吗？", "一号，帮忙清理那家伙。",
                     "十号，帮我打一下。", "一和二号去帮我干掉那个。"):
            with self.subTest(text=text):
                await self.setup_turn(focus("force", "E1"))
                await self.speak(text)
                self.assertFalse(self.tools.writes)
                for req in self.inputs:
                    self.assertEqual(req["view"]["actions"], [])
                    self.assertNotIn('"actions":', prompt(req))
                await self.host.close()

    async def test_direct_local_commands_and_no_sharing(self):
        for text, shared, tool in (("二号打这个", True, "focus"), ("回来", False, "move"),
                                   ("帮我收拾我瞄着的敌人", False, None)):
            await self.setup_turn({}, shared=shared)
            await self.speak(text)
            self.assertFalse(self.inputs)
            self.assertEqual([w["tool"] for w in self.tools.writes], [tool] if tool else [])
            await self.host.close()

    async def test_no_new_target_extra_rule_changed_parameters_or_mixed_orders(self):
        modified = focus("force", "E1")
        modified["policy"]["chase_m"] = 35
        changed = position("once", -2, 3)
        changed["plan"]["far_m"] = 10
        for answer in (focus("force", "E2"), modified, changed,
                       {"orders": [dict(focus("force", "E1"), slots=[2])]}):
            await self.setup_turn(answer)
            await self.speak("替我对付一下那边的家伙。")
            self.assertTrue(self.inputs)
            self.assertFalse(any(a["action"] == "set_rule" for a in self.inputs[0]["view"]["actions"]))
            self.assertFalse(self.tools.writes)
            await self.host.close()

    async def test_no_lock_or_changed_lock_and_late_response(self):
        for mode in ("no_lock", "switch", "back", "stale", "lost"):
            with self.subTest(mode=mode):
                field = magic()
                if mode == "no_lock":
                    field["player"]["enemy_id"] = None
                answer = asyncio.Future()
                await self.setup_turn(answer, field=field)
                await self.speak("帮我对付一下这个家伙。")
                self.assertTrue(self.inputs)
                self.advance(4.1 if mode == "stale" else .1)
                if mode == "switch":
                    self.tools.field["player"]["enemy_id"] = "E2"
                if mode == "back":
                    self.tools.events("lock_changed", "lock_changed")
                if mode == "lost":
                    self.tools.field["grants"] = []
                answer.set_result(focus("force", "E1"))
                await self.tick(4)
                self.assertFalse(self.tools.writes)
                await self.host.close()

    async def test_party_loss_notice_persists_during_ptt_and_rebinds(self):
        await self.setup_turn({})
        original = deepcopy(self.tools.field)
        self.advance(.1)
        self.tools.field["party"] = self.tools.field["party"][:1]
        self.tools.field["grants"] = []
        await self.tick(3)
        self.assertFalse(self.host.ready)
        self.assertEqual(self.out("voice_binding"), [{"state": "missing"}])
        lines = []
        panel = PlayerDisplay("console", True, lines.append)
        panel.event("voice_binding", self.out("voice_binding")[-1])
        panel.event("ptt", dict(phase="pressed"))
        panel.event("audio", dict(state="inactive"))
        self.assertIn("重召", lines[-1])
        self.advance(.1)
        self.tools.field["party"] = original["party"]
        self.tools.field["grants"] = original["grants"]
        await self.tick(2)
        self.assertTrue(self.host.ready)
        self.assertEqual(self.out("voice_binding")[-1], {"state": "ready"})
        panel.event("voice_binding", self.out("voice_binding")[-1])
        self.assertIn("重新接入", lines[-1])
        self.assertFalse(self.inputs or self.tools.writes)
        await self.speak("二号回来")
        self.assertEqual(self.tools.writes[0]["tool"], "move")
