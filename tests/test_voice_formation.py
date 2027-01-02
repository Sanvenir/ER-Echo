"""Standing placements through a fake provider and the real single writer."""
import asyncio
import unittest

from agent.role import Role, position
from agent.voice_formation import parse, permits, restrict
from agent.voice_practice import describe
from agent.voice_semantics import candidates, select
from harness._acp import prompt
from test_voice_role import VoiceFixture
from test_voice_tactical_host import quiet_field
from test_voice_tactical_view import body, choose, request


ROLE = Role((2,), "A", tactical=True)


def scene(base=None):
    field = quiet_field()
    field["abilities"]["formation"] = True
    me = field["party"][1]
    me.update(exclusive=True, combat_order="free")
    if base is not None:
        me["formation"] = dict(forward_m=base[0], right_m=base[1], state="moving")
    return field


def menu(field, text):
    return list(candidates(ROLE, field, {}, [], False, text=text, name="小月"))


def placement(field, text):
    return parse(text, field, ROLE.bind(field), name="小月")


class FormationLanguage(unittest.TestCase):
    def test_exact_single_candidate_per_request(self):
        field = scene()
        for text, mode, forward, right in (
                ("小月，请一直保持在我前面十五米。", "formation", 15, 0),
                ("小月，保持在我右边三米", "formation", 0, 3),
                ("小月，二号，在我右边三米保持阵型", "formation", 0, 3),
                ("小月，保持在我前面，十五米左右。", "formation", 15, 0),
                ("小月，保持阵型，遇敌自由迎战", "formation", -3, 0),
                ("走我右前方", "formation", 2, 2),
                ("一直待在我身后", "formation", -3, 0),
                ("二号，一直跟在我左后方十米", "formation", -7, -7),
                ("２号，保持在我的正前方３０米", "formation", 30, 0),
                ("保持在左侧两米", "formation", 0, -2),
                ("保持队形，右边五米", "formation", 0, 5),
                ("去我左边十五米", "once", 0, -15),
                ("在我右边二十米等我", "hold", 0, 20),
                ("跟在我身后十二米", "follow", -12, 0),
                ("去右前方三十米", "once", 21, 21)):
            with self.subTest(text=text):
                expected = position(mode, forward, right)
                self.assertEqual(menu(field, text), [expected])
                parsed = placement(field, text)
                self.assertTrue(permits(parsed, expected, field, ROLE.bind(field)))
                self.assertFalse(permits(parsed, position(mode, 1, 1), field, ROLE.bind(field)))
                self.assertFalse(permits(parsed, {"action": "recall"}, field, ROLE.bind(field)))
                self.assertEqual(restrict(parsed, []), [])

    def test_no_standing_actions_on_ordinary_turns(self):
        field = scene((-3, 2))
        for text in ("", "回来", "你去打我锁定的敌人", "在我身后跟紧", "跟着我",
                     "一直跟我转火", "去我右边两米", "打我右边那个敌人", "你身后有敌人",
                     "我引怪，你绕到我右后方跟着", "我去引怪，你绕到右边等我", "去右边一点"):
            with self.subTest(text=text):
                self.assertIsNone(placement(field, text))
                options = menu(field, text)
                self.assertTrue(options)
                self.assertFalse(any(a.get("plan", {}).get("mode") in ("formation", "disband")
                                     for a in options))
        self.assertFalse(permits(None, position("formation", -3), field, ROLE.bind(field)))
        self.assertFalse(permits(None, position("disband"), field, ROLE.bind(field)))

    def test_unsafe_ambiguous_and_other_slots_are_read_only(self):
        field = scene((-3, 2))
        for text in ("不要保持阵型", "别再往左一米", "假如一直待在我身后", "他说走我右前方",
                     "你能保持在我左边吗", "一直跟着我吗？", "一直保持在我前面十五米？", "“解除阵型”",
                     "一号保持在我左侧", "一号和二号，保持阵型", "小明，走我右前方",
                     "小月，保持在我左边还是右边", "保持在我前面和后面", "保持阵型，攻击他",
                     "解除阵型并归队", "一直站在我前面等我", "保持阵型，别打了",
                     "保持在我身后-5米", "保持在我左边2.5米"):
            with self.subTest(text=text):
                self.assertEqual(placement(field, text).error, "readonly")
                self.assertEqual(menu(field, text), [])
        field["party"][0]["name"] = "小月"
        self.assertEqual(menu(field, "小月，保持在我右边三米"), [])

    def test_relative_offset_uses_live_order_and_never_reapplies_the_delta(self):
        field = scene((15, 2))
        text = "再往左一米"
        expected = position("formation", 15, 1)
        self.assertEqual(menu(field, text), [expected])
        self.assertEqual(menu(field, "保持阵型"), [position("formation", 15, 2)])
        self.assertEqual(menu(field, "改到我右边三米"), [position("formation", 0, 3)])
        self.assertEqual(menu(field, "解除阵型"), [position("disband")])
        self.assertIsNone(select(position("formation", 15), [expected], [expected]))
        parsed = placement(field, text)
        cancel = placement(field, "解除阵型")
        field["party"][1]["formation"]["state"] = "paused"
        self.assertTrue(permits(parsed, expected, field, ROLE.bind(field)))
        self.assertTrue(permits(parsed, expected | dict(slots=[2]), field, ROLE.bind(field)))
        self.assertFalse(permits(parsed, expected | dict(slots=[1]), field, ROLE.bind(field)))
        field["party"][1]["formation"]["right_m"] = 3
        self.assertFalse(permits(parsed, expected, field, ROLE.bind(field)))
        self.assertFalse(permits(cancel, position("disband"), field, ROLE.bind(field)))
        self.assertIsNone(select(expected, [expected], menu(field, text)))

    def test_invalid_reference_radius_and_stand_down(self):
        for field, text, error in (
                (scene(), "再往左一米", "position_reference"),
                (scene(), "解除阵型", "position_reference"),
                (scene(), "保持在我前面三十一米", "position_range"),
                (scene(), "保持在右前方31米", "position_range"),
                (scene(), "去我右边50米", "position_range"),
                (scene(), "保持在我左边零米", "position_range"),
                (scene((30, 0)), "再往左一米", "position_range"),
                (scene((0, 1)), "再往左一米", "unclear_direction"),
                (quiet_field(), "保持阵型", "unsupported")):
            with self.subTest(text=text):
                self.assertEqual(placement(field, text).error, error)
                self.assertEqual(menu(field, text), [])
        for state in ("cease", "retreat"):
            field = scene((-3, 0))
            field["party"][1]["combat_order"] = state
            self.assertEqual(placement(field, "保持阵型，遇敌自由迎战").error, "formation_stopped")
            self.assertEqual(menu(field, "保持阵型"), [])
            self.assertEqual(menu(field, "解除阵型"), [position("disband")])

    def test_acp_pick_labels_and_preview(self):
        keep = position("formation", 15, 0)
        clear = position("disband")
        req = request(actions=[keep, clear])
        self.assertEqual(body(req)["picks"], {"t7a1": "保持阵位 [15,0]", "t7a2": "解除阵位"})
        self.assertIn("合距最多30米", prompt(req))
        self.assertIn("不要再加减一次", prompt(req))
        self.assertEqual(choose(req, pick="t7a1"), keep)
        self.assertEqual(choose(req, pick="t7a1", offset=[18, 24]), position("formation", 18, 24))
        self.assertEqual(choose(req, pick="t7a2"), clear)
        for pick, offset in (("t7a1", [0, 0]), ("t7a1", [22, 22]), ("t7a2", [0, 0])):
            with self.assertRaises(ValueError):
                choose(req, pick=pick, offset=offset)
        self.assertEqual(describe(keep | dict(slots=[2])), "2号 保持阵位 前方15米")
        self.assertEqual(describe(clear | dict(slots=[2])), "2号 解除阵位")


