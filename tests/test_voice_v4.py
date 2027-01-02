"""V4 exercises only synthetic public observations and isolated local storage."""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch
import wave

from agent.role import Role
from agent.voice_pacts import Pacts
from echo_session import SessionOptions
from harness.experience import Journal, candidate, describe, valid_note
from harness import create_provider
from voice_store import directory, StoreError
from test_role_host import A1, A2
from test_role_installed import runtime_only
from test_role_tactics import receipt
from test_voice_role import VoiceFixture
from test_voice_tactical_host import quiet_field
import test_voice_integration as integration
import test_voice_integration_v3 as v3
import test_voice_harness_console as peers


DRAFT = "以后我喊救命就回来"


class PactsTest(VoiceFixture):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.notices = []

    async def setup_voice(self, role=Role((2,), "A"), **options):
        self.book = Pacts(self.root, lambda s, msg, **d: self.notices.append((s, msg, d)))
        await self.begin(*[{} for _ in range(32)], role=role, local_commands=True, context_enabled=True,
                         pacts=self.book, conversation="C", **options)

    def manage(self, action, arg=""):
        self.book.manage(self.host, action, arg)
        return self.notices[-1][0]

    async def speak(self, text, source="ptt", **kwargs):
        self.start_turn(source)
        self.assertTrue(self.host.feed(self.event("final", text=text), **kwargs))
        await self.tick(4)

    async def bind(self, draft=DRAFT, save=False):
        await self.speak(draft)
        self.assertEqual(self.notices[-1][0], "draft", self.notices[-1:])
        self.assertEqual(self.manage("/agree", "keep" if save else ""), "bound")
        return self.notices[-1][2]["key"]

    async def test_confirmation_source_and_whole_utterance(self):
        await self.setup_voice()
        await self.speak(DRAFT)
        for word in ("2号", "救命", "归队", "60 秒", "优先", "/revoke", "/agree keep"):
            self.assertIn(word, self.notices[-1][1])
        for text in ("救命", "同意", "确认", "/agree"):
            await self.speak(text)
        self.assertFalse(self.book.active or self.tools.writes)
        self.assertEqual(self.manage("/agree"), "bound")
        for text in ("救命？", "「救命」", "如果我说救命呢", "刚才我喊了救命", "不要救命",
                     "我试着喊救命", "他说救命", "救命啊", "就命", "别回来", "我在自言自语"):
            await self.speak(text)
        for source in ("open", "wake"):
            await self.speak("救命", source)
        await self.speak("救命", alternatives=(("救命", .85), ("救我", .79)))
        await self.speak("救命", alternatives=(("救命", .3),), uncertain=True)
        self.assertFalse(self.tools.writes or self.inputs)
        await self.speak("救命！")
        self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])
        self.assertEqual(self.tools.writes[0]["arguments"]["targets"], [A2])
        self.assertFalse(self.inputs or self.out("voice_route"))
        self.assertFalse(list(self.root.iterdir()))

    async def test_expired_draft_and_no_implicit_registration(self):
        await self.setup_voice()
        for text in ("如果我说救命呢", "以后我喊救命就回来？", "他说以后我喊救命就回来",
                     "以后我喊救命就别回来", "刚才我喊了回来", "以后我喊停下就回来",
                     "以后我喊回来就奶我", "以后我喊如果就回来", "以后我喊救命就让一号回来"):
            await self.speak(text)
            self.assertIsNone(self.book.draft, text)
        await self.speak(DRAFT)
        self.advance(61)
        await self.tick()
        self.assertEqual(self.manage("/agree"), "missing")
        await self.speak(DRAFT)
        self.assertEqual(self.manage("/revoke"), "discarded")
        self.assertFalse(self.tools.writes or self.book.active or self.book.draft)

    async def test_revoke_after_final_and_bind_during_utterance(self):
        await self.setup_voice()
        await self.speak(DRAFT)
        self.start_turn("ptt")
        self.assertEqual(self.manage("/agree"), "bound")
        self.assertTrue(self.host.feed(self.event("final", text="救命")))
        await self.tick()
        self.assertEqual(self.notices[-1][0], "stale")
        self.say("救命")
        self.assertEqual(self.manage("/revoke", "t1"), "revoked")
        await self.tick()
        await self.speak("救命")
        self.assertFalse(self.tools.writes)
        await self.speak("二号回来")
        self.assertEqual(len(self.tools.writes), 1)

    async def test_latest_draft_must_be_displayed_before_approval(self):
        await self.setup_voice()
        await self.speak(DRAFT)
        self.say("以后我说月光的时候你就保护我")
        self.assertEqual(self.manage("/agree"), "missing")
        await self.tick()
        self.assertEqual(self.book.draft.row["phrase"], "月光")
        self.assertEqual(self.manage("/agree"), "bound")
        self.assertNotIn("救命",self.book.active)
        await self.speak("月光")
        self.assertEqual([w["tool"] for w in self.tools.writes], ["focus"])

    async def test_rebind_requires_current_capability_and_cannot_expand_group(self):
        await self.setup_voice(Role((1, 2), "A"))
        key = await self.bind(save=True)
        self.assertEqual(self.book.saved.rows(), {int(key): dict(phrase="救命", verb="recall", slots=[1, 2])})
        await self.setup_voice()
        self.assertEqual(self.manage("/bind", key), "unavailable")
        await self.speak("救命")
        self.assertFalse(self.tools.writes)
        await self.setup_voice(Role((1, 2), "A"))
        self.tools.field["abilities"]["recall"] = False
        await self.tick()
        self.assertEqual(self.manage("/bind", key), "unavailable")
        self.tools.field["abilities"]["recall"] = True
        await self.tick()
        self.assertEqual(self.manage("/bind", key), "bound")
        self.assertEqual(self.manage("/bind", key), "conflict")
        await self.speak("救命")
        self.assertEqual(self.tools.writes[0]["arguments"]["targets"], [A1, A2])
        self.assertEqual(self.manage("/revoke", key), "revoked")
        self.assertFalse(self.book.saved.rows())

    async def test_single_named_member_and_base_command_priority(self):
        await self.setup_voice(Role((1,2), "A"))
        await self.bind("二号，以后我说「月光」就归队。")
        await self.speak("月光")
        self.assertEqual(self.tools.writes[0]["arguments"]["targets"], [A2])
        await self.speak("一号回来")
        self.assertEqual(self.tools.writes[1]["arguments"]["targets"], [A1])

    async def test_replacement_grants_lifecycle_and_gaps_reset_before_write(self):
        for change in ("actor", "world", "grants", "gone", "summoned", "gap", "player_order",
                       "loading", "pause", "role"):
            with self.subTest(change=change):
                await self.setup_voice()
                await self.bind()
                self.say("救命")
                self.advance(.1)
                f = self.tools.field
                if change == "actor":
                    f["grants"][1] = f["party"][1]["target"] = dict(slot=2, actor_id="A9")
                elif change == "world":
                    f["context"]["world_id"] = "W2"
                elif change == "grants":
                    f["grants"] = [A1]
                elif change == "gap":
                    self.tools.events("hit")
                    self.tools.page["data"]["gap"] = True
                elif change == "loading":
                    f["control"] = "loading"
                elif change == "pause":
                    self.host.reconfigure(paused=True)
                elif change == "role":
                    self.host.reconfigure(reset=True)
                else:
                    self.tools.events(change, subject=None if change == "player_order" else A2)
                await self.tick()
                self.assertFalse(self.book.active or self.book.recent or self.tools.writes)

    async def test_heal_does_not_survive_an_equipment_swap_or_use_a_rule(self):
        await self.setup_voice()
        key = await self.bind("以后我喊应急就让二号治疗我", save=True)
        self.advance(.1)
        self.tools.field["party"][1]["spells"][0]["spell_id"] = 777
        await self.speak("应急")
        self.assertFalse(self.book.active or self.tools.writes)
        self.tools.field["party"][1]["spells"].clear()
        await self.tick()
        self.assertEqual(self.manage("/bind", key), "unavailable")
        self.assertFalse(self.tools.writes)

    async def test_cancel_between_healing_groups_fences_the_second_write(self):
        await self.setup_voice(Role((1,2), "A"))
        party = self.tools.field["party"]
        party[0]["spells"] = deepcopy(party[1]["spells"])
        party[0]["spells"][0]["spell_id"] = 900
        for a in party:
            a.update(fp=45, distance_m=1)
        await self.tick()
        key = await self.bind("以后我喊应急就奶我")
        async def delayed(tool, **args):
            reply = await self.tools(tool, **args)
            if tool == "cast":
                self.assertEqual(self.manage("/revoke",key), "revoked")
            return reply
        self.host.call = delayed
        await self.speak("应急")
        self.assertEqual([w["tool"] for w in self.tools.writes], ["cast"])
        self.assertIn("pact changed", self.out("discard"))

    async def test_health_observation_needs_a_matching_public_event_and_low_hp(self):
        await self.setup_voice()
        self.tools.events("player_low_hp")
        await self.tick()
        self.assertFalse(self.book.recent)
        self.low()
        await self.tick()
        row, = self.book.recent.values()
        self.assertEqual(row["source"],"observation")
        self.assertIn("脱险未知",describe(row))
        self.assertFalse(row["slots"])

    async def test_current_fp_and_unknown_effect_are_never_claimed_as_success(self):
        await self.setup_voice()
        await self.bind("以后我喊应急就奶我")
        self.tools.field["party"][1]["fp"] = 0
        await self.speak("应急")
        self.assertFalse(self.tools.writes)
        self.assertEqual(self.out("clarify")[-1]["reason"], "no_fp")
        self.advance(.1)
        self.tools.field["party"][1]["fp"] = 45
        await self.tick()
        self.tools.answers.append(receipt([A2], "completed", "effect_unknown"))
        await self.speak("应急")
        self.assertEqual([w["tool"] for w in self.tools.writes], ["cast"])
        self.assertIn("效果未知", describe(self.book.recent[2]))

    async def test_lock_is_captured_now_and_never_held_across_an_event(self):
        await self.setup_voice()
        await self.bind("以后我说破阵就打这个")
        self.start_turn("ptt")
        self.tools.events("lock_changed", "lock_changed")
        self.assertTrue(self.host.feed(self.event("final", text="破阵")))
        await self.tick()
        self.assertFalse(self.tools.writes)
        self.assertIn(self.out("clarify")[-1]["reason"], ("lock_changed", "no_lock"))
        await self.speak("破阵")
        self.assertEqual(self.tools.writes[0]["arguments"]["policy"]["enemy_id"], "E1")

    async def test_only_verified_changed_terminal_outcomes_are_candidates(self):
        await self.setup_voice()
        await self.speak("二号回来")
        self.assertFalse(self.book.recent)
        key = self.tools.writes[-1]["arguments"]["request_id"]
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "completed", "arrived", 2))
        await self.tick(3)
        row, = self.book.recent.values()
        self.assertIn("游戏回执", describe(row))
        self.assertIn("已到达", describe(row))
        for private in ("A2", "actor_id", "session_id", "task_id", "request_id", key):
            self.assertNotIn(private, json.dumps(row))

    async def test_bad_receipt_never_becomes_history(self):
        await self.setup_voice()
        self.tools.answers.append(receipt([A1], "completed", "arrived"))
        self.say("二号回来")
        with self.assertRaisesRegex(ValueError, "identity"):
            await self.tick()
        self.assertFalse(self.book.recent)


