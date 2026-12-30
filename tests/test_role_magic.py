"""M3. Synthetic public tool replies only, including local rule progression."""
import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from agent.__main__ import order
from agent.host import Host, Stopped
from agent.role import Role, cast, choices, expression, rule
from agent.stdio import DEFS, validate
from test_role_history import record
from test_role_host import A1, A2, Model, Tools, changed, ok
from test_role_stdio import launch
from test_role_tactics import battlefield, receipt


A = Role((2,), "A")
B = Role((2,), "B", "protect")
C = Role((2,))


def magic():
    f = battlefield()
    f["abilities"].update(cast=True, set_rule=True, gesture_ids=[20, 22, 23, 60, 92])
    f["party"][0]["spells"] = []
    f["party"][1]["spells"] = [
        dict(slot=i, kind=kind, fp_cost=20, range_m=6, reason="ready", spell_id=101+i)
        for i, kind in enumerate(("heal", "buff", "sorcery", "incantation"))]
    return f


class MagicTools(Tools):
    def __init__(self, field):
        super().__init__(field)
        self.entries = []
        self.during_history = None

    @property
    def writes(self):
        return [c for c in self.calls if c["tool"] not in
                ("get_battlefield", "wait_events", "get_actor", "get_history")]

    async def __call__(self, tool, **args):
        call = dict(tool=tool, arguments=args)
        self.calls.append(deepcopy(call))
        if tool == "get_battlefield":
            reply = ok(self.field)
        elif tool == "get_history":
            reply = ok(dict(entries=self.entries))
            if self.during_history:
                self.during_history(self.field)
                self.during_history = None
        elif tool == "wait_events":
            reply, self.page = self.page, None
            if reply is None:
                reply = ok(dict(session_id=args["session_id"], world_id=args["world_id"],
                                gap=False, cursor=args["after"], events=[]))
        else:
            reply = self.answers.pop(0) if self.answers else receipt(args["targets"], "accepted", "queued")
            if reply["ok"]:
                reply["data"]["request_id"] = args["request_id"]
        if "castCall" in DEFS:
            validate(tool + "Call", call)
            validate(tool + "Output", reply)
        return deepcopy(reply)


