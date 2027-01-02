"""M2 role tests. Only the 1.1 public battlefield and tool results enter the host."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from agent.__main__ import order, order_file
from agent.host import Host, Stopped
from agent.role import (Role, choices, focus, observation, position,
                        valid_plan, valid_policy)
from agent.stdio import DEFS, validate
from test_role_host import A1, A2, RECALL, Model, Tools, changed, ok
from test_role_stdio import launch


def battlefield():
    f = deepcopy(RECALL[0][1]["data"])
    f["grants"] = [A1, A2]
    f["abilities"].update(focus=True, position=True)
    for member in [f["player"], *f["party"]]:
        member.update(heading_deg=None, stamina=72, max_stamina=100, damage=0,
                      enemy_id=None, attacker_id=None, damage_age_ms=None)
    for actor in f["party"]:
        actor.update(order_enemy_id=None)
    f["player"].update(heading_deg=90, enemy_id="E1", attacker_id="E2", damage=40, damage_age_ms=200)
    f["party"][0].update(enemy_id="E2", order_enemy_id="E1")
    f["contacts"][0].update(boss=None, height_m=-1, bearing_deg=35, engaged_by=[], attacking=None)
    f["contacts"].append(dict(f["contacts"][0], enemy_id="E2", source="party_contact",
                              height_m=None, bearing_deg=-35, attacking=0, engaged_by=[1]))
    return f


def receipt(targets, state, code, revision=1):
    return ok(dict(request_id="placeholder", revision=revision,
                   outcomes=[dict(target=t, state=state, code=code) for t in targets]))


class PublicTools(Tools):
    @property
    def writes(self):
        return [c for c in self.calls if c["tool"] in ("focus", "position", "move", "gesture", "cancel")]

    async def __call__(self, tool, **args):
        call = dict(tool=tool, arguments=args)
        self.calls.append(deepcopy(call))
        if tool == "get_battlefield":
            reply = ok(self.field)
        elif tool == "wait_events":
            reply, self.page = self.page, None
            if reply is None:
                reply = ok(dict(session_id=args["session_id"], world_id=args["world_id"],
                                gap=False, cursor=args["after"], events=[]))
        else:
            reply = self.answers.pop(0) if self.answers else receipt(args["targets"], "accepted", "queued")
            if reply["ok"]:
                reply["data"]["request_id"] = args["request_id"]
        # A standalone R worktree may still carry the 1.0 schema before integration.
        if "focusCall" in DEFS:
            validate(tool + "Call", call)
            validate(tool + "Output", reply)
        return deepcopy(reply)


class Tactics(unittest.IsolatedAsyncioTestCase):
    async def start(self, *answers, role=Role((2,)), field=None, explicit=None, ttl=6000):
        self.tools, self.model = PublicTools(field or battlefield()), Model(*answers)
        self.log = []
        self.host = Host(role, self.tools, self.model, lambda k, v: self.log.append((k, v)),
                         order=explicit, ttl_ms=ttl, clock=lambda: 0)
        self.addAsyncCleanup(self.host.close)
        await self.host.start()
        await asyncio.sleep(0)

    async def tick(self):
        await self.host.step()
        await asyncio.sleep(0)

    async def test_explicit_focus_sources_and_custom_ttl(self):
        for selector, expected in (("E1", "E1"), ("lock", "E1"), ("attacker", "E2"), ("ally1", "E2")):
            await self.start(role=Role((2,), "A"), explicit=order("focus:force:" + selector), ttl=15000)
            write, = self.tools.writes
            self.assertEqual(write["tool"], "focus")
            args = write["arguments"]
            self.assertEqual(set(args), {"context", "request_id", "ttl_ms", "targets", "policy"})
            self.assertEqual(args["targets"], [A2])
            self.assertEqual(args["ttl_ms"], 15000)
            self.assertEqual(args["policy"], focus("force", expected)["policy"])
            self.assertFalse(self.model.inputs)
        for target in ("E9", "ally2"):
            with self.assertRaises(Stopped):
                await self.start(role=Role((2,), "A"), explicit=order("focus:prefer:" + target))
            self.assertFalse(self.tools.writes)

    async def test_contacts_changed_and_no_m1_authority_expansion(self):
        for role, allowed in ((Role((2,), "A"), False), (Role((2,), "B"), False),
                              (Role((2,), "B", "protect"), True), (Role((2,)), True)):
            initial = battlefield()
            initial["contacts"] = []
            initial["abilities"]["position"] = False
            await self.start(focus("force", "E2"), role=role, field=initial)
            self.tools.events("contacts_changed")
            self.tools.field["contacts"] = battlefield()["contacts"]
            await self.tick()
            await self.tick()
            self.assertEqual(len(self.tools.writes), int(allowed))
            if allowed:
                self.assertEqual(self.model.inputs[0]["events"][0]["kind"], "contacts_changed")
                self.assertEqual(self.tools.writes[0]["arguments"]["targets"], [A2])
        self.assertEqual(choices(Role((2,)), RECALL[0][1]["data"], {}),
                         [{"action": "recall"}, {"action": "gesture", "gesture_id": 22},
                          {"action": "gesture", "gesture_id": 60}])

    async def test_peaceful_positioning_needs_no_contact_or_new_message(self):
        f = battlefield()
        f.update(perception="party", contacts=[])
        f["abilities"]["focus"] = False
        await self.start(position("follow", 1, -1), field=f)
        await self.tick()
        self.assertEqual(len(self.model.inputs), 1)
        self.assertEqual(self.model.inputs[0]["events"], [])
        self.assertEqual(self.tools.writes[0]["tool"], "position")
        self.assertEqual(self.tools.writes[0]["arguments"]["targets"], [A2])

    async def test_protect_restrictions_and_changed_threat(self):
        for intent in (focus("force", "E1"), focus("weights"), focus("weights", finish=1),
                       focus("prefer", "E2"), focus("force", "E2", assist=1),
                       position("hold"), position("follow", 4, 0)):
            await self.start(intent, role=Role((2,), "B", "protect"))
            await self.tick()
            self.assertFalse(self.tools.writes)
        for intent in (focus("force", "E2"), position("follow", 0, -2)):
            await self.start(intent, role=Role((2,), "B", "protect"))
            await self.tick()
            self.assertEqual(self.tools.writes[0]["tool"], intent["action"])
        await self.start(focus("force", "E2"), role=Role((2,), "B", "protect"))
        self.tools.field = changed(self.tools.field)
        self.tools.field["player"]["attacker_id"] = None
        self.tools.field["contacts"][1]["attacking"] = 1
        await self.tick()
        self.assertFalse(self.tools.writes)

    async def test_protect_without_threat_offers_no_focus_even_with_player_lock(self):
        field = battlefield()
        field["player"].update(attacker_id=None, damage=0, damage_age_ms=None)
        field["contacts"][1]["attacking"] = 1
        for intent in (focus("weights"), focus("prefer", "E1"), focus("force", "E1"),
                       focus("force", "E2")):
            await self.start(intent, role=Role((2,), "B", "protect"), field=field)
            actions = self.model.inputs[0]["actions"]
            self.assertFalse(any(a["action"] == "focus" for a in actions))
            self.assertIn({"action": "recall"}, actions)
            await self.tick()
            self.assertFalse(self.tools.writes)

    async def test_protect_only_offers_force_for_current_or_recent_player_threat(self):
        role = Role((2,), "B", "protect")
        for attacking, damage, age, allowed in (
                (0, 0, None, True), (None, 40, 5000, True), (None, 40, 5001, False),
                (None, 0, 250, False), (1, 40, None, False)):
            with self.subTest(attacking=attacking, damage=damage, age=age):
                f = battlefield()
                f["contacts"][1]["attacking"] = attacking
                f["player"].update(damage=damage, damage_age_ms=age)
                await self.start(focus("force", "E2"), role=role, field=f)
                actions = self.model.inputs[0]["actions"]
                self.assertEqual([a for a in actions if a["action"] == "focus"],
                                 [focus("force", "E2")] if allowed else [])
                await self.tick()
                self.assertEqual(len(self.tools.writes), int(allowed))
        for forbidden in (focus("weights"), focus("prefer", "E2")):
            self.assertFalse(valid_policy(forbidden["policy"], protect_only=True))

    async def test_protect_expired_evidence_rechecked_before_second_group(self):
        f = battlefield()
        f["contacts"][1]["attacking"] = None
        f["player"]["damage_age_ms"] = 4950
        items = [dict(position("follow", -2, 0), slots=[1]), dict(focus("force", "E2"), slots=[2])]
        await self.start({"orders": items}, role=Role((1, 2), "B", "protect"), field=f)

        async def call(tool, **args):
            reply = await self.tools(tool, **args)
            if tool == "position":
                self.tools.field = changed(self.tools.field)
                self.tools.field["player"]["damage_age_ms"] = 5050
            return reply

        self.host.call = call
        await self.tick()
        self.assertEqual([c["tool"] for c in self.tools.writes], ["position"])
        self.assertIn(("discard", "group unavailable"), self.log)

    async def test_protect_explicit_orders_keep_player_permissions(self):
        field = battlefield()
        field["player"].update(attacker_id=None, damage=0, damage_age_ms=None)
        field["contacts"][1]["attacking"] = None
        for intent in (focus("prefer", "E1"), focus("weights", assist=60), focus("force", "E2")):
            await self.start(role=Role((2,), "B", "protect"), field=field, explicit=intent)
            self.assertFalse(self.model.inputs)
            self.assertEqual(self.tools.writes[0]["arguments"]["policy"], intent["policy"])
            await self.start(intent, role=Role((2,), "C"), field=field)
            await self.tick()
            self.assertEqual(self.tools.writes[0]["arguments"]["policy"], intent["policy"])

    async def test_no_hidden_data_or_unconfirmed_target(self):
        f = battlefield()
        role = Role((2,))
        obs = observation(role, f, [A2], [], {}, None)
        self.assertEqual(obs["player"]["heading_deg"], 90)
        self.assertIsNone(obs["party"][0]["heading_deg"])
        self.assertEqual(obs["party"][0]["order_enemy_id"], "E1")
        self.assertEqual(obs["party"][0]["enemy_id"], "E2")
        self.assertIsNone(obs["contacts"][1]["height_m"])
        f.update(perception="party", contacts=[])
        await self.start(focus("weights"), field=f)
        self.tools.events("contacts_changed")
        await self.tick()
        await self.tick()
        self.assertEqual(len(self.model.inputs), 1)
        self.assertFalse(self.tools.writes)
        self.assertFalse(any(e in json.dumps(self.model.inputs) for e in ("E1", "E2")))
        f = battlefield()
        f["contacts"][1]["source"] = "unconfirmed"
        with self.assertRaises(ValueError):
            await self.start(field=f)
        f["perception"] = "open"
        await self.start(focus("prefer", "E2"), field=f)
        await self.tick()
        self.assertEqual(len(self.tools.writes), 1)

    async def test_check_visible_at_observation_and_submission(self):
        for old, current in ((1, 2), (2, 1)):
            f = battlefield()
            f["contacts"] = f["contacts"][:old]
            await self.start(focus("force", "E2"), field=f)
            self.tools.field = changed(self.tools.field, contacts=battlefield()["contacts"][:current])
            await self.tick()
            self.assertFalse(self.tools.writes)
        await self.start(position("once"))
        self.tools.field = changed(self.tools.field)
        self.tools.field["abilities"]["position"] = False
        await self.tick()
        self.assertFalse(self.tools.writes)

    async def test_split_targets_independent_completion_and_cancel(self):
        items = [dict(focus("force", "E1"), slots=[1]), dict(focus("prefer", "E2"), slots=[2])]
        await self.start({"orders": items}, {"action": "cancel"}, role=Role("all"))
        await self.tick()
        first, second = [c["arguments"] for c in self.tools.writes]
        self.assertNotEqual(first["request_id"], second["request_id"])
        self.assertEqual([first["targets"], second["targets"]], [[A1], [A2]])
        self.assertEqual([first["policy"]["enemy_id"], second["policy"]["enemy_id"]], ["E1", "E2"])
        self.tools.events("result_changed", request_id=first["request_id"])
        self.tools.answers.append(receipt([A1], "completed", "target_down", 3))
        await self.tick()
        self.assertEqual(list(self.host.pending), [second["request_id"]])
        self.tools.events("lock_changed")
        await self.tick()
        await self.tick()
        cancel = self.tools.writes[-1]["arguments"]
        self.assertEqual(cancel["cancel_id"], second["request_id"])
        self.assertEqual(cancel["targets"], [A2])

    async def test_group_rechecks_authority_and_staleness_between_writes(self):
        items = [dict(position("once", 3, 4), slots=[1]), dict(position("hold", -3, -4), slots=[2])]
        for change in ("player", "late", "ok"):
            await self.start({"orders": items}, role=Role((1, 2)))
            async def call(tool, **args):
                reply = await self.tools(tool, **args)
                if tool == "position":
                    self.tools.field = changed(self.tools.field)
                    if change == "player":
                        self.tools.field["control"] = "player"
                    if change == "late":
                        self.tools.field["context"]["sample_ms"] += 2000
                return reply
            self.host.call = call
            await self.tick()
            self.assertEqual(len(self.tools.writes), 2 if change == "ok" else 1)
            for i, write in enumerate(self.tools.writes):
                self.assertEqual(write["arguments"]["context"], battlefield()["context"])
                self.assertEqual(write["arguments"]["plan"], items[i]["plan"])

    async def test_invalid_groups_never_send_first_write(self):
        left = dict(focus("force", "E2"), slots=[2])
        for bad in ([1], [2], ["2"], [True], [], [3], "all"):
            right = dict(position("hold"), slots=bad)
            await self.start(dict(orders=[left, right]))
            await self.tick()
            self.assertFalse(self.tools.writes)
        for extra in ({"targets": [A1]}, {"ttl_ms": 999}, {"context": {}}, {"request_id": "override"}):
            await self.start(left | extra)
            await self.tick()
            self.assertFalse(self.tools.writes)

    async def test_replace_tactic_and_reject_forged_completions(self):
        await self.start(focus("prefer", "E1"), position("follow", -2, 1))
        await self.tick()
        self.tools.events("contacts_changed")
        await self.tick()
        await self.tick()
        self.assertEqual([c["tool"] for c in self.tools.writes], ["focus", "position"])
        self.assertEqual(len(self.host.pending), 2)
        key = self.tools.writes[-1]["arguments"]["request_id"]
        self.tools.events("result_changed", request_id=key)
        self.tools.answers.append(receipt([A2], "completed", "target_down", 2))
        with self.assertRaisesRegex(ValueError, "action mismatch"):
            await self.tick()

    async def test_declined_lost_and_expired_do_not_claim_success(self):
        for outcome in ("target_lost", "unreachable", "no_contact", "deadline", "not_found"):
            await self.start(focus("weights"))
            response = ({"ok": False, "code": outcome} if outcome == "not_found" else
                        receipt([A2], "expired" if outcome == "deadline" else "failed", outcome))
            self.tools.answers.append(response)
            await self.tick()
            self.assertFalse(self.host.pending)
            self.assertFalse(any(k == "say" for k, _ in self.log))

    async def test_repeated_contact_signal_does_not_reset_same_tactic(self):
        await self.start(focus("prefer", "E2"), focus("prefer", "E2"))
        await self.tick()
        self.tools.events("contacts_changed")
        await self.tick()
        await self.tick()
        self.assertEqual(len(self.tools.writes), 1)

    def test_strict_ranges_and_order_file(self):
        p = order("focus:weights:0:20:40:100")["policy"]
        self.assertTrue(valid_policy(dict(p, hold_ms=5000, chase_m=50)))
        for extra in (dict(enemy_id="E1"), dict(assist=0, finish=0, spread=0), dict(assist=True),
                      dict(assist=101), dict(chase_m=51), dict(hold_ms=-1), dict(hold_ms=5001),
                      dict(spread=0.0), dict(debug=True)):
            self.assertFalse(valid_policy(p | extra))
        plan = order("position:hold:-24:18")["plan"]
        self.assertTrue(valid_plan(plan))
        for change in (dict(right_m=19), dict(near_m=5), dict(far_m=1), dict(right_m=False),
                       dict(chase_m=4), dict(forward_m=2.0), dict(mode="hide"), dict(extra=0)):
            self.assertFalse(valid_plan(plan | change))
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "order.json"
            path.write_text(json.dumps({"action": "position", "plan": plan}, indent=2), "utf-8-sig")
            self.assertEqual(order_file(path), {"action": "position", "plan": plan})
            path.write_text('{"action":"focus","action":"position"}', "utf8")
            with self.assertRaises(ValueError):
                order_file(path)

    @unittest.skipUnless("focusCall" in DEFS, "requires B's 1.1 schema")
    def test_m2_real_stdio_and_explicit_group(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "field").write_text(json.dumps(battlefield()), "utf8")
            fake = path / "session.py"
            fake.write_text("""
