"""Tactical observations and ACP shortcuts, using only synthetic public snapshots."""
from copy import deepcopy
import json
import os
import unittest

import voice_contract as vc
from agent.role import Role, cast, expression, focus, observation, position, rule
from agent.voice_semantics import candidates, select
from agent.voice_tactics import Tactics
from harness import create_provider
from harness._acp import prompt, resolve
from test_role_magic import magic


def request(source="free", *, actions=(), tactical=True, speak=True):
    field = magic()
    field["player"].update(pos=dict(x=23, y=4, z=19), heading_deg=90)
    field["party"][0]["spells"] = [dict(field["party"][1]["spells"][0], spell_id=9191)]
    field["party"][1].update(name="PRIVATE", pos=dict(x=23, y=6, z=16))
    field["contacts"][0].update(pos=dict(x=26, y=10, z=16), height_m=6, boss=True)
    role = Role((2,), "C")
    data = observation(role, field, role.bind(field), [], {}, None)
    data.update(tactical=tactical, actions=list(actions), can_speak=speak, in_progress=["focus"])
    return vc.event("decide", "voice", 7, 3, source=source, at_ms=0, budget_ms=4000,
                    view=vc.project(data), text="" if source == "event" else "你看到了什么？")


def body(req):
    return json.loads(prompt(req).splitlines()[-1])


def choose(req, **raw):
    intent = resolve(req, raw)
    return vc.accept(req, vc.respond(req, intent, at_ms=10), at_ms=20)


