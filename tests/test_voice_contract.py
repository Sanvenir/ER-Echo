"""G V0a deterministic protocol checks. Live dispatch belongs to the integration suite."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

import voice_contract as c
from agent.role import Role, expression, focus, observation, position, rule
from agent.stdio import encode
from test_role_reliability import full_party
from test_role_magic import magic


ROOT = Path(__file__).parent / "fixtures" / "voice"
MESSAGES = json.loads((ROOT / "messages.json").read_text("utf8"))


class Contract(unittest.TestCase):
    def setUp(self):
        self.req, self.reply = deepcopy(MESSAGES[3:5])

    def test_roundtrip(self):
        for message in MESSAGES:
            self.assertEqual(c.loads(encode(message)), message)
        for kind in ("abort", "stop", "cancel"):
            self.assertEqual(c.identity(c.event(kind, "x", 1, 2)), ("x", 2, 1))
        self.assertEqual(c.accept(self.req, self.reply, at_ms=180), position("follow", -2, 2))

    def test_bounds(self):
        for change in (dict(turn=True), dict(kind="run"), dict(text="\n"), dict(text=" " * 400),
                       dict(sid=""), dict(epoch=-1), dict(v="1"), dict(secret=True), dict(at_ms=2**53)):
            with self.assertRaises(ValueError):
                c.validate(MESSAGES[2] | change)
        line = encode(self.req)
        for wire in (line[:-1], line + b"\n", line.replace(b'{', b'{"v":"0.1",',1),
                     b"x" * c.LIMIT + line, line.replace(b'12000', b'NaN')):
            with self.assertRaises(ValueError):
                c.loads(wire)

    def test_identity_time(self):
        for change in (dict(sid="other"), dict(epoch=1), dict(turn=2), dict(at_ms=29), dict(at_ms=200)):
            with self.assertRaises(ValueError):
                c.accept(self.req, self.reply | change, at_ms=181)
        with self.assertRaises(ValueError):
            c.accept(self.req, self.reply, at_ms=12030)

    def test_large_view(self):
        self.req["view"]["actions"] *= 600
        line = encode(c.validate(self.req))
        self.assertGreater(len(line), 65537)
        self.assertEqual(c.loads(line), self.req)

    def test_single_actor_rule(self):
        action = rule(123)
        self.req["view"]["actions"] = [action]
        reply = c.respond(self.req, action, at_ms=100)
        self.assertEqual(c.accept(self.req, reply, at_ms=110), action)
        self.req["view"]["slots"] = [1,2]
        with self.assertRaises(ValueError):
            c.accept(self.req, reply, at_ms=110)

    def test_slot_candidates(self):
        for action in (position("follow"), focus("weights"), expression("cheer")):
            offered = action | dict(slots=[1])
            self.req["view"].update(slots=[1,2], actions=[offered])
            self.assertEqual(c.accept(self.req, c.respond(self.req,offered,at_ms=40),at_ms=80), offered)
            for invalid in (action,action | dict(slots=[2]),dict(orders=[action | dict(slots=[2])])):
                with self.assertRaises(ValueError):
                    c.accept(self.req,c.respond(self.req,invalid,at_ms=40),at_ms=80)

    def test_event_and_result(self):
        self.req.update(source="event", text="")
        self.req["view"].update(mode="B", goal="protect")
        for action in (expression("rest"), dict(action="gesture", gesture_id=60),
                       dict(action="gesture", gesture_id=1000)):
            self.req["view"]["actions"] = [action]
            with self.assertRaises(ValueError):
                c.accept(self.req,c.respond(self.req,action,at_ms=50),at_ms=80)
        self.req["view"]["actions"] = []
        for result in ([dict(slot=0,kind="player_low_hp",code="player_low_hp")],
                       [dict(slot=2,kind="cast",code=k) for k in ("effect_observed","no_fp")]):
            self.req["view"]["result"] = result
            with self.assertRaises(ValueError):
                c.validate(self.req)

    def test_scope(self):
        for obj in ({"action":"recall","slots":[1]}, {"action":"recall","raw":0},
                    {"action":"cancel"}, {"action":"cast","spell":{}},
                    position("follow",11,0), position("hold",1,0),
                    {"say":"bad\nline"}, {"orders":[None]}, {"orders":[{"action":"cancel"}]},
                    {"action":"position","plan":True}, {"say":"ok","action":"recall"}):
            with self.assertRaises(ValueError):
                c.accept(self.req, self.reply | dict(intent=obj), at_ms=181)
        for obj in ({},{"say":"在。"},{"action":"recall"}):
            self.assertEqual(c.accept(self.req,c.respond(self.req,obj,at_ms=181),at_ms=181),obj)

    def test_review_and_autonomy(self):
        for source in ("review","event"):
            req = self.req | dict(source=source,text="" if source=="event" else "怎么了")
            with self.assertRaises(ValueError):
                c.validate(req)
            req["view"]["actions"] = []
            with self.assertRaises(ValueError):
                c.accept(req,self.reply,at_ms=200)
            self.assertEqual(c.accept(req,c.respond(req,{},at_ms=40),at_ms=90),{})
            self.setUp()

    def test_privacy(self):
        for change in (dict(request_id="bad"), dict(perception="party", contacts=[{}]),
                       dict(history=[dict(slot=1,kind="move",code="arrived",age_ms=1)]),
                       dict(result=[dict(slot=2,kind="cast",code="arrived")]),
                       dict(actions=[dict(action="recall",token="secret")])):
            with self.assertRaises(ValueError):
                c.validate(self.req | dict(view=self.req["view"] | change))
        for f in (magic(), full_party()):
            r = Role("all")
            o = observation(r, f, r.bind(f), [], {}, None)
            view = c.project(o)
            c.validate(self.req | dict(view=view))
            for key in ("actor_id","request_id","name_of_player","task_id","pos","context"):
                self.assertNotIn('"'+key+'"',json.dumps(view))

    def test_scenarios(self):
        cases = json.loads((ROOT / "scenarios.json").read_text("utf8"))
        self.assertEqual([c["id"] for c in cases], [f"{i:02}" for i in range(1,13)])
        for x in cases:
            self.assertTrue(x["steps"] and x["expect"] and x["forbid"])
            self.assertFalse(set(x["expect"]) & set(x["forbid"]))
            self.assertNotIn(x["name"],json.dumps(self.req,ensure_ascii=False))
