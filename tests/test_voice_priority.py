"""Exercise interruption and bounded, per-actor retry through the real voice writer."""
from agent.role import Role, cast, expression, focus
from test_role_host import A1, A2
from test_role_tactics import receipt
from test_voice_role import VoiceFixture
from test_voice_tactical_host import quiet_field


class Priority(VoiceFixture):
    async def launch(self, *answers, two=False, mode="A"):
        await self.begin(*answers, role=Role((1, 2), mode) if two else Role((2,), mode, tactical=True),
                         field=quiet_field(), local_commands=True, semantic=True, conversation="B",
                         spoken_feedback=True, allow_speech_provider=True)

    async def ask(self, line, source="free"):
        self.start_turn(source)
        self.assertTrue(self.host.feed(self.event("final", text=line)))
        await self.tick(4)

    def tools_sent(self):
        return [c["tool"] for c in self.tools.writes]

    async def test_fresh_frame_poll_no_duplicate_model_or_speech(self):
        await self.launch({"action": "recall", "say": "这就来。"}, mode="C")
        self.tools.answers.extend([receipt([A2], "failed", "busy") for _ in range(2)])
        await self.ask("二号，快来我旁边。")
        self.now += .45
        await self.tick(3)
        self.assertEqual(self.tools_sent(), ["move"])  # same frame
        self.advance(.1)
        await self.tick(3)
        self.assertEqual(self.tools_sent(), ["move"] * 2)
        self.assertFalse(self.out("feedback") or self.out("acknowledge"))
        self.advance(.35)
        await self.tick(3)
        self.assertEqual(self.tools_sent(), ["move"] * 3)
        self.assertFalse(self.host._waiting)
        self.assertEqual(len(self.inputs), 1)
        writes = [c["arguments"] for c in self.tools.writes]
        self.assertEqual(len({w["request_id"] for w in writes}), 3)
        self.assertEqual(len({w["context"]["snapshot_seq"] for w in writes}), 3)
        self.assertTrue(all(w["targets"] == [A2] for w in writes))
        self.assertEqual(len(self.out("voice_decision")), 1)
        self.assertEqual(self.out("acknowledge"), ["这就来。"])

    async def test_move_cast_and_gesture_may_be_superseded(self):
        for first, text in ((cast(101, "player"), "二号帮我补点血"),
                            ({"action": "recall"}, "二号，来我这儿。"),
                            (expression("rest"), "二号，坐下休息一下。")):
            with self.subTest(first=first):
                await self.launch(first, focus("force", "E1", chase_m=25))
                await self.ask(text)
                self.assertEqual(len(self.tools.writes), 1)
                self.tools.field["party"][1]["task_id"] = next(iter(self.host.pending))
                await self.ask("改变计划，去打我锁定的那个敌人。")
                self.assertEqual(len(self.tools.writes), 2)
                self.assertEqual(self.tools_sent()[-1], "focus")
                await self.host.close()

    async def test_local_supersedes_busy_and_background_chat_does_not(self):
        await self.launch({"action": "recall"}, {"say": "嗯。"})
        self.tools.answers.append(receipt([A2], "failed", "busy"))
        await self.ask("到我这边来")
        await self.ask("听到了吗？")
        self.assertTrue(self.host._waiting)
        await self.ask("二号打这个", "ptt")
        self.advance(.4)
        await self.tick(3)
        self.assertEqual(self.tools_sent(), ["move", "focus"])
        self.assertFalse(self.host._waiting)

    async def test_stop_while_waiting_is_final(self):
        for source in ("free", "ptt"):
            await self.launch({"action": "recall"}, {"action": "cancel"})
            self.tools.answers.append(receipt([A2], "failed", "busy"))
            await self.ask("过来")
            await self.ask("二号停手", source)
            self.advance(.6)
            await self.tick(3)
            self.assertEqual(self.tools_sent(), ["move"])
            self.assertFalse(self.host._waiting)
            await self.host.close()

    async def test_mixed_receipt_never_replays_successful_member(self):
        await self.launch(two=True)
        mixed = receipt([A1, A2], "completed", "arrived")
        mixed["data"]["outcomes"][1].update(state="failed", code="busy")
        self.tools.answers.append(mixed)
        await self.ask("大家归队", "ptt")
        self.advance(.4)
        await self.tick(3)
        self.assertEqual([c["arguments"]["targets"] for c in self.tools.writes], [[A1,A2], [A2]])

    async def test_unknown_write_is_only_queried_then_successor_can_run(self):
        await self.launch()
        self.tools.answers.append(dict(ok=False, code="unknown_result"))
        await self.ask("奶我", "ptt")
        key, = self.host.pending
        await self.ask("二号归队", "ptt")
        self.assertEqual(self.tools_sent(), ["cast"])
        self.tools.answers.append(receipt([A2], "completed", "effect_unknown", 2))
        self.advance(.65)
        await self.tick(4)
        self.assertEqual(self.tools_sent(), ["cast", "move"])
        self.assertEqual([c["arguments"]["request_id"] for c in self.tools.calls
                          if c["tool"] == "get_actor"], [key])

    async def test_accepted_then_busy_is_not_a_refusal(self):
        await self.launch()
        await self.ask("二号奶我", "ptt")
        self.tools.answers.append(receipt([A2], "failed", "busy", 2))
        self.advance(.6)
        await self.tick(3)
        self.advance(.8)
        await self.tick(3)
        self.assertEqual(self.tools_sent(), ["cast"])
        self.assertFalse(self.host._waiting)

    async def test_held_rest_releases_only_after_busy_and_a_fresh_matching_task(self):
        await self.launch(expression("rest"), {"action": "recall"})
        await self.ask("二号，坐下歇一会儿。")
        old, = self.host.pending
        self.tools.field["party"][1].update(task_id=old, action="gesture")
        self.tools.answers.append(receipt([A2], "failed", "busy"))
        await self.ask("马上回到我身边")
        self.assertEqual(self.tools_sent(), ["gesture", "move"])
        self.tools.answers.extend([receipt([A2], "completed", "cancelled"),
                                   receipt([A2], "preempted", "cancelled", 2)])
        self.advance(.35)
        await self.tick(3)
        self.assertEqual(self.tools_sent(), ["gesture", "move", "cancel"])
        self.assertEqual(self.tools.writes[-1]["arguments"]["cancel_id"], old)
        self.assertFalse(self.out("feedback"))
        self.tools.field["party"][1].update(task_id=None, action="gesture")
        for _ in range(16):
            self.advance(.35)
            await self.tick()
        self.assertEqual(self.tools_sent(), ["gesture", "move", "cancel"])
        self.tools.field["party"][1].update(action="idle")
        self.advance(.35)
        await self.tick(3)
        self.assertEqual(self.tools_sent(), ["gesture", "move", "cancel", "move"])
        self.assertFalse(self.host._waiting)

    async def test_a_player_can_change_gestures_while_safe(self):
        await self.launch(expression("rest"), expression("cheer"))
        await self.ask("坐一会儿吧。")
        old, = self.host.pending
        self.tools.field["party"][1].update(task_id=old, action="gesture")
        self.advance(.1)
        await self.tick()
        await self.ask("现在改成欢呼吧。")
        self.assertEqual([c["arguments"]["expression"]["name"] for c in self.tools.writes], ["rest", "cheer"])

    async def test_an_unverified_stop_only_applies_to_original_write(self):
        await self.launch()
        self.tools.answers.append(dict(ok=False, code="unknown_result"))
        await self.ask("二号回来", "ptt")
        key, = self.host.pending
        await self.ask("二号停下", "ptt")
        self.assertEqual(self.tools_sent(), ["move"])
        self.tools.answers.extend([receipt([A2], "running", "moving", 2),
                                   receipt([A2], "completed", "cancelled"),
                                   receipt([A2], "preempted", "cancelled", 3)])
        self.advance(.6)
        await self.tick(4)
        self.assertEqual(self.tools_sent(), ["move", "cancel"])
        self.assertEqual(self.tools.writes[-1]["arguments"]["cancel_id"], key)
        self.assertFalse(self.host._waiting)

    async def test_scope_mute_expiry_and_lock_change_drop_queued_attack(self):
        for change in ("mute", "expired", "lock", "takeover", "rebind", "gone", "lost"):
            with self.subTest(change=change):
                await self.launch()
                self.tools.answers.append(receipt([A2], "failed", "busy"))
                await self.ask("二号打这个", "ptt")
                self.assertTrue(self.host._waiting)
                self.advance(12.1 if change == "expired" else .4)
                if change == "mute":
                    self.host.discard_speech()
                elif change == "takeover":
                    self.tools.events("player_order")
                elif change == "lock":
                    self.tools.events("lock_changed", "lock_changed")
                elif change == "rebind":
                    self.tools.field["grants"] = []
                elif change == "gone":
                    self.tools.field["contacts"] = []
                    self.tools.field["player"]["enemy_id"] = None
                elif change == "lost":
                    self.tools.field["abilities"]["focus"] = False
                await self.tick(4)
                self.assertEqual(self.tools_sent(), ["focus"])
                self.assertFalse(self.host._waiting)
                await self.host.close()
