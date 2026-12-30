"""V1. All tests drive public voice events. No microphone, model or game."""
import asyncio
from copy import deepcopy
import json

import voice_contract as wire
from agent.role import Role
from agent.voice_host import clarify_text
from test_role_host import A1, A2
from test_role_magic import MagicTools, magic
from test_role_reliability import full_party
from test_role_tactics import receipt
from test_voice_role import FOLLOW, PLAN, VoiceFixture


TWO = Role((1, 2), "A")
MODES = ("ptt", "wake", "open")


class LocalCommands(VoiceFixture):
    async def setup_voice(self, *args, **kwargs):
        await self.begin(*args, local_commands=True, **kwargs)

    def confirm(self, text):
        self.assertTrue(self.host.feed(self.event("final", text=text)))

    async def speak(self, text, source="ptt"):
        self.start_turn(source)
        self.confirm(text)
        await self.tick()

    def writes(self):
        return [c for c in self.tools.writes if c["tool"] != "get_actor"]

    def reason(self):
        d = self.out("clarify")[-1]
        self.assertEqual(set(d), {"reason", "slots"})
        self.assertTrue(clarify_text(d))
        return d["reason"]

    async def test_all_modes_local_focus_recall_heal_and_protect(self):
        for source in (*MODES, "text"):
            for command, tool in [("打这个", "focus"), ("二号回来", "move"),
                                  ("奶我", "cast"), ("保护我", "focus")]:
                with self.subTest(source=source, command=command):
                    await self.setup_voice()
                    initial = self.tools.field["context"]
                    self.start_turn(source)
                    self.assertTrue(self.host.feed(self.event("partial", text="停")))
                    self.advance(.3)
                    await self.tick()
                    self.assertFalse(self.tools.writes)
                    self.confirm(command)
                    await self.tick()
                    action, = self.writes()
                    args = action["arguments"]
                    self.assertEqual((action["tool"], args["targets"], args["context"]),
                                     (tool, [A2], initial))
                    if command == "打这个":
                        self.assertEqual((args["policy"]["mode"], args["policy"]["enemy_id"]),
                                         ("force", "E1"))
                    elif command == "保护我":
                        self.assertEqual((args["policy"]["mode"], args["policy"]["protect"]),
                                         ("weights", 100))
                    elif command == "奶我":
                        self.assertEqual(args["spell"], dict(spell_id=101, aim="player", enemy_id=None))
                    self.assertEqual(self.out("voice_decision")[0]["source"], "local")
                    self.assertFalse(self.inputs)

    async def test_ordinal_scope_group_everyone_and_correction(self):
        for source in MODES:
            for text, selected in [("一号和二号回来", [1, 2]), ("一、二号打这个", [1, 2]),
                                   ("请第 ２ 号位，保护我", [2]), ("全体都回来！", [1, 2]),
                                   ("一号，不对，二号回来", [2]), ("二号打这个，算了，回来", [2]),
                                   ("一号，不，二号回来", [2]), ("我来引怪，二号打这个", [2])]:
                with self.subTest(source=source, text=text):
                    await self.setup_voice(role=TWO)
                    await self.speak(text, source)
                    action, = self.writes()
                    self.assertEqual([t["slot"] for t in action["arguments"]["targets"]], selected)
                    if text.endswith(("回来", "回来！")):
                        self.assertEqual(action["tool"], "move")
                    self.assertFalse(self.inputs)
        await self.setup_voice(role=Role((10, 1, 2), "A"), field=full_party())
        await self.speak("2号、十号归队")
        self.assertEqual(self.writes()[0]["arguments"]["targets"], [dict(slot=10, actor_id="A10"), A2])
        await self.setup_voice()
        await self.speak("一号二号回来")
        self.assertEqual(self.reason(), "not_granted")
        self.assertFalse(self.writes())

    async def test_do_not_extract_commands_from_reports_or_uncertain_phrases(self):
        await self.setup_voice(role=TWO)
        for source in MODES:
            for text in ("一号别回来", "你说的打这个", "不打这个，回来", "回来？", "我喊了回来",
                         "如果说奶我呢", "你也想保护我", "我刚才说，算了，回来", "停止了吗",
                         "我在想二号要是回来", "有个叫二号的说保护我", "“二号回来”", "二号不要奶我",
                         "二好回来", "一二号回来", "二号打这个，三号回来", "别，回来", "十一号打这个"):
                await self.speak(text, source)
        self.assertFalse(self.inputs or self.writes())
        await self.speak("打那个")
        self.assertEqual(self.reason(), "ambiguous")
        await self.speak("一号一号保护我")
        self.assertEqual(self.reason(), "ambiguous")
        self.assertFalse(self.writes())

    async def test_lock_changed_hidden_dead_retarget_then_back_or_stale(self):
        for source in MODES:
            for change in ("switched", "missing", "dead", "back", "stale", "no_lock", "disabled"):
                with self.subTest(source=source, change=change):
                    f = magic()
                    if change == "no_lock":
                        f["player"]["enemy_id"] = None
                    await self.setup_voice(field=f)
                    self.start_turn(source)
                    self.advance(2.1 if change == "stale" else .15)
                    f = self.tools.field
                    if change == "switched":
                        f["player"]["enemy_id"] = "E2"
                    if change == "missing":
                        f["contacts"].pop(0)
                    if change == "dead":
                        f["contacts"][0]["hp"] = 0
                    if change == "back":
                        self.tools.events("lock_changed", "lock_changed")
                    if change == "disabled":
                        f["abilities"]["focus"] = False
                    await self.tick()
                    self.confirm("打这个")
                    await self.tick()
                    reason = {"no_lock": "no_lock", "disabled": "unsupported", "stale": "stale"}
                    self.assertEqual(self.reason(), reason.get(change, "lock_changed"))
                    self.assertFalse(self.writes() or self.inputs)

    async def test_delayed_capture_does_not_attach_to_a_new_lock_or_binding(self):
        for source in MODES:
            await self.setup_voice()
            self.index += 1
            delayed = self.event("start", source=source)
            self.advance(.13)
            self.tools.field["player"]["enemy_id"] = "E2"
            await self.tick()
            self.assertTrue(self.host.feed(delayed))
            self.confirm("打这个")
            await self.tick()
            self.assertEqual(self.reason(), "lock_changed")
            self.assertFalse(self.writes())
            self.advance(.05)
            self.tools.events("player_order")
            await self.tick()
            self.index += 1
            # The calling loop stamps its current epoch when it first sees a
            # queued device callback. Its capture time is still pre-takeover.
            old = self.event("start", source=source) | {"at_ms": self.ms - 5}
            self.assertFalse(self.host.feed(old))

    async def test_only_target_free_recall_and_stop_can_survive_a_long_utterance(self):
        for source in MODES:
            for text in ("回来", "停", "打这个", "保护我", "奶我"):
                with self.subTest(source=source, text=text):
                    await self.setup_voice()
                    if text == "停":
                        await self.speak("保护我")
                        self.tools.answers.append(receipt([A2], "running", "tracking", 2))
                    self.start_turn(source)
                    self.advance(2.3)
                    await self.tick()
                    self.confirm(text)
                    await self.tick()
                    if text in ("回来", "停"):
                        write = self.writes()[-1]
                        self.assertEqual(write["tool"], "move" if text == "回来" else "cancel")
                        self.assertEqual(write["arguments"]["context"], self.tools.field["context"])
                        self.assertTrue(self.out("reconsider"))
                    else:
                        self.assertEqual(self.reason(), "stale")
                        self.assertFalse(self.writes())
                    self.assertFalse(self.inputs)
        await self.setup_voice()
        self.start_turn("open")
        self.confirm("回来")
        self.advance(2.4)
        await self.tick()
        self.assertEqual(self.reason(), "stale")
        self.assertFalse(self.writes())

    async def test_heal_declines_unavailable_slots_without_fabricating_receipts(self):
        for source in MODES:
            for error in ("no_fp", "out_of_range", "not_equipped", "no_catalyst",
                          "unsupported", "requirements"):
                await self.setup_voice()
                self.start_turn(source)
                self.advance(.15)
                actor = self.tools.field["party"][1]
                if error == "no_fp":
                    actor["fp"] = 1
                elif error == "out_of_range":
                    actor["distance_m"] = 7
                elif error == "not_equipped":
                    actor["spells"].clear()
                elif error == "unsupported":
                    self.tools.field["abilities"]["cast"] = False
                else:
                    actor["spells"][0]["reason"] = error
                self.confirm("奶我")
                await self.tick()
                self.assertEqual(self.reason(), error)
                self.assertFalse(self.inputs or self.writes() or self.out("receipt") or self.out("say"))
        await self.setup_voice(role=TWO)
        await self.speak("全体奶我")
        self.assertEqual(self.reason(), "group_blocked")
        self.assertEqual(self.out("clarify")[0], dict(reason="not_equipped", slots=[1]))
        self.assertFalse(self.writes())
        await self.speak("奶我")
        self.assertEqual(self.writes()[0]["arguments"]["targets"], [A2])

    async def test_named_healers_share_one_order_and_report_real_partial_failure(self):
        f = magic()
        f["party"][0]["spells"] = deepcopy(f["party"][1]["spells"])
        await self.setup_voice(field=f, role=TWO)
        result = receipt([A1, A2], "completed", "effect_observed")
        result["data"]["outcomes"][1].update(state="failed", code="no_fp")
        self.tools.answers.append(result)
        await self.speak("一号、二号给我加血")
        call, = self.writes()
        self.assertEqual(call["arguments"]["targets"], [A1, A2])
        self.assertEqual([r["code"] for r in self.out("receipt")[0]["outcomes"]],
                         ["effect_observed", "no_fp"])
        self.assertFalse(self.inputs or self.out("say"))

    async def test_protection_is_position_only_without_an_observed_threat(self):
        for party in (False, True):
            f = magic()
            f["player"].update(attacker_id=None, damage=0, damage_age_ms=None)
            f["contacts"][1]["attacking"] = None
            if party:
                f.update(contacts=[], perception="party")
            await self.setup_voice(field=f)
            await self.speak("保护我")
            write, = self.writes()
            self.assertEqual((write["tool"], write["arguments"]["plan"]["mode"]), ("position", "follow"))
            self.assertFalse(self.inputs)

    async def test_partial_stop_uses_owned_id_and_leaves_other_slots_available(self):
        await self.setup_voice(role=TWO)
        await self.speak("全队保护我")
        target_id = self.writes()[0]["arguments"]["request_id"]
        await self.speak("二号停")
        await self.speak("二号停")
        await self.speak("全部停")
        first, second, third = self.writes()
        self.assertEqual([x["tool"] for x in (first, second, third)], ["focus", "cancel", "cancel"])
        for call, actor in ((second, A2), (third, A1)):
            self.assertEqual(call["arguments"]["cancel_id"], target_id)
            self.assertEqual(call["arguments"]["targets"], [actor])
        self.assertFalse(self.inputs)

    async def test_cancel_separate_groups_never_guesses_unknown_requests(self):
        await self.setup_voice(role=TWO)
        await self.speak("二号保护我")
        await self.speak("一号保护我")
        await self.speak("停")
        a, b, c, d = [item["arguments"] for item in self.writes()]
        self.assertEqual((a["request_id"], b["request_id"]), (d["cancel_id"], c["cancel_id"]))
        await self.setup_voice()
        self.tools.answers.append(dict(ok=False, code="unknown_result"))
        await self.speak("二号归队")
        await self.speak("停")
        self.assertEqual(self.reason(), "pending")
        self.assertEqual(len(self.writes()), 1)

    async def test_stop_groups_can_drain_own_receipt_but_not_takeover_or_gap(self):
        for change in ("result", "takeover", "gap"):
            await self.setup_voice(role=TWO)
            await self.speak("二号保护我")
            await self.speak("一号保护我")

            async def change_after_first(tool, **arguments):
                result = await self.tools(tool, **arguments)
                if tool == "cancel" and len(self.writes()) == 3:
                    if change == "takeover":
                        self.tools.events("player_order")
                    else:
                        self.tools.events("result_changed", request_id=arguments["request_id"])
                        self.tools.page["data"]["gap"] = change == "gap"
                return result

            self.host.call = change_after_first
            await self.speak("大家停")
            self.assertEqual(len(self.writes()), 4 if change == "result" else 3)

    async def test_no_downgrade_to_another_authorized_actor_on_slot_loss(self):
        f = full_party()
        await self.setup_voice(field=f, role=Role("all", "A"))
        self.start_turn("wake")
        self.advance(2.3)
        self.tools.field["grants"] = [A2]
        self.confirm("全体回来")
        await self.tick()
        self.assertFalse(self.writes())
        self.assertGreater(self.host.epoch, 0)

    async def test_heal_does_not_substitute_new_spell_or_change_from_no_fp_mid_command(self):
        for change in ("equipped", "recovered"):
            f = magic()
            if change == "recovered":
                f["party"][1]["fp"] = 0
            await self.setup_voice(field=f)
            self.start_turn("ptt")
            self.advance(.3)
            healer = self.tools.field["party"][1]
            if change == "equipped":
                healer["spells"][0]["spell_id"] = 301
            else:
                healer["fp"] = 40
            self.confirm("二号奶我")
            await self.tick()
            self.assertEqual(self.reason(), "not_equipped" if change == "equipped" else "no_fp")
            self.assertFalse(self.inputs or self.writes())

    async def test_takeover_and_rebinding_invalidate_uncommitted_orders(self):
        for source in MODES:
            for change in ("unbound", "actor", "takeover", "gap"):
                await self.setup_voice()
                self.start_turn(source)
                self.advance(.15)
                f = self.tools.field
                if change == "actor":
                    f["grants"][1] = f["party"][1]["target"] = dict(slot=2, actor_id="A4")
                if change == "unbound":
                    f["grants"] = [A1]
                if change == "takeover":
                    self.tools.events("player_order")
                if change == "gap":
                    self.tools.events("hit")
                    self.tools.page["data"]["gap"] = True
                self.confirm("二号回来")
                await self.tick()
                self.assertGreater(self.host.epoch, 0)
                self.assertFalse(self.inputs or self.writes())

    async def test_background_abort_does_not_interrupt_the_model_but_valid_final_does(self):
        for source in ("wake", "open"):
            model = asyncio.Future()
            await self.setup_voice(model)
            self.say(FOLLOW)
            await self.tick()
            self.start_turn(source)
            self.assertTrue(self.host.feed(self.event("partial", text="打这个")))
            await self.tick()
            self.assertTrue(self.host.feed(self.event("abort")))
            self.assertFalse(model.cancelled())
            self.start_turn(source)
            await self.tick()
            self.assertFalse(model.cancelled())
            self.confirm("二号回来")
            await asyncio.wait_for(self.tick(), .5)
            self.assertTrue(model.cancelled())
            self.assertEqual(len(self.inputs), 1)
            self.assertEqual(self.writes()[0]["tool"], "move")

    async def test_mute_drops_incomplete_and_queued_speech_only(self):
        for source in MODES:
            await self.setup_voice()
            self.start_turn(source)
            self.host.discard_speech()
            self.assertFalse(self.host.feed(self.event("final", text="回来")))
            self.start_turn(source)
            self.confirm("回来")
            self.host.discard_speech()
            await self.tick()
            self.assertFalse(self.inputs or self.writes())
            self.say("回来")
            self.host.discard_speech()
            await self.tick()
            self.assertEqual(self.writes()[0]["tool"], "move")
            self.host.discard_speech()
            self.assertEqual(len(self.host.pending), 1)

    async def test_speech_never_reaches_the_provider_without_opt_in_even_in_review(self):
        await self.setup_voice(dict(say="已核对。"))
        for source in MODES:
            for text in ("不应外发的背景对白", FOLLOW, "刚刚做了什么"):
                await self.speak(text, source)
        self.assertFalse(self.inputs or self.writes())
        self.say("刚才发生了什么？")
        await self.tick(2)
        req, = self.inputs
        self.assertNotIn("不应外发", json.dumps(req, ensure_ascii=False))
        self.assertNotIn(FOLLOW, json.dumps(req, ensure_ascii=False))
        self.assertEqual(req["source"], "review")
        self.assertFalse(self.writes())

    async def test_mute_revokes_pending_speech_decision_even_when_provider_ignores_cancel(self):
        finish = asyncio.Event()

        async def slow(req):
            try:
                await finish.wait()
            except asyncio.CancelledError:
                await finish.wait()
            return wire.respond(req, PLAN, at_ms=self.ms)

        await self.setup_voice(provider=slow, allow_speech_provider=True)
        await self.speak(FOLLOW, "wake")
        self.assertEqual(self.inputs[0]["text"], FOLLOW)
        self.host.discard_speech()
        finish.set()
        await self.tick(2)
        self.assertFalse(self.writes())
        await self.speak("保护我")
        self.assertEqual(self.writes()[0]["tool"], "focus")
        self.assertEqual(len(self.inputs), 1)

    async def test_mute_in_group_dispatch_drops_only_unsubmitted_writes(self):
        f = magic()
        f["party"][0]["spells"] = [dict(f["party"][1]["spells"][0], spell_id=303)]
        tools = MagicTools(f)
        await self.setup_voice(tools=tools, role=TWO)

        async def mute_after_write(tool, **arguments):
            reply = await tools(tool, **arguments)
            if tool == "cast":
                self.host.discard_speech()
            return reply

        self.host.call = mute_after_write
        await self.speak("全体奶我")
        original, = self.writes()
        self.assertEqual(original["arguments"]["targets"], [A1])
        self.assertEqual(set(self.host.pending), {original["arguments"]["request_id"]})
        self.assertFalse(self.inputs)
