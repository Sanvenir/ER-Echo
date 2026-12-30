"""V1.5. In-memory public snapshots, captured ASR shapes and synthetic timing."""
import asyncio
from copy import deepcopy
from threading import Event
import unittest
from unittest.mock import patch

from test_role_host import A1, A2
from test_role_magic import magic
from test_role_reliability import full_party
from test_voice_role import VoiceFixture
from voice import context
from voice.context import Context, rank


def scene():
    field = magic()
    field["party"][0]["name"] = "小岚"
    field["party"][1]["name"] = "小月"
    field["party"][1]["spells"][2]["spell_id"] = 4000
    field["contacts"][0]["boss"] = True
    return field


class Vocabulary(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.v = Context()
        self.addAsyncCleanup(self.v.close)

    async def finish(self):
        if self.v._task:
            await asyncio.wait_for(asyncio.shield(self.v._task), 1)
        self.assertIsNotNone(self.v.current)
        return self.v.current

    async def test_only_bound_live_actor_and_current_equipment(self):
        f = scene()
        original = deepcopy(f)
        self.v.update(f, [A2])
        self.assertIsNone(self.v.current)
        lex = await self.finish()
        self.assertEqual(f, original)
        self.assertEqual(lex.members, (("小月", (2,)),))
        self.assertEqual(lex.slots, (2,))
        self.assertNotIn("小岚", lex.terms)
        self.assertNotIn("1号", lex.terms)
        self.assertTrue({"二号", "2号", "治疗", "祷告", "魔法", "辉石魔砾"} <= set(lex.terms))
        self.assertIn((2, 4000, "sorcery"), lex.spells)
        f["context"]["snapshot_seq"] += 1
        f["player"]["hp"] -= 3
        self.v.update(f, [A2])
        self.assertIs(lex, self.v.current)  # No per-frame job.
        f["party"][1]["spells"][2]["reason"] = "unsupported"
        self.v.update(f, [A2])
        self.assertIsNone(self.v.current)
        lex = await self.finish()
        self.assertNotIn("辉石魔砾", lex.terms)
        f["party"][1]["spells"].clear()
        self.v.update(f, [A2])
        self.assertFalse((await self.finish()).spells)

    async def test_revoke_loading_rebind_replace_and_death(self):
        for kind in ("grant", "control", "dead", "actor", "empty", "duplicate", "player"):
            with self.subTest(kind=kind):
                f = deepcopy(scene())
                self.v.update(f, [A2])
                await self.finish()
                if kind == "grant":
                    f["grants"] = [A1]
                if kind == "control":
                    f["control"] = "loading"
                if kind == "actor":
                    f["party"][1]["target"] = dict(A2, actor_id="new")
                if kind == "dead":
                    f["party"][1]["hp"] = 0
                if kind == "duplicate":
                    f["party"][0]["target"] = dict(A2)
                if kind == "player":
                    f["player"] = None
                self.v.update(f, [] if kind == "empty" else [A2])
                self.assertIsNone(self.v.current)
        f = scene()
        self.v.update(f, [A2])
        old = await self.finish()
        for key in ("world_id", "session_id"):
            f["context"][key] += "a"
            self.v.update(f, [A2])
            self.assertIsNone(self.v.current)
            new = await self.finish()
            self.assertEqual(new, old)
            self.assertIsNot(new, old)
            old = new

    async def test_hidden_and_dead_contacts_never_create_terms(self):
        f = scene()
        words = {"首领", "锁定目标", "敌人"}
        f["perception"] = "open"
        self.v.update(f, [A2])
        lex = await self.finish()
        self.assertTrue(words <= set(lex.terms))
        f["perception"] = "party"
        self.v.update(f, [A2])
        self.assertIsNone(self.v.current)
        hidden = await self.finish()
        self.assertTrue(words.isdisjoint(hidden.terms))
        f["contacts"].clear()
        self.v.update(f, [A2])
        self.assertIs(self.v.current, hidden)
        f = scene()
        f["perception"] = "shared"
        for e in f["contacts"]:
            e["source"] = "unconfirmed"
        self.v.update(f, [A2])
        self.assertEqual(await self.finish(), hidden)
        f = scene()
        for e in f["contacts"]:
            e["hp"] = 0
        self.v.update(f, [A2])
        self.assertEqual(await self.finish(), hidden)
        self.assertNotIn("骑士", hidden.terms)
        self.assertNotIn("关卡前方", hidden.terms)

    async def test_burst_keeps_one_latest_snapshot_and_never_publishes_stale_result(self):
        started, release = Event(), Event()
        build = context._build
        calls = []

        def delayed(*args):
            calls.append(args)
            started.set()
            release.wait(2)
            return build(*args)

        with patch.object(context, "_build", delayed):
            f = scene()
            try:
                self.v.update(f, [A2])
                self.assertTrue(await asyncio.to_thread(started.wait, 1))
                self.v.clear()
                for n in range(100):
                    f["party"][1]["name"] = f"乙{n}"
                    self.v.update(f, [A2])
                f["party"][1]["name"] = "未提交"
                self.assertIsNone(self.v.current)
                self.assertEqual(len(calls), 1)
            finally:
                release.set()
            self.assertEqual((await self.finish()).members, (("乙99", (2,)),))
            self.assertEqual(len(calls), 2)

    async def test_timeout_leaves_no_table_and_recovers_on_next_observation(self):
        release = Event()
        f = scene()
        with patch.object(context, "_build", side_effect=lambda *args: release.wait(2)):
            try:
                self.v.update(f, [A2])
                await asyncio.wait_for(self.v._task, .8)
                self.assertIsNone(self.v.current)
            finally:
                release.set()
        self.v.update(f, [A2])
        await self.finish()

    async def test_clear_and_close_while_running(self):
        opened, release = Event(), Event()

        def pause(*args):
            opened.set()
            release.wait(2)

        with patch.object(context, "_build", pause):
            try:
                self.v.update(scene(), [A2])
                self.assertTrue(await asyncio.to_thread(opened.wait, 1))
                self.v.clear()
                await asyncio.wait_for(self.v.close(), .3)
                self.v.update(scene(), [A2])
                self.assertIsNone(self.v.current)
            finally:
                release.set()

    async def test_names_suggestions_and_scores_do_not_replace_original_intent(self):
        f = full_party()
        self.v.update(f, f["grants"])
        lex = await self.finish()
        self.assertEqual(lex.members, (("同一档案", tuple(range(1, 11))),))
        self.assertEqual(rank((("同一档案回来", .9),), lex).reason, "ambiguous_name")
        rows = (("同一挡案回来", .69), ("同一档案回来", .65))
        result = rank(rows, lex)
        self.assertEqual(result.reason, "ambiguous_name")
        self.assertEqual(result.candidates, rows[::-1])
        self.assertNotIn("同一档案", repr(lex) + repr(result))
        self.v.update(scene(), [A2])
        lex = await self.finish()
        for a, b in [("小悦跟上", "小月跟上"), ("二好跟上", "二号跟上"),
                     ("灰石魔力", "辉石魔砾"), ("手领", "首领")]:
            candidates = ((a, .7), (b, .65))
            ranked = rank(candidates, lex)
            self.assertEqual(ranked.reason, "uncertain")
            self.assertEqual(ranked.candidates, candidates[::-1])
            self.assertEqual(candidates[0][0], a)
        rows = (("小悦跟上", .9), ("小月跟上", .4))
        self.assertEqual(rank(rows, lex).candidates, rows)

    async def test_only_a_question_for_low_hp_homophone(self):
        f = scene()
        f["player"]["hp"] = 1
        f["party"][1]["spells"].clear()
        self.v.update(f, [A2])
        low = await self.finish()
        for first in ("乃我", "二号耐我", "奈我"):
            rows = ((first, None),)
            result = rank(rows, low)
            self.assertEqual(result.reason, "possible_heal")
            self.assertEqual(result.candidates, rows)
        both = (("二号乃我", .71), ("二号奶我", .68))
        result = rank(both, low)
        self.assertEqual(result.reason, "possible_heal")
        self.assertEqual(result.candidates, both[::-1])
        f["player"]["hp"] = f["player"]["max_hp"]
        self.v.update(f, [A2])
        normal = await self.finish()
        self.assertNotEqual(rank(both, normal).reason, "possible_heal")
        self.assertEqual(rank(both, normal).candidates, both)

    async def test_protected_semantics_and_unauthorized_address(self):
        self.v.update(scene(), [A2])
        lex = await self.finish()
        for text in ("二号别回来", "他说二号回来", "如果二号回来", "二号回来？",
                     "“二号回来”", "小月，你说过回来", "二号不对一号回来", "二号要是回来",
                     "全队回来", "一号回来", "一号和二号回来", "/pause"):
            for pair in ((text, "二号回来"), ("二号回来", text)):
                rows = ((pair[0], .63), (pair[1], .67))
                asked = rank(rows, lex)
                self.assertEqual(asked.reason, "uncertain")
                self.assertEqual(asked.candidates, rows)

    async def test_missing_confidence_and_malformed_candidates(self):
        self.v.update(scene(), [A2])
        lex = await self.finish()
        for rows in ((("小悦", None), ("小月", .9)), (("小悦", .8), ("小月", None)),
                     (("小悦", .8),), (("小悦", None),)):
            self.assertEqual(rank(rows, lex).candidates, rows)
            self.assertEqual(rank(rows, None).candidates, rows)
        for rows in ((), (("大小", 1),) * 6, (("x", True),), (("x", float("nan")),),
                     (("x", -1),), (("x", 2),), (("a\n", .5),), ((1, .3),)):
            self.assertEqual(rank(rows, lex).reason, "uncertain")
            self.assertFalse(rank(rows, lex).candidates)


class Priority(VoiceFixture):
    async def test_five_clear_commands_do_not_call_rank(self):
        with patch("agent.voice_context.rank", side_effect=AssertionError("short command")) as ranking:
            for text, expected in (("二号回来", ["move"]), ("停", []), ("打这个", ["focus"]),
                                   ("奶我", ["cast"]), ("保护我", ["focus"])):
                with self.subTest(text=text):
                    await self.begin(context_enabled=True)
                    self.start_turn("wake")
                    self.assertTrue(self.host.feed(self.event("final", text=text),
                                                   alternatives=((text, .96),)))
                    await self.tick()
                    self.assertFalse(self.inputs)
                    self.assertEqual([c["tool"] for c in self.tools.writes if c["tool"] != "get_actor"],
                                     expected)
                    await self.host.close()
            ranking.assert_not_called()

    async def test_interrupt_slow_rank_and_vocabulary_with_local_command(self):
        release, building, ranking = Event(), Event(), Event()

        def slow_build(*attrs):
            building.set()
            release.wait(2)

        def slow_rank(*args):
            ranking.set()
            release.wait(2)
            return rank(*args)

        with patch.object(context, "_build", slow_build), patch("agent.voice_context.rank", slow_rank):
            try:
                await self.begin(context_enabled=True)
                self.assertTrue(await asyncio.to_thread(building.wait, 1))
                self.start_turn("ptt")
                self.assertTrue(self.host.feed(self.event("final", text="乃我"),
                                               alternatives=(("乃我", .71), ("奶我", .70))))
                self.assertTrue(await asyncio.to_thread(ranking.wait, 1))
                for command in ("停", "二号回来"):
                    self.start_turn("ptt")
                    self.assertTrue(self.host.feed(self.event("final", text=command)))
                    await self.tick()
                writes = [c for c in self.tools.writes if c["tool"] != "get_actor"]
                self.assertEqual([c["tool"] for c in writes], ["move"])
                self.assertEqual(writes[0]["arguments"]["targets"], [A2])
                self.assertFalse(self.inputs)
            finally:
                release.set()
            await self.tick(3)
            self.assertFalse(self.out("clarify"))
            self.assertEqual(len(self.out("submit")), 1)
