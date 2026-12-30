"""Voice 1.5 context regression using only the public gameplay interface."""
import asyncio
import json
import threading
from unittest.mock import patch

from agent.role import Role
from agent.voice_host import clarify_text
from test_role_host import A1, A2
from test_role_magic import magic
from test_role_tactics import receipt
from test_voice_role import VoiceFixture


BOTH = Role((1, 2), "A")
KNIGHT = "二号去打那个骑士"
CONFIRM = "就是我现在锁定的那个"
STOP = "先别管他"
SWITCH = "还是让二号去"


class ContextCases(VoiceFixture):
    async def prepare(self, *args, role=BOTH, **opts):
        await self.begin(*args, role=role, local_commands=True, context_enabled=True, **opts)

    def confirm(self, text, **kwargs):
        self.assertTrue(self.host.feed(self.event("final", text=text), **kwargs))

    async def drive(self):
        async with asyncio.timeout(1):
            while True:
                await asyncio.sleep(.002)
                await self.tick()
                if not self.host._input and not self.host._advice:
                    break

    async def say_now(self, text, source="ptt", **kwargs):
        self.start_turn(source)
        self.confirm(text, **kwargs)
        await self.drive()

    def commands(self):
        return [w for w in self.tools.writes if w["tool"] != "get_actor"]

    def hint(self):
        data = self.out("clarify")[-1]
        self.assertTrue(clarify_text(data))
        return data["reason"]

    def active(self, target, key, enemy="E1"):
        actor = next(a for a in self.tools.field["party"] if a["target"] == target)
        actor.update(task_id=key, order_enemy_id=enemy)

    async def focus_two(self):
        self.tools.answers.append(receipt([A2], "running", "tracking"))
        await self.say_now("二号打这个")
        key = self.commands()[-1]["arguments"]["request_id"]
        self.active(A2, key)
        await self.tick()
        return key

    async def test_ask_for_identity_confirm_current_lock_and_cancel_only_that_original_task(self):
        for source in ("text", "ptt", "open", "wake"):
            with self.subTest(source=source):
                await self.prepare()
                self.start_turn(source)
                self.advance(2.34)  # long ASR input may ask, never issue a stale action
                self.confirm(KNIGHT)
                await self.drive()
                self.assertEqual(self.hint(), "identify_target")
                self.assertFalse(self.commands())
                self.tools.answers.append(receipt([A2], "running", "tracking"))
                await self.say_now("锁定的那个" if source == "wake" else CONFIRM, source)
                first, = self.commands()
                self.assertEqual(first["tool"], "focus")
                args = first["arguments"]
                self.assertEqual((args["targets"], args["policy"]["mode"], args["policy"]["enemy_id"]),
                                 ([A2], "force", "E1"))
                self.active(A2, args["request_id"])
                await self.tick()
                self.tools.answers.append(receipt([A2], "completed", "cancelled"))
                await self.say_now(STOP, source)
                _, stop = self.commands()
                self.assertEqual(stop["tool"], "cancel")
                self.assertEqual(stop["arguments"]["targets"], [A2])
                self.assertEqual(stop["arguments"]["cancel_id"], args["request_id"])
                self.assertNotEqual(stop["arguments"]["request_id"], args["request_id"])
                self.assertFalse(self.inputs)

    async def test_unknown_knight_does_not_authorize_stopping_anything(self):
        await self.prepare()
        await self.focus_two()
        await self.say_now(KNIGHT)
        await self.say_now(STOP)
        self.assertEqual(self.hint(), "unverified_task")
        self.assertEqual(len(self.commands()), 1)

    async def test_clarification_cannot_move_to_a_different_lock_even_if_it_switched_back(self):
        for switch in ("different", "back", "lost", "long_confirmation"):
            await self.prepare()
            await self.say_now(KNIGHT)
            if switch == "different":
                self.tools.field["player"]["enemy_id"] = "E2"
            if switch == "lost":
                self.tools.field["contacts"].pop(0)
            if switch == "back":
                self.tools.events("lock_changed", "lock_changed")
            await self.tick()
            self.start_turn("open")
            if switch == "long_confirmation":
                self.advance(2.8)
            self.confirm(CONFIRM)
            await self.drive()
            self.assertFalse(self.commands(), switch)
            self.assertEqual(self.hint(), "stale" if switch == "long_confirmation" else "lock_changed")

    async def test_initially_absent_lock_requires_an_explicit_current_pointer(self):
        f = magic()
        f["player"]["enemy_id"] = None
        await self.prepare(field=f)
        await self.say_now(KNIGHT)
        self.tools.field["player"]["enemy_id"] = "E1"
        self.tools.events("lock_changed")
        await self.tick()
        await self.say_now(CONFIRM)
        self.assertEqual(self.commands()[0]["arguments"]["policy"]["enemy_id"], "E1")

    async def test_pending_slot_is_consumed_once_by_an_unqualified_quick_order(self):
        with patch("agent.voice_context.rank", side_effect=AssertionError("no ranking")):
            for first, command, targets in (
                    ("二号", "回来", [A2]), ("二号", "打这个", [A2]),
                    ("二号", "保护我", [A2]), ("一号", "二号回来", [A2]),
                    ("二号", "全体回来", [A1, A2]), (KNIGHT, "打这个", [A2]),
                    (KNIGHT, "回来", [A2])):
                await self.prepare()
                await self.say_now(first)
                self.assertIn(self.hint(), ("ask_action", "identify_target"))
                self.assertFalse(self.commands())
                self.start_turn()
                self.confirm(command)
                self.assertIsNone(self.host._resolving)
                await self.tick()
                self.assertEqual(self.commands()[0]["arguments"]["targets"], targets)
        await self.prepare()
        await self.say_now("一号")
        await self.say_now("奶我")
        self.assertFalse(self.commands())  # Only 2 has a healing spell.
        self.assertEqual(self.hint(), "not_equipped")

    async def test_urgent_stop_is_never_narrowed_by_an_unfinished_address(self):
        await self.prepare()
        self.tools.answers.append(receipt([A1, A2], "running", "tracking"))
        await self.say_now("全体打这个")
        await self.say_now("二号")
        self.tools.answers.append(receipt([A1, A2], "completed", "cancelled"))
        await self.say_now("停")
        first, stop = self.commands()
        self.assertEqual(stop["arguments"]["targets"], [A1, A2])
        self.assertEqual(stop["arguments"]["cancel_id"], first["arguments"]["request_id"])

    async def test_stale_pending_slot_and_lock_change_are_never_expanded_to_all(self):
        for command in ("打这个", "还是让一号去"):
            await self.prepare()
            await self.say_now(KNIGHT)
            self.tools.events("lock_changed", "lock_changed")
            await self.tick()
            await self.say_now(command)
            self.assertEqual(self.hint(), "lock_changed", command)
            self.assertFalse(self.commands())
        await self.prepare()
        await self.say_now("一号")
        self.advance(5.1)
        await self.tick()
        await self.say_now("回来")
        self.assertEqual(self.hint(), "lost_reference")
        self.assertFalse(self.commands())

    async def test_different_references_are_not_equivalent_near_scoring_alternatives(self):
        await self.prepare()
        await self.say_now("打这个", alternatives=(("打这个", .95), ("打它", .93)))
        self.assertTrue(self.out("clarify"))
        self.assertFalse(self.commands() or self.inputs)

    async def test_expired_ungranted_and_uncertain_addresses_require_explicit_replacement(self):
        for first, bare, mode in (
                ("二号", "回来", "expired"), (KNIGHT, "打这个", "expired"),
                ("三号", "回来", "denied"), ("三号回来", "回来", "denied"),
                ("二号", "回来", "uncertain"), ("一号", "回来", "changed")):
            with self.subTest(first=first, mode=mode):
                await self.prepare()
                if mode == "changed":
                    await self.say_now("二号")
                await self.say_now(first, uncertain=mode in ("uncertain", "changed"))
                if mode == "expired":
                    self.advance(16)
                    await self.tick()
                    self.assertFalse(self.host.dialogue.recent)
                for _ in range(2):
                    await self.say_now(bare)
                    self.assertEqual(self.hint(), "lost_reference")
                    self.assertFalse(self.commands() or self.inputs)
                await self.say_now("全体回来" if mode == "expired" else "一号回来")
                targets = self.commands()[0]["arguments"]["targets"]
                self.assertEqual(targets, [A1, A2] if mode == "expired" else [A1])

    async def test_unresolved_address_cannot_expand_when_interrupted_before_first_step(self):
        for first, second in (("二号", "回来"), ("二号回来", "算了，回来"), (KNIGHT, "打这个")):
            await self.prepare()
            self.start_turn("ptt")
            self.confirm(first)
            self.start_turn("ptt")
            self.confirm(second)
            await self.drive()
            self.assertFalse(self.commands(), first)
            self.assertEqual(self.hint(), "lost_reference")

    async def test_background_speech_does_not_reserve_an_address(self):
        for background in ("二号在不在", "旁边有人叫二号", "随便聊聊", "二号回来了吗"):
            await self.prepare()
            await self.say_now(background, "open", uncertain=True)
            await self.say_now("回来")
            self.assertEqual(self.commands()[0]["arguments"]["targets"], [A1, A2])

    async def test_stopping_him_requires_exact_request_receipt_actor_and_public_enemy(self):
        for changed in ("other_task", "lost_task", "other_enemy", "lost_enemy", "pending", "failed"):
            await self.prepare()
            key = await self.focus_two()
            if changed == "other_task":
                self.active(A2, "replacement")
            elif changed == "lost_task":
                self.active(A2, None)
            elif changed == "other_enemy":
                self.active(A2, key, "E2")
            elif changed == "lost_enemy":
                self.tools.field["contacts"].pop(0)
            elif changed == "pending":
                self.host.pending[key].receipt["outcomes"][0].update(state="accepted", code="queued")
            elif changed == "failed":
                self.tools.events("result_changed", request_id=key)
                self.tools.answers.append(receipt([A2], "failed", "target_lost", 2))
                await self.tick()
            await self.say_now(STOP)
            self.assertEqual(self.hint(), "unverified_task", changed)
            self.assertEqual(len(self.commands()), 1, changed)
            self.assertFalse(self.inputs)

    async def test_prior_reference_never_retargets_and_explicit_this_is_still_fast(self):
        await self.prepare()
        await self.focus_two()
        self.tools.field["player"]["enemy_id"] = "E2"
        await self.tick()
        for command in ("打他", "打它", "打刚才那个"):
            await self.say_now(command)
            self.assertEqual(self.hint(), "lock_changed")
        self.assertEqual(len(self.commands()), 1)
        await self.say_now("二号打这个")
        self.assertEqual(self.commands()[-1]["arguments"]["policy"]["enemy_id"], "E2")

    async def guard_one(self):
        f = magic()
        f.update(contacts=[])
        f["player"].update(enemy_id=None, attacker_id=None)
        await self.prepare(field=f)
        self.tools.answers.append(receipt([A1], "running", "following"))
        await self.say_now("一号保护我")
        key = self.commands()[0]["arguments"]["request_id"]
        self.active(A1, key, None)
        await self.tick()
        return key

    async def test_reassign_guard_and_ignore_second_identical_correction(self):
        key = await self.guard_one()
        self.tools.answers.append(receipt([A1], "completed", "cancelled"))
        await self.say_now(SWITCH)
        move, stop, replacement = self.commands()
        self.assertEqual(stop["arguments"]["cancel_id"], key)
        self.assertEqual(stop["arguments"]["targets"], [A1])
        self.assertEqual(replacement["arguments"]["targets"], [A2])
        self.assertEqual(replacement["arguments"]["plan"], move["arguments"]["plan"])
        await self.say_now(SWITCH)
        self.assertEqual(len(self.commands()), 3)
        self.assertFalse(self.inputs)

    async def test_long_reassignment_can_only_continue_the_same_guard(self):
        for combat in (True, False):
            key = await self.guard_one()
            if combat:
                self.tools.field["contacts"] = magic()["contacts"]
                self.tools.field["player"]["attacker_id"] = "E2"
                await self.tick()
            self.start_turn("wake")
            self.advance(2.1)
            self.tools.answers.append(receipt([A1], "completed", "cancelled"))
            self.confirm(SWITCH)
            await self.drive()
            if combat:
                self.assertEqual(len(self.commands()), 1)
                self.assertEqual(self.hint(), "lost_reference")
            else:
                move, stop, new = self.commands()
                self.assertEqual(stop["arguments"]["cancel_id"], key)
                self.assertEqual(new["arguments"]["targets"], [A2])
                self.assertEqual(new["arguments"]["plan"], move["arguments"]["plan"])
                self.assertTrue(self.out("reconsider"))

    async def test_partial_or_interrupted_transfer_never_writes_to_second_actor(self):
        for mode in ("busy", "unknown", "new_turn", "mute", "takeover", "timeout",
                     "occupied", "threat"):
            key = await self.guard_one()
            if mode == "busy":
                self.tools.answers.append(receipt([A1], "failed", "not_active"))
            elif mode == "unknown":
                self.tools.answers.append(dict(ok=False, code="unknown_result"))
            else:
                self.tools.answers.append(receipt([A1], "completed", "cancelled"))

            async def interrupt(tool, **kwargs):
                result = await self.tools(tool, **kwargs)
                if tool == "cancel":
                    if mode == "new_turn":
                        self.say("一号回来")
                    elif mode == "mute":
                        self.host.discard_speech()
                    elif mode == "takeover":
                        self.tools.events("player_order")
                    elif mode == "timeout":
                        self.advance(2)
                    elif mode == "occupied":
                        self.active(A2, "new-other-task", None)
                    elif mode == "threat":
                        self.tools.field["contacts"] = magic()["contacts"]
                        self.tools.field["player"]["attacker_id"] = "E2"
                return result

            self.host.call = interrupt
            self.start_turn("open")
            self.confirm(SWITCH)
            await asyncio.sleep(0)
            await self.tick()
            move, stop = self.commands()
            self.assertEqual(stop["arguments"]["cancel_id"], key, mode)
            self.assertEqual(move["arguments"]["targets"], [A1])
            self.assertNotIn(A2, stop["arguments"]["targets"])

    async def test_ellipsis_keeps_last_authorized_actor_and_deduplicates_a_partial_group(self):
        await self.prepare()
        await self.focus_two()
        await self.say_now("全体打这个")
        self.assertEqual(self.commands()[1]["arguments"]["targets"], [A1])
        await self.say_now("二号打这个")
        self.assertEqual(len(self.commands()), 2)
        await self.prepare()
        await self.focus_two()
        await self.say_now("让他回来")
        self.assertEqual(self.commands()[-1]["arguments"]["targets"], [A2])
        self.assertEqual(self.commands()[-1]["tool"], "move")

    async def test_redirect_focus_rechecks_liveness_lock_and_destination_after_cancel(self):
        for mode in ("gone", "different", "occupied", "same"):
            await self.prepare()
            key = await self.focus_two()
            self.tools.answers.append(receipt([A2], "completed", "cancelled"))

            async def intercept(tool, **kwargs):
                reply = await self.tools(tool, **kwargs)
                if tool == "cancel":
                    if mode == "gone":
                        self.tools.field["contacts"].pop(0)
                    elif mode == "different":
                        self.tools.field["player"]["enemy_id"] = "E2"
                    elif mode == "occupied":
                        self.active(A1, "other-task")
                return reply

            self.host.call = intercept
            await self.say_now("还是让一号去")
            first, stop, *tail = self.commands()
            self.assertEqual(stop["arguments"]["cancel_id"], key)
            if mode == "same":
                replacement, = tail
                self.assertEqual(replacement["arguments"]["targets"], [A1])
                self.assertEqual(replacement["arguments"]["policy"], first["arguments"]["policy"])
            else:
                self.assertFalse(tail, mode)

    async def test_duplicate_subset_can_stop_its_own_part_of_the_original_task(self):
        await self.prepare()
        self.tools.answers.append(receipt([A1, A2], "running", "tracking"))
        await self.say_now("全体打这个")
        key = self.commands()[0]["arguments"]["request_id"]
        for actor in (A1, A2):
            self.active(actor, key)
        await self.tick()
        await self.say_now("二号打这个")
        self.assertEqual(len(self.commands()), 1)
        self.tools.answers.append(receipt([A2], "completed", "cancelled"))
        await self.say_now(STOP)
        _, stop = self.commands()
        self.assertEqual(stop["arguments"]["targets"], [A2])
        self.assertEqual(stop["arguments"]["cancel_id"], key)

    async def test_uncertain_only_local_hints_no_leaks_no_temporal_replay(self):
        await self.prepare(dict(say="已看过。"), allow_speech_provider=True)
        for text in ("二号回来", "全体奶我", "给外部不该看到的内容", "打这个"):
            await self.say_now(text, "wake", alternatives=((text, .33),), uncertain=True)
            self.assertIn(self.hint(), ("possible_slot", "possible_heal", "uncertain"))
        self.assertFalse(self.inputs or self.commands())
        self.say("刚才你做了什么")
        await self.tick(2)
        self.assertEqual(len(self.inputs), 1)
        self.assertNotIn("不该看到", json.dumps(self.inputs, ensure_ascii=False))

    async def test_homophone_low_hp_can_only_clarify(self):
        f = magic()
        f["player"]["hp"] = 120
        await self.prepare(field=f)
        await self.say_now("乃我", alternatives=(("乃我", .85), ("奶我", .81)))
        self.assertIn(self.hint(), ("possible_heal", "uncertain"))
        await self.say_now("乃我")
        self.assertEqual(self.hint(), "possible_heal")
        self.assertFalse(self.inputs or self.commands())
        await self.say_now("奶我")
        self.assertEqual(self.commands()[0]["tool"], "cast")

    async def test_conflict_in_verb_slot_negation_or_question_blocks_fast_command(self):
        for alt in ("一号回来", "二号别回来", "二号停", "二号回来？", "如果二号回来"):
            await self.prepare()
            await self.say_now("二号回来", alternatives=(("二号回来", .93), (alt, .85)))
            self.assertFalse(self.inputs or self.commands())
            self.assertTrue(self.out("clarify"))
        await self.prepare()
        await self.say_now("二号回来", alternatives=(("二号回来", .93), ("2号归队", .92)))
        self.assertEqual(self.commands()[0]["arguments"]["targets"], [A2])

    async def test_untrusted_candidate_shape_or_confidence_is_rejected(self):
        await self.prepare()
        for rows in ([("打这个", .8)], (("代替原文", .99),), (("打这个", True),),
                     (("打这个", float("nan")),), (("打这个", .9),) * 6):
            self.start_turn("open")
            self.assertFalse(self.host.feed(self.event("final", text="打这个"), alternatives=rows))
            self.assertTrue(self.host.feed(self.event("abort")))
        self.assertFalse(self.commands())

    async def test_duplicate_names_even_outside_grants_and_unique_public_name(self):
        for role in (BOTH, Role((2,), "A")):
            f = magic()
            for actor in f["party"]:
                actor["name"] = "阿青"
            await self.prepare(field=f, role=role)
            await self.say_now("阿青回来")
            self.assertEqual(self.hint(), "ambiguous_name")
            self.assertFalse(self.commands())
        f = magic()
        f["party"][1]["name"] = "阿青"
        await self.prepare(field=f)
        await self.say_now("阿青，回来")
        self.assertEqual(self.commands()[0]["arguments"]["targets"], [A2])

    async def test_clear_conversation_at_boundary_and_after_expiration(self):
        for mode in ("mute", "world", "actor", "grant", "perception", "gap", "expired"):
            await self.prepare(role=Role("all", "A"))
            await self.say_now(KNIGHT)
            self.advance(18 if mode == "expired" else .1)
            f = self.tools.field
            if mode == "mute":
                self.host.discard_speech()
            elif mode == "world":
                f["context"]["world_id"] = "W2"
            elif mode == "actor":
                f["party"][1]["target"] = f["grants"][1] = dict(slot=2, actor_id="A4")
            elif mode == "grant":
                f["grants"] = [A1]
            elif mode == "perception":
                f.update(perception="party", contacts=[])
            elif mode == "gap":
                self.tools.events("hit")
                self.tools.page["data"]["gap"] = True
            await self.tick()
            await self.say_now(CONFIRM)
            self.assertFalse(self.commands(), mode)
            self.assertTrue(self.out("clarify"))

    async def test_quote_question_conditional_and_background_do_not_stop_real_focus(self):
        await self.prepare()
        await self.focus_two()
        for bad in ("刚才他说先别管他", "不要叫二号停下", "如果我说二号回来呢", "刚才那个？",
                    "你是说还是让二号去吗", "“先别管他”", "刚才那个", "不要停止追击", "二号去打那个骑士？"):
            await self.say_now(bad)
        self.assertEqual(len(self.commands()), 1)
        self.assertFalse(self.inputs)

    async def check_slow_ranker(self, command, tool):
        import agent.voice_context as context
        old_rank = context.rank
        started, finish, done = threading.Event(), threading.Event(), threading.Event()

        def slow(*args):
            started.set()
            finish.wait(1.5)
            done.set()
            return old_rank(*args)

        for uncertain in (True, False):
            await self.prepare()
            if command == "停":
                key = await self.focus_two()
                self.tools.answers.append(receipt([A2], "completed", "cancelled"))
                self.tools.answers.append(receipt([A2], "preempted", "cancelled", 2))
            started.clear()
            finish.clear()
            done.clear()
            with patch.object(context, "rank", slow):
                try:
                    self.start_turn("wake")
                    rows = (("乃我", .81), ("奶我", .8)) if uncertain else (("乃我", .81),)
                    self.confirm("乃我", alternatives=rows, uncertain=uncertain)
                    async with asyncio.timeout(.8):
                        while not started.is_set():
                            await asyncio.sleep(.001)
                    self.assertIsNotNone(self.host._advice if uncertain else self.host._resolving)
                    await asyncio.wait_for(self.say_now(command), .25)
                    self.assertFalse(done.is_set())
                    write = self.commands()[-1]
                    self.assertEqual(write["tool"], tool)
                    self.assertEqual(write["arguments"]["targets"], [A2])
                    if command == "停":
                        self.assertEqual(write["arguments"]["cancel_id"], key)
                finally:
                    finish.set()
                    await asyncio.to_thread(done.wait, 1)
                await self.tick(2)
                self.assertFalse(self.out("clarify") or self.inputs)

    async def test_slow_ranker_does_not_block_recall_or_restore_an_old_hint(self):
        await self.check_slow_ranker("二号回来", "move")

    async def test_slow_ranker_does_not_block_stop_or_restore_an_old_hint(self):
        await self.check_slow_ranker("停", "cancel")

    async def test_exact_short_command_never_schedules_ranking_or_model(self):
        with patch("agent.voice_context.rank", side_effect=AssertionError("no ranking")):
            for command in ("二号回来", "打这个", "奶我", "停", "保护我"):
                await self.prepare()
                await self.say_now(command, alternatives=((command, .95),))
                self.assertEqual(self.out("voice_decision")[0]["source"], "local")
                self.assertFalse(self.inputs)