class Magic(unittest.IsolatedAsyncioTestCase):
    async def start(self, *answers, role=C, field=None, explicit=None, tools=None, **kwargs):
        self.tools = tools or MagicTools(field or magic())
        self.model, self.now, self.log = Model(*answers), 0, []
        self.host = Host(role, self.tools, self.model, lambda k, v: self.log.append((k, v)),
                         order=explicit, clock=lambda: self.now, **kwargs)
        self.addAsyncCleanup(self.host.close)
        await self.host.start()
        await asyncio.sleep(0)

    async def tick(self):
        await self.host.step()
        await asyncio.sleep(0)

    async def test_explicit_spells_are_bound_and_enemy_aliases_frozen(self):
        for text, expected in (("101:player", cast(101, "player")), ("101:self", cast(101, "self")),
                               ("102:self", cast(102, "self")), ("103:enemy:lock", cast(103, "enemy", "E1")),
                               ("104:enemy:ally1", cast(104, "enemy", "E2")),
                               ("104:enemy:attacker", cast(104, "enemy", "E2"))):
            await self.start(role=A, explicit=order("cast:" + text))
            write, = self.tools.writes
            args = write["arguments"]
            self.assertEqual(write["tool"], "cast")
            self.assertEqual(set(args), {"request_id", "context", "targets", "ttl_ms", "spell"})
            self.assertEqual(args["spell"], expected["spell"])
            self.assertEqual(args["targets"], [A2])
            self.assertFalse(self.model.inputs)

    async def test_unusable_duplicate_never_hides_a_valid_slot(self):
        f = magic()
        spells = f["party"][1]["spells"]
        spells.insert(0, dict(spells[0], slot=7, kind="unsupported", reason="unsupported"))
        await self.start(role=A, field=f, explicit=cast(101, "player"))
        self.assertEqual(len(self.tools.writes), 1)
        self.assertEqual(choices(C, f, {}).count(cast(101, "player")), 1)
        spells[1]["reason"] = "no_fp"
        self.assertNotIn(cast(101, "player"), choices(C, f, {}))
        self.assertIn(rule(101), choices(C, f, {}))
        with self.assertRaisesRegex(Stopped, "not_found"):
            await self.start(role=A, field=f, explicit=order("cast:103:enemy:ally2"))

    async def test_explicit_rejections_before_writing(self):
        for code in ("no_fp", "no_catalyst", "requirements", "unsupported"):
            f = magic()
            f["party"][1]["spells"][0]["reason"] = code
            for action in [cast(101, "player")] + ([] if code == "no_fp" else [rule(101)]):
                with self.assertRaisesRegex(Stopped, code):
                    await self.start(role=A, field=f, explicit=action)
                self.assertFalse(self.tools.writes)
        for action, error in ((cast(30, "self"), "not_equipped"), (cast(102, "player"), "wrong_target"),
                              (cast(103, "self"), "wrong_target"), (rule(104), "wrong_target"),
                              (cast(103, "enemy", "E8"), "not_found"),
                              (dict(cast(101, "self"), slots=[1]), "not_granted")):
            with self.assertRaisesRegex(Stopped, error):
                await self.start(role=A, explicit=action)
            self.assertFalse(self.tools.writes)
        f = magic()
        f["party"][1].update(distance_m=7, pos=dict(x=-7, y=0, z=0))
        for action in (cast(101, "player"), cast(103, "enemy", "E1")):
            with self.assertRaisesRegex(Stopped, "out_of_range"):
                await self.start(role=A, field=f, explicit=action)

    async def test_aim_or_equipment_lost_while_thinking(self):
        for change in ("fp", "spells", "contacts", "cast", "dead", "distance"):
            await self.start(cast(103, "enemy", "E1"))
            f = self.tools.field = changed(self.tools.field)
            actor = f["party"][1]
            if change == "fp":
                actor["fp"] = 1
            elif change == "spells":
                actor["spells"].pop(2)
            elif change == "contacts":
                f["contacts"].pop(0)
            elif change == "cast":
                f["abilities"]["cast"] = False
            elif change == "dead":
                f["contacts"][0]["hp"] = 0
            else:
                actor["pos"]["x"] = -2
            await self.tick()
            self.assertFalse(self.tools.writes, change)
            self.assertIn(("decision", "invalid"), self.log)

    async def test_rule_bounds_and_restricted_owners(self):
        for bad in ("set_rule:101:9:5000", "rule:101:91:5000", "rule:101:40:999",
                    "rule:101:40:30001", "cast:0:self", "cast:2147483648:self", "cast:103:enemy:T2",
                    "expression:rest:499", "expression:calm:10001", "expression:happy:500"):
            with self.assertRaises(argparse.ArgumentTypeError):
                order(bad)
        for ttl in (999, 120001, True):
            with self.assertRaises(ValueError):
                await self.start(role=A, explicit=rule(101), ttl_ms=ttl)
        f = magic()
        f["party"][0]["spells"] = deepcopy(f["party"][1]["spells"])
        with self.assertRaisesRegex(Stopped, "invalid"):
            await self.start(role=Role((1, 2), "A"), field=f, explicit=rule(101))
        self.assertFalse(self.tools.writes)
        orders = [dict(cast(102, "self"), slots=[1]), dict(rule(101, 90, 30000), slots=[2])]
        await self.start(role=Role((1, 2), "A"), field=f, explicit=dict(orders=orders),
                         ttl_ms=1100, rule_ttl_ms=120000)
        self.assertEqual([(c["tool"], c["arguments"]["targets"], c["arguments"]["ttl_ms"])
                          for c in self.tools.writes], [("cast", [A1], 1100), ("set_rule", [A2], 120000)])

    async def test_only_own_magic_and_protection_scope(self):
        f = magic()
        f["party"][0]["spells"] = [dict(f["party"][1]["spells"][0], spell_id=510)]
        for mode in (Role((2,), "B"), A):
            await self.start(role=mode, field=f)
            self.assertFalse(self.model.inputs)
        for action in (cast(101, "self"), cast(102, "self"), cast(104, "enemy", "E2"),
                       expression("happy"), rule(510), dict(rule(101), slots=[1])):
            await self.start(action, role=B, field=f)
            await self.tick()
            self.assertFalse(self.tools.writes, action)
        await self.start(role=B, field=f, explicit=cast(104, "enemy", "E1"))
        self.assertEqual(self.tools.writes[0]["tool"], "cast")
        for mode, action in ((B, cast(101, "player")), (B, rule(101, 10, 1000)), (B, expression("beckon")),
                             (C, cast(103, "enemy", "E1")), (C, rule(101)), (C, expression("calm", 500))):
            await self.start(action, role=mode, field=f)
            await self.tick()
            write, = self.tools.writes
            self.assertEqual(write["tool"], action["action"])
            self.assertEqual(write["arguments"]["targets"], [A2])

    async def test_waiting_fp_rule_progresses_during_delayed_decision(self):
        # The fake game reports transitions without a single further model
        # decision. The host must neither trigger the heal nor resend the rule.
        tools = MagicTools(magic())
        tools.field["party"][1].update(fp=0, distance_m=9)
        tools.field["party"][1]["spells"][0]["reason"] = "no_fp"
        tools.answers.append(receipt([A2], "running", "armed"))
        slow = asyncio.get_running_loop().create_future()
        await self.start(slow, tools=tools, role=B, explicit=order("set_rule:101:40:5000"), ttl_ms=90000)
        key, = self.host.pending
        self.assertEqual(tools.writes[0]["arguments"]["ttl_ms"], 90000)
        tools.field["player"]["hp"] = 300
        tools.events("player_low_hp")
        await self.tick()
        obs, = self.model.inputs
        self.assertEqual(obs["tasks"][0]["outcomes"][0]["code"], "armed")
        self.assertNotIn(key, json.dumps(obs))
        self.assertEqual(obs["actions"], [{"action": "cancel"}])
        for i, code in enumerate(("returning", "waiting_fp", "preparing", "casting", "healed",
                                  "cooldown", "armed"), 2):
            if code == "waiting_fp":
                tools.field["party"][1]["distance_m"] = 2
            if code == "preparing":
                tools.field["party"][1]["fp"] = 36
                tools.field["party"][1]["spells"][0]["reason"] = "ready"
            if code == "armed":
                tools.field["player"]["hp"] = 520
                self.now = 6
            tools.events("result_changed", request_id=key)
            tools.answers.append(receipt([A2], "running", code, i))
            await self.tick()
            if code == "armed":
                await self.tick()
            else:
                self.assertFalse(slow.done())
            self.assertEqual(self.host.pending[key].receipt["outcomes"][0]["code"], code)
        self.assertTrue(slow.cancelled())
        self.assertEqual(len(tools.writes), 1)
        self.assertEqual([c["arguments"]["request_id"] for c in tools.calls if c["tool"] == "get_actor"],
                         [key] * 7)
        tools.events("player_order")
        await self.tick()
        self.assertFalse(self.host.pending)
        self.assertEqual(len(tools.writes), 1)

    async def test_expired_model_does_not_cancel_rule_or_block_receipt_polls(self):
        tools = MagicTools(magic())
        tools.answers.append(receipt([A2], "running", "armed"))
        slow = asyncio.get_running_loop().create_future()
        await self.start(slow, tools=tools, role=C, explicit=rule(101))
        key, = self.host.pending
        tools.field["player"]["hp"] = 270
        tools.events("player_low_hp")
        await self.tick()
        # The model finishes too late, even though it returns a legal cancel.
        slow.set_result({"action": "cancel"})
        await asyncio.sleep(0)
        self.now = 2
        await self.tick()
        self.assertIn(("discard", "stale"), self.log)
        for revision, code in enumerate(("returning", "waiting_fp", "casting", "healed"), 2):
            self.now += .6
            tools.field = changed(tools.field)
            tools.answers.append(receipt([A2], "running", code, revision))
            await self.tick()
            self.assertEqual(self.host.pending[key].receipt["outcomes"][0]["code"], code)
        self.assertEqual([w["tool"] for w in tools.writes], ["set_rule"])
        self.assertEqual(len(self.model.inputs), 1)

    async def test_named_expression_and_legacy_gesture(self):
        for name, number in (("rest", 92), ("calm", 92), ("point", 20), ("beckon", 23),
                             ("point_down", 22), ("cheer", 60), ("happy", 60)):
            f = magic()
            f["abilities"]["gesture_ids"] = [number]
            for hold in ((0, 500, 10000) if number == 92 else (0,)):
                await self.start(role=A, field=f, explicit=order(f"expression:{name}:{hold}"))
                write, = self.tools.writes
                self.assertEqual(write["tool"], "gesture")
                self.assertEqual(write["arguments"]["expression"], expression(name, hold)["expression"])
                self.assertNotIn("gesture_id", write["arguments"])
        f = magic()
        f["abilities"]["gesture_ids"] = [90]
        self.assertFalse(any("expression" in a for a in choices(C, f, {})))
        await self.start(role=A, explicit=order("gesture:60"))
        self.assertEqual(self.tools.writes[0]["arguments"]["gesture_id"], 60)
        self.assertNotIn("expression", self.tools.writes[0]["arguments"])

    async def test_no_late_expression_after_hit_or_combat(self):
        for action in (expression("cheer"), order("gesture:60")):
            for interrupt in ("hit", "combat"):
                slow = asyncio.get_running_loop().create_future()
                await self.start(slow)
                if interrupt == "hit":
                    self.tools.events("hit")
                else:
                    self.tools.field = changed(self.tools.field)
                    self.tools.field["party"][1]["action"] = "combat"
                await self.tick()
                self.tools.field = changed(self.tools.field)
                self.tools.field["party"][1]["action"] = "idle"
                slow.set_result(action)
                await asyncio.sleep(0)
                await self.tick()
                self.assertFalse(self.tools.writes)

    async def test_outcomes_need_matching_evidence(self):
        for state, code in (("completed", "effect_unknown"), ("completed", "effect_observed"),
                            ("failed", "interrupted"), ("failed", "no_fp")):
            tools = MagicTools(magic())
            tools.answers.append(receipt([A2], state, code))
            await self.start(expression("happy"), tools=tools, explicit=cast(101, "player"))
            await self.tick()
            obs, = self.model.inputs
            self.assertEqual(obs["result"]["outcomes"][0]["code"], code)
            self.assertEqual(expression("happy") in obs["actions"], code == "effect_observed")
            await self.tick()
            self.assertEqual(len(tools.writes), 2 if code == "effect_observed" else 1)
        for state, code in (("running", "healed"), ("running", "waiting_fp"), ("completed", "arrived")):
            tools = MagicTools(magic())
            tools.answers.append(receipt([A2], state, code))
            with self.assertRaisesRegex(ValueError, "action mismatch"):
                await self.start(tools=tools, explicit=cast(101, "player"))

    async def test_player_can_review_owner_receipts_without_model_or_action(self):
        tools = MagicTools(magic())
        tools.entries = [record("set_rule", "returning", sample=9200),
                         record("set_rule", "waiting_fp", sample=9800)]
        await self.start(role=A, tools=tools, history_limit=0)
        await self.host.review()
        self.assertEqual(self.log[-1][0], "history")
        report = "".join(self.log[-1][1])
        self.assertIn("回护", report)
        self.assertIn("等待恢复", report)
        self.assertNotIn("private_request", report)
        self.assertFalse(self.model.inputs)
        self.assertFalse(tools.writes)

    async def test_project_history_and_opt_out(self):
        tools = MagicTools(magic())
        tools.entries = [
            record("player_low_hp", "player_low_hp", slot=0, sample=9400, key=None),
            record("set_rule", "waiting_fp", sample=9500),
            record("move", "arrived", slot=1, sample=9700),
            record("cast", "effect_observed", sample=10000),
        ]
        await self.start({}, tools=tools, history_limit=4)
        obs, = self.model.inputs
        self.assertEqual(obs["history"], [
            dict(slot=0, kind="player_low_hp", code="player_low_hp", age_ms=100),
            dict(slot=2, kind="set_rule", code="waiting_fp", age_ms=0)])
        self.assertNotIn("private_request", json.dumps(obs))
        self.assertEqual(tools.calls[1], dict(tool="get_history", arguments=dict(limit=4)))
        await self.start({}, history_limit=0)
        self.assertFalse(any(c["tool"] == "get_history" for c in self.tools.calls))
        self.assertEqual(self.model.inputs[0]["history"], [])

    async def test_party_history_drops_contact_and_lock_hints(self):
        f = magic()
        f.update(perception="party", contacts=[])
        tools = MagicTools(f)
        tools.entries = [record(k, k, slot=0, sample=9300, key=None)
                         for k in ("contacts_changed", "lock_changed", "player_low_hp")]
        await self.start({}, tools=tools)
        obs, = self.model.inputs
        self.assertEqual([r["kind"] for r in obs["history"]], ["player_low_hp"])
        self.assertFalse(any(a.get("spell", {}).get("aim") == "enemy" for a in obs["actions"]))
        self.assertNotIn("E1", json.dumps(obs))
        self.assertNotIn("E2", json.dumps(obs))

    async def test_history_read_interrupted_by_boundary(self):
        def replace(field):
            actor = dict(slot=2, actor_id="A3")
            field["party"][1]["target"] = actor
            field["grants"][1] = actor

        for mutate in (replace, lambda f: f["context"].update(world_id="W2"),
                       lambda f: f["context"].update(control_seq=5),
                       lambda f: f.update(perception="party", contacts=[])):
            def boundary(field):
                field.update(changed(field))
                mutate(field)
            tools = MagicTools(magic())
            tools.entries = [record("cast", "no_fp", sample=9800)]
            tools.during_history = boundary
            await self.start({}, tools=tools)
            self.assertFalse(self.model.inputs)
            tools.events("hit")
            tools.entries.append(record("cast", "interrupted", sample=10100))
            await self.tick()
            self.assertEqual(self.model.inputs[0]["history"],
                             [dict(slot=2, kind="cast", code="interrupted", age_ms=0)])
            self.assertFalse(tools.writes)