class FreePacts(VoiceFixture):
    """The room microphone can propose a temporary pact, never approve it or write directly."""
    setUp = PactsTest.setUp
    speak = PactsTest.speak
    manage = PactsTest.manage

    async def launch(self, *answers, role=None):
        self.book = Pacts(self.root, lambda s, msg, **d: self.notices.append((s, msg, d)),
                          free_available=True)
        await self.begin(*answers, role=role or Role((1,), "C", tactical=True), field=quiet_field(),
                         pacts=self.book, local_commands=True, semantic=True, context_enabled=True,
                         conversation="B", allow_speech_provider=True, spoken_feedback=True)

    async def agree(self):
        self.assertEqual(self.manage("/pacts", "on"), "free")
        await self.speak("以后我喊月光就回来。", "free")
        self.assertEqual(self.notices[-1][0], "draft")
        self.assertIn("口令月光", self.notices[-1][1])
        self.assertEqual(self.manage("/agree"), "bound")
        return self.notices[-1][2]["key"]

    async def test_no_activation_by_default_and_no_background_approval(self):
        await self.launch({}, {"action": "recall"})
        await self.speak("以后我喊月光就回来", "free")
        self.assertFalse(self.book.draft)
        self.assertEqual(len(self.inputs), 1)
        self.assertEqual(self.manage("/pacts", "on"), "free")
        for text in ("我刚才说以后我喊月光就回来", "以后我喊月光就回来？", "以后我喊月光就治疗我",
                     "以后我喊月光就打这个", "二号，以后我喊月光就归队", "以后我喊月光就别回来"):
            await self.speak(text, "free")
            self.assertFalse(self.book.draft, text)
        await self.speak("以后我喊月光就归队", "free")
        for text in ("月光", "口令月光", "确认", "同意", "确认约定"):
            await self.speak(text, "free")
        self.assertEqual(self.manage("/agree", "keep"), "unavailable")
        self.assertFalse(self.book.active or self.tools.writes or list(self.root.iterdir()))
        self.assertEqual(len(self.inputs), 1)
        self.assertEqual(self.manage("/revoke"), "discarded")
        self.assertEqual(self.manage("/agree"), "missing")

    async def test_keyboard_match_is_turn_local_even_with_full_persona(self):
        role = Role((1,), "C", persona="月" * 1024, tactical=True)
        await self.launch({}, {}, role=role)
        await self.agree()
        await self.speak("口令月光", "free")
        view = self.inputs[-1]["view"]
        self.assertLessEqual(len(view["persona"]), 1024)
        self.assertIn("玩家已用键盘确认", view["persona"])
        self.assertIn("本句完整匹配", view["persona"])
        await self.speak("这里风景怎么样", "free")
        self.assertEqual(len(self.inputs), 2)
        self.assertEqual(self.inputs[-1]["view"]["persona"], role.persona)
        self.assertFalse(self.tools.writes)

    async def test_exact_free_call_needs_model_and_offers_only_current_recall(self):
        await self.launch({}, {"action": "cancel"}, OSError(), {"action": "recall"})
        key = await self.agree()
        for text in ("月光", "口令月光吗", "口令月光？", "别喊口令月光", "二号，口令月光",
                     "刚才你说口令月光", "口令月亮", "口令月光跟上", "如果我说口令月光"):
            await self.speak(text, "free")
        await self.speak("口令月光", "free", alternatives=(("口令月光", .9), ("口令月亮", .8)))
        self.assertFalse(self.inputs or self.tools.writes)
        for _ in range(3):
            await self.speak("口令月光", "free")
            self.assertFalse(self.tools.writes)
        await self.speak("口令，月光！", "free")
        self.assertEqual(len(self.inputs), 4)
        for request in self.inputs:
            self.assertEqual(request["source"], "free")
            self.assertEqual(request["view"]["actions"], [{"action": "recall"}])
            self.assertIn("仅本轮", request["view"]["persona"])
        write, = self.tools.writes
        self.assertEqual((write["tool"], write["arguments"]["targets"]), ("move", [A1]))
        self.assertEqual(self.out("voice_decision")[-1]["source"], "provider")
        self.assertEqual(self.manage("/revoke", key), "revoked")
        await self.speak("口令月光", "free")
        self.assertEqual(len(self.inputs), 4)
        self.assertEqual(len(self.tools.writes), 1)

    async def test_revoke_off_and_late_before_model_answer(self):
        for change in ("revoke", "off", "late", "equipment", "rebind"):
            with self.subTest(change=change):
                answer = asyncio.Future()
                await self.launch(answer)
                key = await self.agree()
                await self.speak("口令月光", "free")
                self.assertEqual(len(self.inputs), 1)
                if change == "revoke":
                    self.manage("/revoke", key)
                elif change == "off":
                    self.manage("/pacts", "off")
                elif change == "equipment":
                    self.tools.field["party"][0]["spells"] = deepcopy(self.tools.field["party"][1]["spells"])
                elif change == "rebind":
                    self.tools.field["grants"] = []
                self.advance(4.2 if change == "late" else .1)
                answer.set_result({"action": "recall", "say": "这就来。"})
                await self.tick(5)
                self.assertFalse(self.tools.writes or self.out("acknowledge"))
                await self.host.close()

    async def test_no_busy_retry_after_revocation_off_or_rebind(self):
        for change in ("revoke", "off", "rebind"):
            with self.subTest(change=change):
                await self.launch({"action": "recall"})
                key = await self.agree()
                self.tools.answers.append(receipt([A1], "failed", "busy"))
                await self.speak("口令月光", "free")
                self.assertTrue(self.host._waiting)
                if change == "revoke":
                    self.manage("/revoke", key)
                elif change == "off":
                    self.manage("/pacts", "off")
                else:
                    self.tools.field["grants"] = []
                self.advance(.5)
                await self.tick(4)
                self.assertFalse(self.host._waiting or self.book.active)
                self.assertEqual(len(self.tools.writes), 1)
                if change != "rebind":
                    await self.speak("口令月光", "free")
                    self.assertEqual(len(self.inputs), 1)
                await self.host.close()

    async def test_local_invocation_and_separate_bindings_survive_switch(self):
        for source in ("ptt", "text"):
            await self.launch()
            await self.speak("以后我喊春风就归队", "text")
            self.assertEqual(self.manage("/agree"), "bound")
            await self.agree()
            await self.speak("月光", source)
            self.assertFalse(self.inputs)
            self.assertEqual(len(self.tools.writes), 1)
            self.manage("/pacts", "off")
            self.assertEqual(list(self.book.active), ["春风"])
            await self.host.close()

    async def test_session_help_and_recent_cover_standing_receipts(self):
        await self.launch()
        session = SessionOptions.__new__(SessionOptions)
        session.cli = SimpleNamespace(host=self.host, speech=SimpleNamespace(mode="free"))
        session.peer = None
        session._display = self.book.show
        self.assertTrue(session._notebook_command("/v4"))
        self.assertIn("/pacts on", self.notices[-1][1])
        self.assertNotIn("/memory on", self.notices[-1][1])
        session.cli.speech.mode = "wake"
        self.assertTrue(session._notebook_command("/pacts on"))
        self.assertFalse(self.book.free_enabled)
        for tool, code in (("position", "resumed"), ("set_rule", "rule_enabled"), ("set_rule", "rule_disabled")):
            self.book.record(SimpleNamespace(tool=tool), dict(state="completed", code=code, target=A1))
        self.assertTrue(session._notebook_command("/recent"))
        for result in ("已恢复自主战斗", "已开启自动救援", "已关闭自动救援"):
            self.assertIn(result, self.notices[-1][1])