class FormationHost(VoiceFixture):
    async def ask(self, text, answer, *, source="free", field=None):
        await self.begin(answer, role=ROLE, field=field or scene(), local_commands=True,
                         semantic=True, allow_speech_provider=True, conversation="B")
        self.host.companion_name = "小月"
        self.start_turn(source)
        self.assertTrue(self.host.feed(self.event("final", text=text)))
        await self.tick(5)

    async def test_same_model_gate_for_free_text_and_ptt(self):
        for source in ("free", "text", "ptt"):
            with self.subTest(source=source):
                plan = position("formation", 15)
                await self.ask("小月，请一直保持在我前面十五米", plan, source=source)
                self.assertEqual(self.inputs[0]["view"]["actions"], [plan])
                self.assertEqual([w["arguments"]["plan"] for w in self.tools.writes], [plan["plan"]])
                await self.host.close()

    async def test_silence_and_wrong_model_choice_do_not_move(self):
        for answer in ({}, position("formation", 2), position("follow", -3), {"action": "recall"}):
            await self.ask("一直待在我身后", answer)
            self.assertEqual(self.inputs[0]["view"]["actions"], [position("formation", -3)])
            self.assertFalse(self.tools.writes)
            await self.host.close()

    async def test_update_and_disband_have_single_explicit_writes(self):
        for text, plan in (
                ("保持在我右边三米", position("formation", 0, 3)),
                ("保持在我右侧三米", position("formation", 0, 3)),
                ("保持在我右手边三米", position("formation", 0, 3)),
                ("再往左一米", position("formation", 15, 1)),
                ("解除阵型", position("disband")),
                ("走到我右边十五米", position("once", 0, 15)),
                ("去我右侧二十米等我", position("hold", 0, 20)),
                ("跟在我身后十二米", position("follow", -12, 0))):
            with self.subTest(text=text):
                await self.ask(text, plan, field=scene((15, 2)))
                self.assertEqual(self.inputs[0]["view"]["actions"], [plan])
                self.assertEqual([w["arguments"]["plan"] for w in self.tools.writes], [plan["plan"]])
                await self.host.close()

    async def test_corrupt_side_never_opens_the_general_movement_menu(self):
        # SAPI -> SenseVoice free / whole-wave readings for 右边, then a
        # second form with 的. Never guess the missing direction.
        for text in ("小月保持在我又感三米", "保持在我右干三米", "保持在我的右感三米",
                     "再往又感一米", "保持在我波浪三米"):
            with self.subTest(text=text):
                field = scene((15, 0))
                self.assertEqual(menu(field, text), [])
                await self.ask(text, position("once", -2), field=field)
                self.assertFalse(self.tools.writes)
                self.assertFalse(self.inputs)
                self.assertEqual(self.out("clarify")[-1]["reason"], "unclear_direction")
                await self.host.close()

    async def test_negation_questions_others_and_mixed_orders_never_write(self):
        for text in ("小月，别保持在我右边三米", "小月，解除阵型吗？", "一号，解除阵型",
                     "一号，保持在我又感三米", "别保持在我又感三米", "小明，保持在我又感三米",
                     "二号，保持阵型，别打了", "再往左一米然后攻击他", "小月，保持在右边三十一米"):
            with self.subTest(text=text):
                await self.ask(text, position("formation", 0, 3), field=scene((15, 2)))
                self.assertFalse(self.tools.writes)
                self.assertFalse(any(req["view"]["actions"] for req in self.inputs))
                await self.host.close()

    async def test_no_adjustment_when_base_changed_during_model_turn(self):
        answer = asyncio.Future()
        await self.ask("再往左一米", answer, field=scene((15, 2)))
        self.assertEqual(self.inputs[0]["view"]["party"][1]["formation"]["right_m"], 2)
        self.tools.field["party"][1]["formation"]["right_m"] = 3
        self.advance(.1)
        answer.set_result(position("formation", 15, 1))
        await self.tick(4)
        self.assertFalse(self.tools.writes)
