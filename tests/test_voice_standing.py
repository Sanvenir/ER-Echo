"""Persistent combat permissions and player-requested aid on synthetic frames."""
from types import SimpleNamespace
import unittest

from agent.role import Role, can_cease, cast, choices, focus, position, rule
from agent.voice_tactics import Tactics, offensive
from test_role_host import A2
from test_role_tactics import receipt
import test_voice_tactical_host as tactical


def field(mode="free", distance=3.4):
    f = tactical.quiet_field()
    f["party"][1].update(combat_order=mode, native_combat=mode == "free",
                         exclusive=True, occupancy="free", distance_m=distance,
                         spells=[dict(slot=0, kind="heal", fp_cost=32, reason="ready",
                                      range_m=3, spell_id=6421)], fp=78)
    return f


class Standing(unittest.TestCase):
    def test_formation_does_not_trigger_self_recall_or_disable_stand_down(self):
        role = Role((2,), "C", tactical=True)
        f = field(distance=21)
        f["abilities"]["formation"] = True
        actor = f["party"][1]
        actor.update(native_combat=False, occupancy="position",
                     formation=dict(forward_m=15, right_m=-5, state="moving"))
        self.assertFalse(self.t.ready(f, [A2], 60000))
        self.assertTrue(can_cease(f, [A2]))
        explicit = choices(role, f, {}, explicit=True)
        self.assertIn(position("disband"), explicit)
        self.assertIn(position("cease"), explicit)
        self.assertIn({"action": "recall"}, explicit)
        self.t.fallback = True
        self.assertNotIn({"action": "recall"}, self.t.options(choices(role, f, {}), f, [A2], 60000))
        actor.update(combat_order="cease")
        self.assertFalse(can_cease(f, [A2]))
        self.assertNotIn(position("formation", -3, 0), choices(role, f, {}, explicit=True))

    def setUp(self):
        self.t = Tactics()
        self.f = field("retreat", 9)
        self.me = self.f["party"][1]
        self.me["rescue_rule"] = rule(6421)["rule"]
        self.f["player"].update(hp=400, max_hp=1000)

    def next(self, now=100, pending=None):
        return self.t.standing(self.f, [A2], pending or {}, now)

    def test_rescue_survives_foreground_and_obeys_cooldown(self):
        self.assertIsNone(self.next(pending={"active": object()}))
        self.assertEqual(self.next(), cast(6421, "player"))
        self.me["distance_m"] = 2
        self.assertIsNone(self.next(5099))
        self.assertEqual(self.next(5100), cast(6421, "player"))
        del self.me["rescue_rule"]
        self.assertIsNone(self.next(70000))

    def test_no_blind_recast_and_follow_after_retreat(self):
        task = SimpleNamespace(tool="cast", tactic=cast(6421, "player"))
        self.t.outcome(task, [{"code": "effect_unknown"}], 0, self.f, [A2])
        self.assertEqual(self.next(8000), {"action": "recall"})
        self.me["distance_m"] = 2
        self.assertIsNone(self.next(90000))
        self.f["player"]["hp"] = 500
        self.assertIsNone(self.next(90001))
        self.f["player"]["hp"] = 399
        self.assertEqual(self.next(90002), cast(6421, "player"))

    def test_no_autonomous_attack_after_old_deadline(self):
        self.f["contacts"][0].update(attacking=2)
        role = Role((2,), "C", tactical=True)
        self.t.stop(0)
        for mode in ("cease", "retreat"):
            self.me["combat_order"] = mode
            items = choices(role, self.f, {})
            self.assertTrue(any(offensive(a) for a in items))
            offered = self.t.options(items, self.f, [A2], 300000)
            self.assertFalse(any(offensive(a) for a in offered))
            self.assertNotIn(cast(6421, "rescue"), offered)
            self.assertNotIn({"action": "recall"}, offered)

    def test_new_heal_range_checks(self):
        role = Role((2,), "C", tactical=True)
        for distance in (3.4, 35, 35.01):
            menu = choices(role, field(distance=distance), {}, explicit=True)
            for aim in ("player", "rescue"):
                self.assertEqual(cast(6421, aim) in menu, distance <= 35)


class VoiceOrders(tactical.VoiceFixture):
    launch = tactical.TacticalHost.launch
    speak = tactical.TacticalHost.speak

    async def test_rule_is_a_preference_and_only_casts_on_fresh_low_hp(self):
        watch = rule(6421)
        watch["rule"]["standing"] = True
        initial = field()
        initial["player"].update(hp=800, max_hp=1000)
        await self.launch(watch, {}, {}, field=initial)
        self.tools.answers.append(receipt([A2], "completed", "rule_enabled"))
        await self.speak("以后我血量低了就自动给我治疗")
        self.assertFalse(self.host.pending)
        self.assertEqual([w["tool"] for w in self.tools.writes], ["set_rule"])
        self.tools.field["party"][1].update(combat_order="retreat", native_combat=False,
                                            rescue_rule=rule(6421)["rule"])
        self.advance(65)
        self.tools.field["player"]["hp"] = 300
        self.tools.answers.append(receipt([A2], "completed", "effect_observed"))
        await self.tick(5)
        self.assertEqual([w["tool"] for w in self.tools.writes], ["set_rule", "cast"])
        self.assertEqual(self.tools.writes[-1]["arguments"]["spell"]["aim"], "player")

    async def test_rule_can_be_disabled_without_the_seal(self):
        f = field()
        f["party"][1].update(spells=[], rescue_rule=rule(6421, 70)["rule"])
        watch = rule(6421, 70)
        watch["rule"]["standing"] = False
        await self.launch(watch, field=f)
        self.tools.answers.append(receipt([A2], "completed", "rule_disabled"))
        await self.speak("把自动救援关掉")
        self.assertFalse(self.host.pending)
        self.assertEqual(self.tools.writes[-1]["arguments"]["rule"], watch["rule"])

    async def test_cease_and_return_can_replace_attack(self):
        await self.launch(focus("force", "E1", chase_m=35), position("retreat"), field=field())
        await self.speak("追上我锁定的这个人")
        await self.speak("二号别打了，回来跟着我")
        self.assertEqual([w["tool"] for w in self.tools.writes], ["focus", "position"])
        self.assertEqual(self.tools.writes[-1]["arguments"]["plan"]["mode"], "retreat")
        self.assertFalse(any(offensive(a) for a in self.inputs[-1]["view"]["actions"]))

    async def test_resume_and_standing_rule_availability(self):
        await self.launch(position("resume"), field=field("cease"))
        self.tools.answers.append(receipt([A2], "completed", "resumed"))
        await self.speak("二号，解除停手，可以自由战斗了")
        self.assertEqual(self.tools.writes[-1]["arguments"]["plan"]["mode"], "resume")
        self.assertFalse(self.host.pending)

    async def test_combined_rescue_is_one_write(self):
        await self.launch(cast(6421, "rescue"), field=field(distance=7))
        await self.speak("别追了，回来给我加血")
        write, = self.tools.writes
        self.assertEqual(write["arguments"]["spell"], cast(6421, "rescue")["spell"])
        self.assertEqual(write["arguments"]["ttl_ms"], 15000)