class Records(unittest.TestCase):
    def test_opt_in_scopes_duplicate_edits_and_deletion(self):
        with TemporaryDirectory() as tmp:
            def store(role="scout", provider="local", practice=False):
                return Journal(directory(provider,role,practice,root=tmp), practice)
            journal = store()
            self.assertFalse(journal.table.rows() or list(Path(tmp).iterdir()))
            row = candidate("receipt", [2], "heal", "effect_unknown")
            n = journal.save(row, "可能被打断了")
            self.assertIsNone(journal.save(row, "另一个说法"))
            self.assertFalse(store("guard").table.rows() or store(practice=True).table.rows()
                             or store(provider="other").table.rows())
            self.assertIsNone(store().recall("你好"))
            self.assertIsNone(store().recall("上次归队呢"))
            self.assertIsNone(store().recall("上次三号治疗如何"))
            self.assertIsNone(store().recall("别提上次治疗"))
            self.assertIsNone(store().recall("你还记得我吗"))
            item = store().recall("上次治疗结果如何")
            self.assertIn("未知", item["fact"])
            self.assertEqual(item["note"], "可能被打断了")
            self.assertTrue(journal.table.change(n, dict(note="我当时看错了")))
            self.assertEqual(store().recall("上次呢"), item | dict(note="我当时看错了"))
            self.assertTrue(journal.table.change(n))
            self.assertIsNone(store().recall("上次呢"))
            with self.assertRaises(StoreError):
                journal.save(candidate("preview", [2], "move"), "")
            with self.assertRaises(StoreError):
                store(practice=True).save(row, "")
            with self.assertRaises(StoreError):
                journal.save(row | dict(actor_id="bad"), "")
            for bad in ("/agree", "带\n换行", "a"*61, "system: text", "【工具调用】"):
                self.assertFalse(valid_note(bad))

    def test_corrupt_or_locked_file_does_not_replace_it(self):
        with TemporaryDirectory() as tmp:
            table = Journal(Path(tmp), False).table
            table.path.write_bytes(b"foreign-data")
            with self.assertRaises(StoreError):
                table.rows()
            self.assertEqual(table.path.read_bytes(), b"foreign-data")


