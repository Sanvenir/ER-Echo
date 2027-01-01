"""Game-free conversation, authority and installed-console checks for Voice V3.2."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

import voice_contract as wire
from agent.role import Role, position
from agent.voice_host import _classify
from agent.voice_practice import Practice
from test_role_host import A2
from test_role_installed import runtime_only
from test_role_magic import magic
from test_role_tactics import receipt
from test_voice_role import VoiceFixture
import test_voice_integration as integration
from voice.live import Gate, Settings, directed


class Routing(VoiceFixture):
    async def setup(self, *answers, share=True, **opts):
        await self.begin(*answers, local_commands=True, conversation="C",
                         allow_speech_provider=share, **opts)

    async def hear(self, text, *, origin="ptt", count=2):
        self.start_turn(origin)
        self.assertTrue(self.host.feed(self.event("final", text=text)))
        await self.tick(count)

    async def test_text_and_ptt_have_same_capabilities(self):
        for origin in ("text", "ptt"):
            await self.setup(position("follow", -2, 0), dict(say="没看见敌人，还是小心点。"))
            self.tools.answers.append(receipt([A2], "running", "following"))
            await self.hear("二号跟着我", origin=origin)
            await self.hear("你觉得这条路安全吗？", origin=origin)
            self.assertEqual([d["kind"] for d in self.out("voice_route")], ["follow", "chat"])
            self.assertTrue(all(d["origin"] == origin for d in self.out("voice_route")))
            self.assertEqual([r["view"]["actions"] for r in self.inputs], [[position("follow", -2, 0)], []])
            self.assertEqual([w["tool"] for w in self.tools.writes], ["position"])
            self.assertIn("小心点", self.out("say")[-1])
            self.assertNotIn("这条路", str(self.out("voice_route")))

    async def test_no_sharing_or_negation_escalation(self):
        await self.setup(share=False)
        for text in ("二号跟着我", "你去右侧等我", "今天怎么这么乖", "你觉得这条路安全吗"):
            await self.hear(text)
        self.assertFalse(self.tools.writes or self.inputs or self.out("voice_route"))
        self.assertIn("speech_local_only", self.out("discard"))
        await self.hear("二号回来")
        self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])
        self.assertFalse(self.inputs)

    async def test_only_whole_instructions_and_granted_members(self):
        async def malicious(request):
            return wire.respond(request, position("once", 0, 2), at_ms=self.ms)
        await self.setup(provider=malicious)
        for s in ("别往右挪", "他说去右边一点", "如果你去右侧会怎么样", "在我右边等我？",
                  "二号别跟着我", "记得我说过二号跟着我吗", "向左还是向右", "右边有敌人",
                  "你去右边打完再跟着我", "我往右走两米", "我在右侧等你", "去右边十一米",
                  "全体先别动", "二号向右移动，算了", "“往右走两米”", "你帮我选方向"):
            await self.hear(s)
            self.assertEqual(self.inputs[-1]["view"]["actions"], [], s)
        count = len(self.inputs)
        for s in ("一号去右边两米", "一号跟着我", "一号二号去左侧等我"):
            await self.hear(s)
            self.assertEqual(self.out("clarify")[-1]["reason"], "not_granted")
        self.assertEqual(len(self.inputs), count)
        self.assertFalse(self.tools.writes)

    async def test_unknown_direction_gets_no_guess_or_external_action(self):
        await self.setup()
        for text in ("去又干一点", "我去引怪你绕道又干等我", "二号去又干一点", "你去又敢等我"):
            await self.hear(text)
            self.assertEqual(self.out("clarify")[-1]["reason"], "unclear_direction")
        await self.hear("再往右挪一点")
        self.assertEqual(self.out("clarify")[-1]["reason"], "position_reference")
        self.assertFalse(self.inputs or self.tools.writes)

    async def test_stand_once_hold_and_exact_offset(self):
        for phrase, expected in (
                ("去右边一点", position("once", 0, 2)),
                ("我去引怪，你绕到右边等我", position("hold", 0, 2)),
                ("二号，向左移动三米", position("once", 0, -3)),
                ("去我右手边", position("once", 0, 2)),
                ("你在我左后方三米等我", position("hold", -2, -2))):
            await self.setup(expected)
            await self.hear(phrase)
            self.assertEqual(self.inputs[0]["view"]["actions"], [expected])
            self.assertEqual(self.tools.writes[0]["arguments"]["plan"], expected["plan"])
            self.assertEqual(self.tools.writes[0]["arguments"]["targets"], [A2])

    async def test_provider_cannot_reverse_or_exaggerate_position(self):
        for answer in (position("once", 0, -2), position("once", 0, 9), position("hold", 0, 2),
                       position("once", 2, 2), dict(position("once", 0, 2), slots=[1])):
            await self.setup(answer, role=Role((1, 2), "A"))
            await self.hear("二号去右侧两米")
            self.assertFalse(self.tools.writes, answer)

    async def test_long_utterance_refreshes_anchor_but_not_late_advice(self):
        for slow_model in (False, True):
            await self.setup(position("hold", 0, 2))
            self.start_turn("ptt")
            self.advance(2.8)
            await self.tick()
            self.assertTrue(self.host.feed(self.event("final", text="我去引怪，你绕到右边等我")))
            await self.tick()
            if slow_model:
                self.advance(2.3)
            await self.tick()
            self.assertEqual(len(self.tools.writes), 0 if slow_model else 1)
            if not slow_model:
                self.assertEqual(self.tools.writes[0]["arguments"]["context"], self.host.field["context"])

    async def test_adjust_only_matching_live_position_and_recheck_on_reply(self):
        for stale in (False, True):
            await self.setup(position("follow", -2, 0), position("follow", -2, 2))
            self.tools.answers.append(receipt([A2], "running", "following"))
            await self.hear("二号跟着我")
            key = self.tools.writes[0]["arguments"]["request_id"]
            self.tools.field["party"][1]["task_id"] = key
            await self.tick()
            await self.hear("再往右挪一点", count=1)
            self.assertEqual(self.inputs[-1]["view"]["actions"], [position("follow", -2, 2)])
            if stale:
                self.tools.field["party"][1]["task_id"] = None
            await self.tick()
            self.assertEqual(len(self.tools.writes), 1 if stale else 2)
            if stale:
                self.assertEqual(self.out("clarify")[-1]["reason"], "position_reference")

    async def test_heal_follow_up_after_an_unrelated_order_never_recasts(self):
        field = magic()
        field["party"][1]["fp"] = 0
        await self.setup(field=field)
        await self.hear("二号奶我")
        self.tools.answers.append(receipt([A2], "completed", "arrived"))
        self.advance(.2)
        await self.hear("二号回来")
        await self.hear("你刚才为什么没奶我？")
        self.assertIn("蓝量不足", self.out("feedback")[-1])
        self.assertNotIn("归队", self.out("feedback")[-1])
        self.assertFalse(self.inputs)
        self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])
        self.host.reconfigure(reset=True)
        await self.hear("为什么没奶我")
        self.assertIn("没有可核实", self.out("feedback")[-1])

    async def test_misheard_review_clarifies_and_preserves_prior_result(self):
        field = magic()
        field["party"][1]["fp"] = 0
        await self.setup(dict(say="你说的是来你家吗？"), field=field)
        await self.hear("二号奶我")
        for phrase in ("你刚才为什么没来我", "二号，之前怎么没乃我？", "刚刚你为什么没耐到我呢"):
            await self.hear(phrase)
            self.assertEqual(self.out("clarify")[-1]["reason"], "unclear_review")
        await self.hear("刚才治疗结果怎么样")
        self.assertIn("蓝量不足", self.out("feedback")[-1])
        self.assertFalse(self.tools.writes or self.inputs)
        await self.hear("你刚才为什么没来我家")
        self.assertEqual(self.inputs[-1]["view"]["actions"], [])
        self.assertFalse(self.tools.writes)

    def test_near_name_never_becomes_an_action_or_wake_word(self):
        cfg = Settings(name="小岚", engine="sensevoice")
        gate = Gate("ptt", cfg, sensevoice_ptt=True)
        for phrase in ("晓岚二号跟着我", "小兰二号回来", "晓岚，２号，回来",
                       "晓岚去又干一点", "晓岚你去我的右侧"):
            self.assertEqual(gate.hypotheses(((phrase, None),), 0, 1), (None, "unclear_name", ()))
        self.assertEqual(gate.select("小岚，二号跟着我", None, 0, 1), ("二号跟着我", "accepted"))
        for phrase in ("晓岚你是谁", "二号跟着我", "别岚二号回来", "他说晓岚二号回来"):
            self.assertEqual(gate.select(phrase, None, 0, 1), (phrase, "accepted"))
        self.assertEqual(Gate("wake", cfg).select("晓岚二号回来", .9, 0, 1), (None, "not_awake"))
        gate = Gate("ptt", Settings(engine="sensevoice"), sensevoice_ptt=True)
        self.assertEqual(gate.select("六月二号是什么日子", None, 0, 1)[1], "accepted")

    async def test_chat_cancellation_cannot_stall_emergency(self):
        late = asyncio.get_running_loop().create_future()
        await self.setup(late)
        await self.hear("今天怎么这么乖", count=1)
        await self.hear("二号回来", count=1)
        self.assertEqual(self.tools.writes[0]["tool"], "move")
        self.assertTrue(late.cancelled())
        self.assertFalse(self.out("say"))

    async def test_conversation_follow_up_is_not_a_game_receipt(self):
        await self.setup(dict(say="说的是月亮。"))
        await self.hear("你刚才说了什么？")
        self.assertEqual(self.out("say"), ["说的是月亮。"])
        self.assertEqual(self.inputs[0]["view"]["actions"], [])
        self.assertFalse(self.tools.writes)

    async def test_practice_has_no_write_endpoint(self):
        scene = Practice()
        for tool in ("move", "position", "cast", "cancel", "get_history", "set_rule"):
            with self.assertRaises(ValueError):
                await scene(tool)

    def test_name_only_at_start(self):
        self.assertEqual(directed(" 小岚，２号 跟着我。", "小岚"), ("2号跟着我", True))
        for phrase in ("他说小岚去右边", "如果小岚跟着我", "小岚，别回来", "小岚，你说去右边吗"):
            self.assertEqual(_classify(directed(phrase, "小岚")[0]).kind, "chat")


class Installed(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def preview(self, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            folder = os.environ.get("ECHO_PTT_PLUGIN") or runtime_only(Path(tmp)/"client")
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-B", "-E", "-S", "-X", "utf8", "-m", "echo_voice",
                "--role-test", "--json", *extra, cwd=folder, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            game = integration.TextSession()
            game.proc, game.events = proc, []
            try:
                self.assertTrue((await game.event("ready", 25))["practice"])
                yield game
                await game.line("/quit")
                await game.event("stop", 6)
                self.assertFalse(any(e["kind"] in ("submit", "receipt") for e in game.events))
                await asyncio.wait_for(proc.communicate(), 6)
                self.assertEqual(proc.returncode, 0)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()

    async def test_role_test_stays_disconnected_and_never_invents_receipts(self):
        async with self.preview() as game:
            await game.line("/mode C")
            await game.event("rejected")
            for phrase, mode in (("小岚，一号跟着我", "follow"), ("去右边一点", "once"),
                                 ("我去引怪，你绕到右边等我", "hold")):
                await game.line(phrase)
                self.assertEqual((await game.event("preview"))["plan"]["mode"], mode)
            await game.line("一号回来")
            preview = await game.event("preview")
            self.assertEqual((preview["action"], preview["slots"]), ("recall", [1]))
            await game.line("刚才做了什么")
            line = await asyncio.wait_for(game.proc.stdout.readline(), 3)
            self.assertIn("没有可核实", line.decode())

    async def test_real_bridge_and_simulated_second_member(self):
        game = integration.TextSession()
        runtime = os.environ.get("ECHO_PTT_PLUGIN")
        async with game.console(provider="console", runtime=(lambda _: Path(runtime)) if runtime else runtime_only):
            for phrase, mode in (("小岚，二号去右边两米", "once"), ("你绕到左边等我", "hold")):
                await game.line(phrase)
                args = await game.command("position")
                self.assertEqual(args["plan"]["mode"], mode)
                self.assertEqual(args["plan"]["right_m"], 2 if mode == "once" else -2)
            for phrase in ("别跟着我", "他说往右一点", "我想想"):
                await game.line(phrase)
                await game.event("voice_decision")
            self.assertTrue(game.commands.empty())

    async def test_named_preview_preserves_selected_slot_and_introduces_itself(self):
        async with self.preview("--slots", "8", "--name", "青鸾") as game:
            await game.line("青鸾，你是谁")
            line = (await asyncio.wait_for(game.proc.stdout.readline(), 4)).decode()
            self.assertIn("我是青鸾", line)
            self.assertNotIn("小岚", line)
            await game.line("青鸾，回来")
            self.assertEqual((await game.event("preview"))["slots"], [8])

    @unittest.skipUnless(os.environ.get("ECHO_PTT_PLUGIN"), "installed offline ASR")
    async def test_replayed_ptt_and_text_are_equivalent(self):
        sample = Path(__file__).resolve().parents[1]/"build/voice-samples/follow.wav"
        async with self.preview("--slots", "2", "--listen", "ptt", "--asr", "sensevoice",
                                "--share-transcript", "--replay-wav", str(sample)) as game:
            await game.line("二号跟着我")
            self.assertEqual((await game.event("voice_route"))["origin"], "text")
            first = await game.event("preview")
            await game.line("/replay")
            self.assertEqual((await game.event("voice_route", 10))["origin"], "ptt")
            second = await game.event("preview")
            self.assertEqual(first, second)
            self.assertNotIn("跟着我", str(game.events))