from pathlib import Path
import json,sys
p = Path(__file__).parent
f = json.loads((p/'field').read_text('utf8'))
for line in sys.stdin:
    call = json.loads(line)
    tool, args = call['tool'], call['arguments']
    if tool == 'get_battlefield':
        reply = f
    elif tool == 'wait_events':
        reply = dict(session_id=args['session_id'],world_id=args['world_id'],cursor=0,events=[],gap=False)
        if (p/'sent').exists():
            f['control'] = 'paused'
        else:
            import time
            time.sleep(.02)
    else:
        with (p/'sent').open('a') as log:
            print(json.dumps(call), file=log)
        code = 'targeting' if tool == 'focus' else 'holding'
        reply = dict(revision=1, request_id=args['request_id'],
                     outcomes=[dict(target=t, state='running',code=code) for t in args['targets']])
    print(json.dumps(dict(ok=True,data=reply)), flush=True)
""", "utf8")
            cmd = path / "cmd.json"
            cmd.write_text(json.dumps([sys.executable, "-B", str(fake)]), "utf8")
            orders = [dict(focus("force", "E2"), slots=[1]), dict(position("hold", 3, -1), slots=[2])]
            plan = path / "order.json"
            plan.write_text(json.dumps({"orders": orders}), "utf8")
            proc = launch("run", "--session", str(cmd), "--mode", "A", "--slots", "1,2",
                          "--order-file", str(plan))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            calls = [json.loads(s) for s in (path / "sent").read_text().splitlines()]
            self.assertEqual([c["tool"] for c in calls], ["focus", "position"])
            for c in calls:
                validate("toolCall", c)
            # The same local scoring adapter must decide from evidence, not the case name.
            f = battlefield()
            for expected in ("focus", "position"):
                if expected == "position":
                    f["player"]["hp"] = 1000
                    f["party"][1].update(distance_m=12, pos=dict(x=12, y=0, z=0))
                    for contact in f["contacts"]:
                        contact.update(distance_m=20, pos=dict(x=20, y=0, z=0))
                (path / "field").write_text(json.dumps(f), "utf8")
                (path / "sent").unlink()
                proc = launch("run", "--session", str(cmd), "--mode", "C", "--slots", "2",
                              "--model", sys.executable, "-B", "-m", "agent.utility_role", "--tactics")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                call = json.loads((path / "sent").read_text())
                self.assertEqual(call["tool"], expected)
                self.assertEqual(call["arguments"]["targets"], [A2])
                if expected == "focus":
                    self.assertEqual(call["arguments"]["policy"]["enemy_id"], "E2")
                else:
                    self.assertEqual(call["arguments"]["plan"]["mode"], "follow")