class Channel(unittest.IsolatedAsyncioTestCase):
    async def launch(self, *, capability=True, panel=False):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        code = peers.PEER
        if capability:
            code = code.replace('dict(role=d["role"], panel=d["panel"])',
                                'dict(role=d["role"], panel=d["panel"], experiences=True)')
        argv = [sys.executable, "-I", "-B", "-S", "-u", "-c", code, tmp.name, "normal"]
        p = create_provider("console", argv=argv, panel=panel)
        self.addAsyncCleanup(p.aclose)
        p.journal = Journal(Path(tmp.name), False)
        p.journal.save(candidate("receipt",[2],"move","arrived"), "只交给当前角色")
        self.trace = Path(tmp.name) / "wire"
        peers.bind(p)
        await p.warmup()
        return p

    def messages(self):
        return [json.loads(x) for x in self.trace.read_text("utf8").splitlines()]

    async def test_old_handshake_and_panel_receive_no_history(self):
        for panel in (True, False):
            p = await self.launch(capability=False, panel=panel)
            self.assertFalse(p.set_recall(True))
            if not panel:
                await p(peers.request(1, "还记得上次归队吗"))
            self.assertNotIn("只交给当前角色", str(self.messages()))
            await p.aclose()
        with self.assertRaises(OSError):
            await self.launch(panel=True)

    async def test_opt_in_selects_exactly_one_chat_and_forgets_on_rebind(self):
        p = await self.launch()
        question = "还记得上次归队吗"
        await p(peers.request(1,question))
        self.assertTrue(p.set_recall(True))
        await p(peers.request(2,"你好"))
        turn = peers.request(3,question)
        turn["view"]["actions"] = [{"action":"recall"}]
        await p(turn)
        await p(peers.request(4,question))
        self.assertTrue(p.set_recall(False))
        await p(peers.request(5,question))
        messages = self.messages()
        item, = [m for m in messages if m["kind"]=="event" and m["data"]["name"]=="experience"]
        self.assertEqual(item["data"]["detail"]["turn"],4)
        self.assertEqual(str(messages).count("只交给当前角色"),1)
        self.assertEqual(messages[messages.index(item)+1]["kind"], "decide")
        self.assertTrue(any(m["data"].get("name")=="memory_reset" for m in messages))
        self.assertTrue(p.set_recall(True))
        peers.bind(p, epoch=1)
        await p.warmup()
        self.assertFalse(p.recalling)

    async def test_disabling_rejects_an_inflight_reply(self):
        p = await self.launch()
        self.assertTrue(p.set_recall(True))
        work = asyncio.create_task(p(peers.request(1, "stall")))
        await peers.until(lambda: len(self.messages()) > 1)
        self.assertTrue(p.set_recall(False))
        with self.assertRaises(OSError):
            await asyncio.wait_for(work,1)
        self.assertEqual((await p(peers.request(2)))["intent"], dict(say="回来了。"))
        self.assertEqual(p.describe()["dropped"],1)


