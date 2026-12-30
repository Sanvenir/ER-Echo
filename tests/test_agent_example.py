"""The optional example makes a new local choice from each public observation."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from copy import deepcopy

from agent.replay import exchanges
from agent.role import Role, observation
from agent.utility_role import decide


class UtilityRoleTests(unittest.TestCase):
    def setUp(self):
        field = deepcopy(exchanges("recall")[2][1]["data"])
        role = Role((2,))
        self.obs = observation(role, field, role.bind(field), [], {}, None)

    def test_same_low_hp_different_choices(self):
        self.assertEqual(decide(self.obs), {"action": "recall"})
        self.obs["party"][1]["distance_m"] = 2
        self.assertIn("say", decide(self.obs))
        self.obs["player"]["hp"] = self.obs["player"]["max_hp"]
        self.assertEqual(decide(self.obs), {})

    def test_requires_available_action_and_distance(self):
        self.obs["actions"] = []
        self.assertNotIn("action", decide(self.obs))
        self.obs["party"][1]["distance_m"] = None
        self.assertEqual(decide(self.obs), {})

    def test_never_claims_success_on_partial_or_pending(self):
        arrived = dict(state="completed", code="arrived", target=self.obs["actors"][0])
        self.obs["result"] = dict(tool="move", outcomes=[arrived, dict(state="failed", code="busy")])
        self.assertEqual(decide(self.obs), {})
        self.obs["result"]["outcomes"] = [arrived]
        self.assertIn("say", decide(self.obs))
        self.obs["in_progress"] = ["move"]
        self.assertEqual(decide(self.obs), {})

    def test_position_arrival_and_target_down_never_confirm_recall(self):
        for tool, code in (("position", "arrived"), ("focus", "target_down")):
            self.obs["result"] = dict(tool=tool, outcomes=[dict(state="completed", code=code)])
            for tactics in (False, True):
                self.assertEqual(decide(self.obs, tactics=tactics), {})


class TacticalExampleTests(unittest.TestCase):
    def setUp(self):
        field = deepcopy(exchanges("recall")[0][1]["data"])
        role = Role((2,))
        self.obs = observation(role, field, role.bind(field), [], {}, None)
        self.obs["player"].update(hp=1000, enemy_id="E1")
        self.guard = self.obs["party"][1]
        self.guard.update(distance_m=2, enemy_id=None, order_enemy_id=None)
        self.lock = self.obs["contacts"][0]
        self.threat = dict(self.lock, enemy_id="E37", source="party_contact",
                           distance_m=4, engaged_by=[1], attacking=0)
        self.obs["contacts"].append(self.threat)
        self.obs["actions"] += [
            dict(action="focus", policy=dict(mode=mode, enemy_id=enemy, protect=50,
                 assist=20, finish=0, spread=0, hold_ms=800, chase_m=15))
            for mode in ("prefer", "force") for enemy in ("E1", "E37")
        ]
        self.follow = dict(action="position", plan=dict(mode="follow", forward_m=1,
                           right_m=-2, near_m=2, far_m=5, chase_m=12))
        self.obs["actions"].append(self.follow)

    def test_active_and_recent_threats_compete_with_player_lock(self):
        self.assertEqual(decide(self.obs), {})
        chosen = decide(self.obs, tactics=True)
        self.assertIn(chosen, self.obs["actions"])
        self.assertEqual(chosen["policy"]["enemy_id"], "E37")
        self.assertEqual(chosen["policy"]["mode"], "force")
        self.threat["attacking"] = None
        self.obs["player"].update(attacker_id="E37", damage=30, damage_age_ms=100)
        self.assertEqual(decide(self.obs, tactics=True)["policy"]["enemy_id"], "E37")
        self.obs["player"]["damage_age_ms"] = 15000
        policy = decide(self.obs, tactics=True)["policy"]
        self.assertEqual((policy["enemy_id"], policy["mode"]), ("E1", "prefer"))

    def test_no_order_for_missing_unconfirmed_distant_or_dead_contact(self):
        self.obs["contacts"] = []
        self.assertEqual(decide(self.obs, tactics=True), {})
        for change in (dict(source="unconfirmed"), dict(distance_m=None), dict(distance_m=20), dict(hp=0)):
            self.obs["contacts"] = [dict(self.threat, **change)]
            self.assertEqual(decide(self.obs, tactics=True), {})

    def test_help_an_ally_without_reissuing_existing_focus(self):
        self.obs["contacts"] = [self.threat]
        self.threat["attacking"] = None
        self.assertEqual(decide(self.obs, tactics=True)["policy"]["enemy_id"], "E37")
        self.guard["order_enemy_id"] = "E37"
        self.assertEqual(decide(self.obs, tactics=True), {})
        self.guard.update(order_enemy_id=None, enemy_id="E37")
        self.assertEqual(decide(self.obs, tactics=True), {})
        self.guard["enemy_id"] = None
        self.threat["engaged_by"] = [1, 2]
        self.assertEqual(decide(self.obs, tactics=True), {})

    def test_protect_does_not_renew_a_stale_attacker(self):
        self.obs.update(mode="B", goal="protect", contacts=[self.threat])
        self.obs["actions"] = [dict(action="focus", policy=dict(
            mode="force", enemy_id="E37", protect=100, assist=0, finish=0, spread=0,
            hold_ms=1200, chase_m=15))]
        # Keep the lock after the damage evidence expires. A lock alone does
        # not authorize a forced target under the protect goal.
        self.threat.update(attacking=None, source="player_lock")
        self.obs["player"].update(enemy_id="E37", attacker_id="E37", damage=100, damage_age_ms=5000)
        self.assertEqual(decide(self.obs, tactics=True), self.obs["actions"][0])
        for age in (5001, None):
            self.obs["player"]["damage_age_ms"] = age
            self.assertEqual(decide(self.obs, tactics=True), {})

    def test_follow_competes_with_recall_and_silence(self):
        self.obs["contacts"] = []
        self.assertEqual(decide(self.obs, tactics=True), {})
        self.guard["distance_m"] = 12
        self.assertEqual(decide(self.obs, tactics=True), self.follow)
        self.obs["player"]["hp"] = 200
        self.assertEqual(decide(self.obs, tactics=True), {"action": "recall"})
        self.obs["actions"].clear()
        self.assertNotIn("action", decide(self.obs, tactics=True))

    def test_optional_stdin_adapter(self):
        for flags, expected in (([], {}), (["--tactics"], decide(self.obs, tactics=True))):
            proc = subprocess.run([sys.executable, "-B", "-m", "agent.utility_role", *flags],
                                  cwd=Path(__file__).resolve().parents[1],
                                  input=json.dumps(self.obs).encode(), capture_output=True,
                                  check=True, timeout=5)
            self.assertEqual(json.loads(proc.stdout), expected)


class SpellAndExpressionTests(unittest.TestCase):
    """Fabricated public turns only. No recordings, player names or credentials."""

    def setUp(self):
        self.heal = dict(spell_id=541, slot=1, kind="heal", fp_cost=18, range_m=4, reason="ready")
        self.cast = dict(action="cast", spell=dict(spell_id=541, aim="player", enemy_id=None))
        self.rule = dict(action="set_rule", rule=dict(hp_pct=40, spell_id=541, cooldown_ms=5000))
        self.cheer = dict(action="gesture", expression=dict(name="cheer", hold_ms=0))
        player = dict(action="idle", hp=310, max_hp=1000, fp=50, max_fp=60, pos=dict(x=0, y=0, z=0))
        self.caster = dict(player, hp=950, target=dict(slot=2, actor_id="A2"),
                           spells=[self.heal], pos=dict(x=2, y=0, z=0), distance_m=2)
        self.obs = dict(mode="C", goal=None, actors=[self.caster["target"]], party=[self.caster],
                        player=player, actions=[self.rule, self.cast, self.cheer], contacts=[],
                        events=[], in_progress=[], can_speak=True, result=None, perception="shared")

    def choose(self):
        selected = decide(self.obs, tactics=True)
        if "action" in selected:
            self.assertIn(selected, self.obs["actions"])
        return selected

    def test_b_and_c_compare_direct_aid_with_a_rule(self):
        for mode, goal in (("B", "protect"), ("C", None)):
            self.obs.update(mode=mode, goal=goal)
            self.caster.update(distance_m=2, pos=dict(x=2, y=0, z=0))
            self.assertEqual(self.choose(), self.cast)
            self.caster.update(distance_m=9, pos=dict(x=9, y=0, z=0))
            self.assertEqual(self.choose(), self.rule)
        self.assertNotIn("action", decide(self.obs))
        for mode in ("A", "B"):
            self.obs.update(mode=mode, goal=None)
            self.assertEqual(self.choose(), {})

    def test_adapter_uses_only_options_from_host(self):
        abilities = dict(recall=True, cancel=True, gesture_ids=[23, 60], cast=True, set_rule=True)
        field = dict(abilities=abilities, grants=self.obs["actors"], perception="shared",
                     contacts=[], player=self.obs["player"], party=self.obs["party"])
        role = Role((2,))
        for distance, expected in ((2, self.cast), (9, self.rule)):
            self.caster["distance_m"] = distance
            self.caster["pos"]["x"] = distance
            obs = observation(role, field, role.bind(field), [], {}, None)
            proc = subprocess.run([sys.executable, "-B", "-m", "agent.utility_role", "--tactics"],
                                  cwd=Path(__file__).resolve().parents[1], input=json.dumps(obs).encode(),
                                  capture_output=True, check=True, timeout=5)
            self.assertIn(expected, obs["actions"])
            self.assertEqual(json.loads(proc.stdout), expected)
        result = dict(tool="cast", outcomes=[dict(state="completed", code="effect_observed",
                                                  target=self.caster["target"])])
        self.obs["player"]["hp"] = 900
        obs = observation(role, field, role.bind(field), [], {}, result)
        self.assertIn(self.cheer, obs["actions"])
        self.assertEqual(decide(obs, tactics=True), self.cheer)

    def test_unusable_spells_do_not_win_even_if_still_listed(self):
        for reason in ("unsupported", "requirements", "no_catalyst"):
            self.heal["reason"] = reason
            self.assertNotIn("action", self.choose())
        self.heal["reason"] = "ready"
        self.caster["fp"] = self.heal["fp_cost"] - 1
        self.obs["actions"] = [self.cast]
        self.assertNotIn("action", self.choose())
        self.caster["spells"] = []
        self.assertNotIn("action", self.choose())

    def test_empty_fp_can_arm_a_rule_but_never_cast_now(self):
        self.heal["reason"] = "no_fp"
        self.caster["fp"] = 0
        self.assertEqual(self.choose(), self.rule)
        self.obs["actions"] = [self.cast]
        self.assertNotIn("action", self.choose())

    def test_only_named_bound_caster_and_affordable_spell(self):
        another = dict(self.caster, target=dict(slot=1, actor_id="A7"),
                       spells=[dict(self.heal, spell_id=873, fp_cost=5)])
        self.obs["party"].append(another)
        first = dict(self.cast, slots=[1], spell=dict(self.cast["spell"], spell_id=873))
        second = dict(self.cast, slots=[2])
        self.obs["actions"] = [first, second]
        self.assertEqual(self.choose(), second)
        self.obs["actors"].append(another["target"])
        self.assertEqual(self.choose(), first)
        self.obs["actions"] = [self.rule, dict(self.rule, slots=[1, 2])]
        self.assertNotIn("action", self.choose())
        single = dict(self.rule, slots=[2])
        self.obs["actions"].append(single)
        self.assertEqual(self.choose(), single)

    def test_enemy_cast_needs_a_confirmed_contact_in_caster_range(self):
        self.obs["player"]["hp"] = 1000
        self.heal.update(kind="sorcery", spell_id=47)
        self.cast["spell"].update(aim="enemy", enemy_id="E18", spell_id=47)
        self.assertEqual(self.choose(), {})
        enemy = dict(enemy_id="E18", hp=300, source="player_lock", pos=dict(x=-4, y=0, z=0),
                     distance_m=4)
        self.obs["contacts"].append(enemy)
        self.assertEqual(self.choose(), {})  # Six metres from the caster.
        enemy["pos"]["x"] = 4
        self.assertEqual(self.choose(), self.cast)
        self.obs.update(mode="B", goal="protect")
        self.assertEqual(self.choose(), {})
        self.obs.update(mode="C", goal=None, perception="open")
        enemy["source"] = "unconfirmed"
        self.assertEqual(self.choose(), {})

    def test_active_rule_tick_cannot_rearm_or_celebrate(self):
        self.obs["in_progress"] = ["set_rule"]
        self.assertEqual(self.choose(), {})
        self.obs.update(in_progress=[], events=[dict(kind="player_low_hp", subject=None)],
                        result=dict(tool="set_rule", outcomes=[dict(state="running", code="healed")]))
        self.assertEqual(self.choose(), {})

    def test_protective_expression_only_when_safe(self):
        beckon = dict(action="gesture", expression=dict(name="beckon", hold_ms=0))
        self.obs.update(mode="B", goal="protect", actions=[self.cheer, beckon])
        self.caster["distance_m"] = 9
        self.assertEqual(self.choose(), beckon)
        self.caster["action"] = "combat"
        self.assertNotIn("action", self.choose())

    def test_synthetic_player_correction_replay(self):
        # Invented correction: “I was still taking damage. A finished cast
        # doesn't mean it worked.” Simulate the mistaken completion-only
        # decision for comparison. Never pass that decision to the scorer.
        self.obs.update(actions=[self.cheer], can_speak=False)
        self.obs["player"]["hp"] = 900
        for code, activity, hit in (("effect_unknown", "idle", False),
                                    ("effect_observed", "combat", False),
                                    ("effect_observed", "idle", True),
                                    ("effect_observed", "idle", False)):
            with self.subTest(code=code, activity=activity, hit=hit):
                row = dict(target=self.caster["target"], state="completed", code=code)
                self.obs["result"] = dict(tool="cast", outcomes=[row])
                self.obs["events"] = [dict(kind="hit", subject=None)] if hit else []
                self.obs["player"]["action"] = activity
                mistaken = self.cheer if row["state"] == "completed" else {}
                self.assertEqual(mistaken, self.cheer)
                expected = self.cheer if code == "effect_observed" and activity == "idle" and not hit else {}
                self.assertEqual(self.choose(), expected)
        self.obs["result"] = dict(tool="gesture", outcomes=[dict(state="completed", code="animation_finished")])
        self.assertEqual(self.choose(), {})

    def test_no_celebration_after_partial_results_or_recent_damage(self):
        self.obs["player"]["hp"] = 900
        rows = [dict(state="completed", code="target_down", target=self.caster["target"])]
        self.obs.update(actions=[self.cheer], result=dict(tool="focus", outcomes=rows))
        self.assertEqual(self.choose(), self.cheer)
        self.caster.update(damage_age_ms=100, damage=125)
        self.assertEqual(self.choose(), {})
        self.caster["damage_age_ms"] = None
        self.assertEqual(self.choose(), {})
        self.caster["damage_age_ms"] = 7000
        rows.append(dict(state="failed", code="target_lost"))
        self.assertEqual(self.choose(), {})


class SquadExampleTests(unittest.TestCase):
    """Ten copies of a profile with distinct summon instances, in reverse order."""

    def setUp(self):
        self.field = deepcopy(exchanges("recall")[2][1]["data"])
        self.field["abilities"].update(cast=True, set_rule=True, gesture_ids=[60])
        template = self.field["party"][1]
        self.contact = dict(self.field["contacts"][0], enemy_id="E9", source="party_contact")
        self.field.update(contacts=[], grants=[], party=[])
        for i in range(10, 0, -1):
            target = dict(slot=i, actor_id=f"A{i}")
            self.field["grants"].append(target)
            self.field["party"].append(dict(template, target=target, distance_m=2,
                spells=[dict(slot=0, spell_id=71, kind="heal", range_m=4, fp_cost=20, reason="ready")],
                fp=60 if i == 10 else 24))
        self.role = Role("all")

    def observe(self, result=None):
        return observation(self.role, self.field, self.role.bind(self.field), [], {}, result)

    def test_incomplete_or_busy_ally_cannot_silence_another_healer(self):
        for condition in (dict(distance_m=None), dict(order_enemy_id="E9")):
            with self.subTest(condition=condition):
                self.field["contacts"] = [self.contact] if "order_enemy_id" in condition else []
                self.field["party"][-1]["distance_m"] = 2
                self.field["party"][-1].update(condition)
                obs = self.observe()
                choice = decide(obs, tactics=True)
                self.assertIn(choice, obs["actions"])
                self.assertEqual((choice["action"], choice["slots"]), ("cast", [10]))

    def test_busy_caster_excluded_and_exhausted_copy_uses_ready_slot(self):
        self.field["contacts"] = [self.contact]
        self.field["party"][0]["order_enemy_id"] = "E9"
        other = self.field["party"][1]
        other["fp"] = 50
        obs = self.observe()
        self.assertEqual(decide(obs, tactics=True)["slots"], [9])
        self.field["party"][0]["order_enemy_id"] = None
        self.field["abilities"]["cast"] = False
        spells = self.field["party"][0]["spells"]
        spells.insert(0, dict(spells[0], reason="no_fp", slot=1))
        obs = self.observe()
        self.assertEqual(decide(obs, tactics=True)["slots"], [10])

    def test_late_result_cannot_speak_or_cheer_for_a_new_summon(self):
        self.field["player"]["hp"] = 950
        for tool, code in (("move", "arrived"), ("cast", "effect_observed")):
            for target in (dict(slot=10, actor_id="previous"), None):
                with self.subTest(tool=tool, target=target):
                    row = dict(state="completed", code=code)
                    if target:
                        row["target"] = target
                    obs = self.observe(result=dict(tool=tool, outcomes=[row]))
                    self.assertEqual(decide(obs, tactics=True), {})

    def test_partial_roster_or_unresolved_task_does_not_authorize_a_write(self):
        obs = self.observe()
        obs["tasks"] = [dict(tool="set_rule", outcomes=[])]
        self.assertEqual(decide(obs, tactics=True), {})
        obs["tasks"] = []
        obs["party"][0]["target"] = dict(slot=10, actor_id="respawn")
        self.assertEqual(decide(obs, tactics=True), {})

    def test_recall_report_needs_all_ten_arrivals(self):
        rows = [dict(target=t, state="completed", code="arrived") for t in self.role.bind(self.field)]
        full = self.observe(result=dict(tool="move", outcomes=rows))
        self.assertIn("say", decide(full, tactics=True))
        rows.pop()
        self.assertEqual(decide(self.observe(result=dict(tool="move", outcomes=rows)), tactics=True), {})

    def test_missing_distance_is_not_spell_range(self):
        self.role = Role((10,))
        self.field["party"][0]["distance_m"] = None
        obs = self.observe()
        choice = decide(obs, tactics=True)
        self.assertIn(choice, obs["actions"])
        self.assertEqual(choice["action"], "set_rule")