class TacticalView(unittest.TestCase):
    def test_player_priority_is_only_in_actionable_player_turns(self):
        orders = [dict(action="recall"), dict(action="cancel")]
        for source in ("free", "wake", "player", "event"):
            line = prompt(request(source, actions=orders))
            self.assertEqual("玩家的新命令优先" in line, source != "event")
            self.assertIn("不向玩家播报", line)
        no_actions = prompt(request("free"))
        self.assertIn("等候就沉默", no_actions)
        self.assertNotIn("必须用 say", no_actions)
        self.assertNotIn("玩家的新命令优先", no_actions)

    def test_cease_pick_is_stationary_and_cannot_include_offsets(self):
        req = request(actions=[position("cease")])
        self.assertIn("原地停手", body(req)["picks"]["t7a1"])
        self.assertEqual(choose(req, pick="t7a1"), position("cease"))
        for offset in ([0, 0], [1, 0]):
            with self.assertRaises(ValueError):
                choose(req, pick="t7a1", offset=offset)
        self.assertIsNone(select(position("cease", 1), [position("cease")], [position("cease")]))

    def test_observation_has_threat_height_direction_and_scoped_magic_only(self):
        req = request()
        self.assertEqual(vc.loads(vc.encode(req)), req)
        view = req["view"]
        ally, me = view["party"]
        lock, threat = view["contacts"]
        self.assertEqual(view["in_progress"], ["focus"])
        self.assertEqual(view["player"]["attacker_id"], threat["enemy_id"])
        self.assertEqual(ally["order_enemy_id"], lock["enemy_id"])
        self.assertEqual((me["height_m"], me["bearing_deg"]), (2, 90))
        self.assertEqual((lock["distance_to_me_m"], lock["height_to_me_m"]), (5, 4))
        self.assertTrue(lock["boss"])
        self.assertEqual((threat["engaged_by"], threat["attacking"]), ([1], 0))
        self.assertNotIn("spells", ally)
        self.assertEqual(me["spells"][0], dict(kind="heal", reason="ready", spell_id=101,
                                               slot=0, fp_cost=20, range_m=6))
        for forbidden in ("PRIVATE", "9191", '"pos"', "actor_id", "task_id", "heading_deg"):
            self.assertNotIn(forbidden, json.dumps(view))

    def test_chat_and_review_omit_identifiers_even_with_threat_and_magic(self):
        for source in ("free", "event", "review", "player"):
            req = request(source)
            original = deepcopy(req)
            text = prompt(req)
            for private in ("enemy_id", "attacker_id", "E1", "E2", "spell_id", "picks", "actions"):
                self.assertNotIn(private, text)
            self.assertIn('"kind":"heal"', text)
            self.assertEqual(body(req)["view"]["contacts"][0]["targeted_by"], ["玩家"])
            self.assertEqual(req, original)

    def test_disallow_extra_fields_out_of_scope_spells_and_unseen_handles(self):
        for mutate in (
            lambda v: v.update(tactical=1),
            lambda v: v["party"][1].update(native_combat=1),
            lambda v: v.update(in_progress=["shell"]),
            lambda v: v["player"].update(attacker_id="E3"),
            lambda v: v["party"][0].update(spells=[]),
            lambda v: v["party"][1].update(order_enemy_id="E3"),
            lambda v: v["party"][1]["spells"][0].update(reason="text"),
            lambda v: v["contacts"][0].update(pos=None),
            lambda v: v["contacts"][0].update(boss=1),
            lambda v: v["contacts"][0].update(engaged_by=[1, 1]),
            lambda v: v["contacts"][0].update(distance_to_me_m=-1),
            lambda v: v["contacts"][0].update(height_to_me_m="text"),
        ):
            req = request()
            mutate(req["view"])
            with self.assertRaises(ValueError):
                vc.validate(req)

    def test_old_contract_and_nonproactive_role_cannot_gain_event_privileges(self):
        req = request("event", tactical=False, actions=[dict(action="recall")])
        self.assertNotIn("tactical", req["view"])
        self.assertNotIn("spells", req["view"]["party"][1])
        self.assertNotIn("picks", body(req))
        req["view"]["tactical"] = True
        with self.assertRaises(ValueError):
            vc.validate(req)
        req = request("event", actions=[dict(action="recall")])
        req["view"]["mode"] = "A"
        with self.assertRaises(ValueError):
            vc.validate(req)

    def test_shortcuts_round_trip_with_exact_target_magic_and_task(self):
        actions = [dict(action="recall"), dict(action="cancel"), focus("force", "E2"),
                   focus("prefer", "E1"), focus("weights", protect=0, assist=100), focus("weights"),
                   position("follow"), position("once"), position("hold"), rule(101),
                   cast(101, "player"), cast(101, "self"), cast(102, "self"), cast(103, "enemy", "E2"),
                   cast(104, "enemy", "E1"), expression("beckon"), dict(action="gesture", gesture_id=60)]
        for source in ("event", "free", "wake", "player"):
            req = request(source, actions=actions, speak=source != "event")
            data = body(req)
            self.assertNotIn("actions", data["view"])
            self.assertEqual(len(data["picks"]), len(actions))
            for key, item in zip(data["picks"], actions):
                self.assertEqual(choose(req, pick=key), item)
                with self.assertRaises(ValueError):
                    choose(req | dict(turn=8), pick=key)
            if source == "event":
                self.assertIn("自主行动", prompt(req))
                self.assertIn("本轮禁言", prompt(req))
                self.assertIn("不要反复", prompt(req))
            if source == "free":
                self.assertIn("持续拾音", prompt(req))
                self.assertNotIn("本轮禁言", prompt(req))

    def test_offset_only_applies_to_position_and_does_not_modify_invitation(self):
        req = request(actions=[position("once", -2, 0), focus("force", "E1")])
        original = deepcopy(req)
        stance, attack = body(req)["picks"]
        answer = choose(req, pick=stance, offset=[4, -3], say="我去左前方。")
        self.assertEqual(answer, position("once", 4, -3) | dict(say="我去左前方。"))
        self.assertEqual(req, original)
        for offset in ([30, 0], [18, -24]):
            self.assertEqual(choose(req, pick=stance, offset=offset), position("once", *offset))
        for offset in ([31, 0], [22, 22], [3], [True, 2], [1, 2.5], [1, 2, 3], None):
            with self.assertRaises(ValueError):
                choose(req, pick=stance, offset=offset)
        for extra in (dict(offset=[2, 1]), dict(slots=[1]), dict(enemy_id="E2"), dict(action="recall")):
            with self.assertRaises(ValueError):
                choose(req, pick=attack, **extra)

    def test_visible_lock_leash_and_slope_depend_on_live_capabilities(self):
        field = magic()
        role = Role((2,), "C", tactical=True)
        field["party"][1].update(exclusive=True, pos=dict(x=0, y=0, z=0))
        for extended, distance, horizontal, height, leash in (
                (False, 35, 35, 0, 35), (False, 36, 36, 0, None),
                (False, 28, 24, 12, None), (True, 28, 24, 12, 50),
                (True, 26, 23, 12, None), (True, 32, 29, 13, None),
                (True, 50, 50, 0, 50), (True, 51, 51, 0, None)):
            with self.subTest(extended=extended, distance=distance, height=height):
                if extended:
                    field["abilities"]["formation"] = True
                else:
                    field["abilities"].pop("formation", None)
                field["contacts"][0].update(distance_m=distance, pos=dict(x=horizontal, y=height, z=0))
                actions = candidates(role, field, {}, [], False, text="打我锁定的目标")
                attacks = [a for a in actions if a["action"] == "focus"]
                expected = [focus("force", "E1", chase_m=leash)] if leash else []
                self.assertEqual(attacks, expected)