class Installed(unittest.IsolatedAsyncioTestCase):
    for method in ("console", "frame", "line", "event", "command", "pump", "actions"):
        locals()[method] = getattr(integration.TextSession, method)
    heard, online = v3.Console.heard, v3.Console.online

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=tmp.name))
        client = os.environ.get("ECHO_PTT_PLUGIN")
        self.runtime = (lambda _: Path(client)) if client else runtime_only

    async def expect(self, line, state):
        await self.line(line)
        data = await self.event("notebook")
        self.assertEqual(data["state"], state, data)
        return data

    @unittest.skipUnless(os.environ.get("ECHO_PTT_PLUGIN") and os.name == "nt", "installed V4 PTT replay")
    async def test_ptt_on_installed_client_with_synthetic_waves_no_device(self):
        from voice.render import SapiSynth
        flags = ["--listen", "ptt", "--asr", "sensevoice", "--ptt-diagnostics", "--share-transcript"]
        with TemporaryDirectory() as tmp:
            synth = SapiSynth()
            try:
                for i, phrase in enumerate((DRAFT, "救命", "如果我喊救命呢", "我刚才喊了救命", "别回来",
                                             "还记得上次归队吗"), 1):
                    pcm = await synth.synthesize(phrase, voice=None, rate=1, volume=100, mood="neutral")
                    path = Path(tmp) / f"synth-{i}.wav"
                    with wave.open(str(path), "wb") as stream:
                        stream.setparams((1, 2, 16000, 0, "NONE", "uncompressed"))
                        stream.writeframes(pcm)
                    flags += ["--replay-wav",str(path)]
            finally:
                await synth.close()
            async with self.console(provider="console", runtime=self.runtime, extra=flags):
                async def play(index):
                    await self.line(f"/replay {index}")
                    await self.event("audio", 12, lambda d: d["state"] == "replayed")
                    await asyncio.sleep(.32)
                await play(1)
                # replayed only marks the last PCM frame. If ASR is still
                # finishing, drain stderr until the actual draft is observed.
                if not any(e["kind"] == "notebook" and e["data"]["state"] == "draft"
                           for e in self.events):
                    await self.event("notebook", 5, lambda d: d["state"] == "draft")
                await self.expect("/agree", "bound")
                for index in (3, 4, 5):
                    await play(index)
                    self.assertTrue(self.commands.empty(),index)
                await play(2)
                await self.command("move")
                await self.expect("/memory on", "memory")
                await self.expect("/remember 2", "saved")
                await play(6)
                async with asyncio.timeout(5):
                    while line := await self.proc.stdout.readline():
                        if "回执显示，2号归队，已到达" in line.decode("utf8"):
                            break
                    else:
                        self.fail("missing recalled receipt")
                await self.expect("/revoke t1", "revoked")
                await play(2)
                self.assertTrue(self.commands.empty())
                self.assertEqual(sum(e["kind"]=="submit" for e in self.events),1)
                self.assertNotIn("救命",str(self.events))

    async def test_two_launches_real_bridge_simulated_dll_and_new_role(self):
        async with self.console(provider="console", runtime=self.runtime):
            await self.expect(DRAFT, "draft")
            key = (await self.expect("/agree keep", "bound"))["key"]
            await self.line("救命！")
            await self.command("move")
            await self.heard("二号已归队")
            self.assertEqual((await self.expect("/recent", "recent"))["ids"], [1, 2])
            await self.expect("/remember 2", "disabled")
            await self.expect("/memory on", "memory")
            n = (await self.expect("/remember 2 在门口集合", "saved"))["id"]
            await self.expect("/remember 1", "saved")
            self.assertNotIn("在门口集合", str(self.events))
        async with self.console(provider="console", runtime=self.runtime):
            self.assertEqual((await self.expect("/pacts", "pacts"))["active"], 0)
            self.assertFalse((await self.expect("/memories", "memories"))["enabled"])
            await self.line("救命")
            await self.heard("听着")
            await self.line("还记得上次归队吗")
            await self.heard("听着")
            await self.expect("/memory on", "memory")
            await self.line("还记得上次归队吗")
            await self.heard("回执显示，2号归队，已到达")
            await self.heard("在门口集合")
            await self.line("还记得我们的配合偏好吗")
            await self.heard("偏好")
            self.assertTrue(self.commands.empty())
            await self.expect(f"/correct {n} 改在桥边", "corrected")
            await self.line("上次归队怎么样")
            await self.heard("已到达")
            await self.heard("改在桥边")
            await self.expect("/memory off", "memory")
            await self.line("上次归队怎么样")
            await self.heard("听着")
            await self.line("/role guard")
            await self.online("guard")
            self.assertEqual((await self.expect("/pacts", "pacts"))["count"], 0)
            self.assertEqual((await self.expect("/memories", "memories"))["count"], 0)
            await self.line("/role scout")
            await self.online("scout")
            await self.expect("/memory on", "memory")
            await self.expect(f"/forget {n}", "forgotten")
            await self.line("上次归队怎么样")
            await self.heard("听着")
            self.assertTrue(self.commands.empty())
            await self.expect("/bind " + key, "bound")
            await self.line("救命")
            await self.command("move")
            await self.heard("二号已归队")
            await self.expect("/revoke " + key, "revoked")
            await self.line("救命")
            await self.heard("听着")
            self.assertTrue(self.commands.empty())
            for text in ("在门口集合", "改在桥边", "救命"):
                self.assertNotIn(text, str(self.events))
        async with self.console(provider="console", runtime=self.runtime):
            self.assertEqual((await self.expect("/pacts", "pacts"))["count"], 0)
            items = await self.expect("/memories", "memories")
            self.assertNotIn(n, items["ids"])
            self.assertFalse(items["enabled"])