@unittest.skipUnless("castCall" in DEFS, "requires B's 1.2 schema")
class MagicPipes(unittest.TestCase):
    def test_real_role_and_scorer_against_fake_session(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            f = magic()
            f["player"]["hp"] = 220
            f["contacts"] = []
            (path / "field").write_text(json.dumps(f), "utf8")
            fake = path / "session.py"
            fake.write_text("""
import json,sys,time
from pathlib import Path
p = Path(__file__).parent
f = json.loads((p / "field").read_text("utf8"))
sent = False
for line in sys.stdin:
    c = json.loads(line)
    tool, args = c["tool"], c["arguments"]
    with (p / "log").open("a") as out:
        print(json.dumps(c), file=out)
    if tool == "get_battlefield":
        reply = f
    elif tool == "get_history":
        reply = dict(entries=[dict(sample_ms=9500, slot=2, kind="set_rule", code="waiting_fp",
                                   request_id="private_request")])
    elif tool == "wait_events":
        time.sleep(.02)
        reply = dict(session_id=args["session_id"],world_id=args["world_id"],cursor=0,events=[],gap=False)
        if sent:
            f["control"] = "paused"
    else:
        sent = True
        code = {"cast":"preparing", "gesture":"holding", "set_rule":"waiting_fp"}[tool]
        reply = dict(request_id=args["request_id"],revision=1,
                     outcomes=[dict(target=t,state="running",code=code) for t in args["targets"]])
    print(json.dumps(dict(ok=True,data=reply)),flush=True)
""", "utf8")
            command = path / "cmd.json"
            command.write_text(json.dumps([sys.executable, "-B", str(fake)]), "utf8")
            for args, expected in ((["A", "--order", "expression:rest:2000"], "gesture"),
                                   (["A", "--order", "set_rule:101:40:5000"], "set_rule"),
                                   (["C", "--model", sys.executable, "-B", "-m",
                                     "agent.utility_role", "--tactics"], "cast")):
                log = path / "log"
                log.write_text("", "utf8")
                proc = launch("run", "--session", str(command), "--slots", "2", "--mode", *args)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                calls = [json.loads(line) for line in log.read_text("utf8").splitlines()]
                self.assertEqual(any(c["tool"] == "get_history" for c in calls), args[0] == "C")
                write, = [c for c in calls if "targets" in c["arguments"]]
                self.assertEqual(write["tool"], expected)
                self.assertEqual(write["arguments"]["targets"], [A2])
                validate("toolCall", write)
            proc = subprocess.run(
                [sys.executable, "-B", "-m", "agent", "run", "--session", str(command), "--slots", "2",
                 "--mode", "A", "--order", "set_rule:101:40:5000", "--review-stdin"],
                cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=8,
                encoding="utf8", input="history\n")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("等待恢复", proc.stderr)
            self.assertNotIn("private_request", proc.stderr)
            self.assertEqual(proc.stderr.count("submit "), 1)
            self.assertEqual(proc.stdout, "")