@unittest.skipUnless(os.getenv("ECHO_LIVE_ACP") == "dsh", "opt-in DSH with synthetic battlefield")
class LiveTacticalView(unittest.IsolatedAsyncioTestCase):
    """Real decisions only. No microphone, speakers, Bridge or game writes."""

    def scenario(self, number, mode, text):
        field = magic()
        field["abilities"]["formation"] = True
        role = Role((2,), "C", tactical=True)
        ally, me = field["party"]
        me.update(pos=dict(x=1, y=0, z=0), distance_m=1, action="idle",
                  exclusive=True, native_combat=True, navigation="none", occupancy="free")
        player = field["player"]
        player.update(pos=dict(x=0, y=0, z=0), heading_deg=0, hp=1000)
        contacts = field["contacts"]
        meters = 53 if mode == "blocked" else 43
        contacts[0].update(pos=dict(x=0, y=0, z=meters), height_m=0, bearing_deg=0, distance_m=meters)
        contacts[1].update(pos=dict(x=4, y=0, z=0), height_m=0, bearing_deg=90, distance_m=4)
        events = []
        if mode in ("threat", "healer", "low", "cease"):
            if mode == "healer":
                me["spells"] = me["spells"][:1]
            if mode == "cease":
                me.update(action="combat", enemy_id="E2")
            player["enemy_id"] = None
            del contacts[0]
            if mode == "low":
                player["hp"] = 180
                events.append(dict(kind="player_low_hp"))
            else:
                player["action"] = "combat"
                events.append(dict(kind="hit"))
        else:
            player.update(damage=0, damage_age_ms=None, attacker_id=None)
            if mode in ("quiet", "travel"):
                contacts.clear()
                player["enemy_id"] = None
                ally.update(action="idle", hp=1000)
                me["hp"] = 1000
                if mode == "travel":
                    me.update(pos=dict(x=0, y=0, z=-19), distance_m=19)
                    player["action"] = "moving"
        data = observation(role, field, role.bind(field), events, {}, None)
        data["tactical"] = True
        if text:
            data["actions"] = list(candidates(role, field, {}, [], False, text=text))
        else:
            data["can_speak"] = False
            data["actions"] = Tactics().options(data["actions"], field, role.bind(field), 1000)
        return vc.event("decide", "synthetic", number, 1, source="free" if text else "event",
                        text=text, budget_ms=12000, view=vc.project(data))

    async def test_decisions_against_synthetic_snapshots(self):
        model = create_provider("dsh")
        self.addAsyncCleanup(model.aclose)
        await model.warmup()
        trials = [("threat", ""), ("low", ""), ("quiet", ""), ("far", "快去打我锁定的敌人。"),
                  ("threat", "我挨打了，保护我！"), ("healer", ""),
                  ("blocked", "快去打我刚锁定的那个。"), ("quiet", "你身上有哪些法术？"),
                  ("travel", ""), ("cease", "二号，先别打了，原地停手。")]
        for turn, (mode, text) in enumerate(trials, 1):
            with self.subTest(turn=turn):
                req = self.scenario(turn, mode, text)
                intent = vc.accept(req, await model(req))
                plan, line = vc.split_intent(intent)
                self.assertFalse(model.last_stats.get("tool_calls"))
                self.assertFalse(model.last_stats.get("denied"))
                print(turn, mode, model.last_stats["elapsed_ms"], intent, flush=True)
                if plan:
                    live = req["view"]["actions"]
                    self.assertEqual(select(plan, live, live, bound_slot=2), plan)
                if mode == "cease":
                    self.assertEqual(plan, position("cease"))
                elif mode == "travel":
                    self.assertTrue(plan.get("plan", {}).get("mode") == "follow"
                                    or plan["action"] == "recall")
                elif mode == "far":
                    self.assertEqual(plan["action"], "focus")
                    self.assertEqual(plan["policy"]["enemy_id"], "E1")
                    self.assertEqual(plan["policy"]["chase_m"], 50)
                elif mode == "low":
                    self.assertEqual(plan, cast(101, "player"))
                elif mode in ("threat", "healer"):
                    if plan["action"] == "cast":
                        self.assertEqual(plan["spell"]["enemy_id"], "E2")
                    else:
                        self.assertEqual(plan["action"], "focus")
                        self.assertTrue(plan["policy"]["enemy_id"] == "E2" or plan["policy"]["protect"])
                else:
                    self.assertFalse(plan)
                    self.assertEqual(bool(line), bool(text))
