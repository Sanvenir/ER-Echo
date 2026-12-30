"""M4 role regression suite. Public observations and simulated decisions only."""
import asyncio
from copy import deepcopy
import json
import unittest

from agent.host import Host, Stopped
from agent.role import Role, cast, position
from test_role_host import A2, Model, changed
from test_role_magic import A, C, MagicTools, magic
from test_role_tactics import receipt


def full_party():
    """Ten instances of one profile, shuffled so list order cannot identify a slot."""
    f = magic()
    f["player"].update(enemy_id=None, attacker_id=None, damage=0, damage_age_ms=None, hp=210)
    actor = f["party"][1]
    f.update(contacts=[], party=[], grants=[])
    for slot in (8, 10, 9, 5, 1, 4, 2, 3, 7, 6):
        target = dict(slot=slot, actor_id=f"A{slot}")
        row = deepcopy(actor)
        row.update(target=target, name="同一档案", spells=[])
        if slot == 10:
            row.update(distance_m=2, pos=dict(x=2, y=0, z=0), spells=[actor["spells"][0]])
        f["party"].append(row)
        f["grants"].insert(0, target)
    return f


class Reliability(unittest.IsolatedAsyncioTestCase):
    async def start(self, *answers, role=C, tools=None, **kwargs):
        self.now = 0
        self.log = []
        self.model = Model(*answers)
        self.tools = tools or MagicTools(magic())
        self.host = Host(role, self.tools, self.model, lambda k, v: self.log.append((k, v)),
                         clock=lambda: self.now, **kwargs)
        self.addAsyncCleanup(self.host.close)
        await self.host.start()
        await asyncio.sleep(0)

    async def tick(self):
        await self.host.step()
        await asyncio.sleep(0)

    def timings(self, stage):
        return [v for k, v in self.log if k == "timing" and v["stage"] == stage]

    async def test_model_runtime_excludes_later_wait_and_separates_game_clock(self):
        model = asyncio.get_running_loop().create_future()
        await self.start(model, timing=True)
        self.now = .026
        model.set_result(cast(101, "player"))
        await asyncio.sleep(0)
        self.now = .12
        self.tools.field = changed(self.tools.field)
        await self.tick()
        self.assertEqual(self.timings("model"), [
            dict(stage="model", snapshot=9, elapsed_ms=26, status="returned")])
        self.assertEqual(self.timings("snapshot")[-1]["sample_step_ms"], 100)
        write, = self.timings("write")
        self.assertEqual((write["observation_ms"], write["sample_age_ms"]), (120, 100))
        self.now = .75
        self.tools.answers.append(receipt([A2], "completed", "effect_unknown", 2))
        await self.tick()
        self.assertEqual(self.timings("snapshot")[-1]["cached_ms"], 630)
        self.assertEqual(self.timings("poll")[0]["request"], write["request"])
        result = self.timings("receipt")[-1]
        self.assertEqual(result["elapsed_ms"], 630)
        self.assertEqual(result["outcomes"], [dict(slot=2, state="completed", code="effect_unknown")])
        private = ("request_id", "actor_id", "session_id", "controller_id", "name", "persona", "enemy_id")
        self.assertFalse(any(token in json.dumps(v) for k, v in self.log if k == "timing" for token in private))
        self.assertNotIn("timing", self.model.inputs[0])
        await self.start({}, timing=False)
        await self.tick()
        self.assertFalse(any(k == "timing" for k, _ in self.log))

    async def test_expired_adapter_cancelled_and_late_decision_rejected(self):
        for late in (True, False):
            future = asyncio.get_running_loop().create_future()
            await self.start(future, timing=True)
            self.now = 2.01
            if late:
                future.set_result(cast(101, "player"))
                await asyncio.sleep(0)
            await self.tick()
            self.assertFalse(self.tools.writes)
            self.assertIn(("discard", "stale"), self.log)
            timing, = self.timings("model")
            self.assertEqual(timing["status"], "returned" if late else "cancelled")
            self.assertEqual(timing["elapsed_ms"], 2010)

    async def test_ten_identical_names_do_not_expand_permissions(self):
        f = full_party()
        targets = Role("all").bind(f)
        self.assertEqual([t["slot"] for t in targets], list(range(1, 11)))
        selected = dict(cast(101, "player"), slots=[10])
        await self.start(selected, tools=MagicTools(f), role=Role("all"))
        await self.tick()
        write, = self.tools.writes
        self.assertEqual(write["arguments"]["targets"], [dict(slot=10, actor_id="A10")])
        await self.start(selected, tools=MagicTools(f))
        await self.tick()
        self.assertFalse(self.tools.writes)
        self.assertNotIn(selected, self.model.inputs[0]["actions"])
        f["grants"] = [t for t in f["grants"] if t["slot"] != 10]
        self.assertFalse(Role((2, 10)).bind(f))
        f["party"][0]["target"]["actor_id"] = "A10"
        with self.assertRaisesRegex(ValueError, "ambiguous actor"):
            Role("all").bind(f)

    async def test_full_party_polls_do_not_starve_a_new_decision(self):
        tools = MagicTools(full_party())
        orders = [dict(position("hold", 0, slot-5), slots=[slot]) for slot in range(1, 11)]
        await self.start({}, tools=tools, role=Role("all"), order=dict(orders=orders))
        self.assertEqual(len(self.host.pending), 10)
        tools.events("hit")
        for step in range(12):
            self.now += .11
            for req in self.host.pending.values():
                req.poll_at = min(req.poll_at, self.now)
            key = min(self.host.pending, key=lambda k: self.host.pending[k].poll_at)
            tools.answers[:] = [receipt(self.host.pending[key].targets, "running", "holding", 2)]
            await self.tick()
        self.assertEqual(len(self.model.inputs), 1)
        self.assertIn(("decision", "silent"), self.log)
        self.assertEqual(len(self.tools.writes), 10)
        polled = {c["arguments"]["request_id"] for c in tools.calls if c["tool"] == "get_actor"}
        self.assertEqual(polled, set(self.host.pending))

    async def test_unknown_cast_lookup_does_not_unlock_a_second_cast(self):
        for reason in ("not_found", "unavailable"):
            tools = MagicTools(magic())
            tools.answers.append(dict(ok=False, code="unknown_result"))
            await self.start(cast(101, "player"), tools=tools, order=cast(101, "player"))
            key, = self.host.pending
            self.now = .51
            tools.answers.append(dict(ok=False, code=reason))
            tools.events("hit")
            await self.tick()
            await self.tick()
            await self.tick()
            self.assertEqual(len(tools.writes), 1)
            self.assertIn(key, self.host.pending)
            self.assertNotIn(cast(101, "player"), self.model.inputs[0]["actions"])
            self.now = 1.1
            tools.answers.append(receipt([A2], "completed", "effect_unknown", 3))
            await self.tick()
            self.assertFalse(self.host.pending)
            self.assertEqual([c["arguments"]["request_id"] for c in tools.calls if c["tool"] == "get_actor"],
                             [key, key])

    async def test_unconfirmed_past_deadline_stops_without_resending(self):
        await self.start(role=A, order=cast(101, "player"), ttl_ms=100)
        self.now = 2.2
        self.tools.answers.append(dict(ok=False, code="unknown_result"))
        with self.assertRaisesRegex(Stopped, "unknown_result"):
            await self.tick()
        self.assertEqual(len(self.tools.writes), 1)

    async def test_first_cached_ready_view_needs_fresh_grants(self):
        class Attach(MagicTools):
            async def __call__(self, tool, **args):
                out = await super().__call__(tool, **args)
                if len(self.calls) == 1:
                    out["data"]["grants"] = []
                    self.field = changed(self.field)
                return out
        for role in (A, C):
            command = cast(101, "player")
            await self.start(command, tools=Attach(magic()), role=role, order=command if role == A else None)
            if role == C:
                await self.tick()
            write, = self.tools.writes
            self.assertEqual(write["arguments"]["context"]["snapshot_seq"], 10)
            self.assertEqual(write["arguments"]["targets"], [A2])

    async def test_newly_bound_role_considers_current_state_once(self):
        f = magic()
        f.update(grants=[], party=[])
        await self.start({}, tools=MagicTools(f))
        self.assertFalse(self.model.inputs)
        self.tools.field = changed(magic())
        await self.tick()
        await self.tick()
        await self.tick()
        self.assertEqual(len(self.model.inputs), 1)
        self.assertEqual(self.model.inputs[0]["events"], [])

    async def test_late_receipt_hidden_after_control_or_actor_change(self):
        for replace in ("control", "actor", "world", "grant"):
            await self.start({}, order=cast(101, "player"))
            key, = self.host.pending
            f = self.tools.field = changed(self.tools.field)
            if replace == "control":
                f["context"]["control_seq"] += 1
            elif replace == "actor":
                f["party"][1]["target"] = dict(slot=2, actor_id="A22")
                f["grants"][1] = f["party"][1]["target"]
            elif replace == "grant":
                f["grants"] = []
            else:
                f["context"]["world_id"] = "W2"
            await self.tick()
            if key in self.host.pending:
                self.tools.answers.append(receipt([A2], "completed", "effect_observed", 2))
                await self.tick()
            if replace == "grant":
                self.tools.field = changed(self.tools.field, grants=[A2])
                await self.tick()
            self.tools.events("hit")
            self.tools.entries = [dict(sample_ms=self.tools.field["context"]["sample_ms"], slot=2,
                                       kind="cast", code="effect_observed", request_id=key)]
            await self.host.review()
            self.assertIn("原因未知", self.log[-1][1][0])
            await self.tick()
            self.assertEqual(self.model.inputs[0]["history"], [])
            self.assertIsNone(self.model.inputs[0]["result"])
            self.assertFalse(self.model.inputs[0]["tasks"])
            self.assertEqual(len(self.tools.writes), 1)
