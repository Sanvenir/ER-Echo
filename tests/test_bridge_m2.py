"""Agent 1.1 schema, TCP game link, CLI and MCP. No live game or installed endpoint."""
import asyncio
from copy import deepcopy
import json
import unittest

from agent_contract_check import validate
from bridge.agent_contract import DEFS, LIMIT, error, line, success, valid, valid_call
from bridge.agent_mcp import tools
from test_bridge_m2_state import focus, position, result, snapshot
from test_bridge_traces import DATA, DLL, FIELD, HELLO, ROOT, host, running, until


EXAMPLE = json.loads((ROOT / "tests/fixtures/agent/m2.snapshot.json").read_text("utf-8"))


def check(name, value):
    validate({"$defs": DEFS, "$ref": f"#/$defs/{name}"}, value)


class Schema11(unittest.TestCase):
    def test_strict_frames_and_tool_schemas(self):
        for example in (EXAMPLE, snapshot(), DATA["frames"]["low"]):
            check("fromGame", example)
            self.assertTrue(valid("fromGame", example))
        self.assertFalse(valid("player", EXAMPLE["frame"]["player"]))  # private ref
        for key, invalid in (
            ("abilities", {"position": 1}), ("player", {"damage": None}),
            ("player", {"stamina": -1}), ("party", {"debug": "internal"}),
            ("party", {"damage_age_ms": -1}), ("candidates", {"attacking": 11}),
            ("candidates", {"engaged_by": [2, 2]}), ("candidates", {"engaged_by": [0]}),
            ("candidates", {"bearing_deg": -180.1}), ("candidates", {"boss": 0}),
        ):
            msg = deepcopy(EXAMPLE)
            obj = msg["frame"][key]
            (obj[0] if isinstance(obj, list) else obj).update(invalid)
            self.assertFalse(valid("fromGame", msg), (key, invalid))
            with self.assertRaises(ValueError):
                check("fromGame", msg)
        mixed = deepcopy(EXAMPLE)
        mixed["frame"]["player"] = DATA["frames"]["low"]["frame"]["player"]
        self.assertFalse(valid("fromGame", mixed))
        for name, schema in ((t["name"], t) for t in tools()):
            if name in ("focus", "position"):
                call = (focus if name == "focus" else position)(snapshot()["frame"])
                validate(schema["inputSchema"], call["arguments"])
                validate(schema["outputSchema"], error("not_found"))
                self.assertNotIn("wire", json.dumps(schema))
        self.assertLess(len(line(dict(jsonrpc="2.0", id=1, result=dict(tools=list(tools()))))), LIMIT)

    def test_policy_discriminants_and_integer_boundaries(self):
        base = focus(snapshot()["frame"])
        def policy(**values):
            call = deepcopy(base)
            call["arguments"]["policy"].update(values)
            return call
        for mode in ("force", "prefer"):
            self.assertTrue(valid_call(policy(mode=mode, hold_ms=5000, chase_m=50)))
            self.assertFalse(valid_call(policy(mode=mode, enemy_id=None)))
        for bad in (dict(protect=101), dict(assist=-1), dict(finish=True), dict(spread=0.0),
                    dict(mode="weights"), dict(hold_ms=5001), dict(chase_m=2), dict(chase_m=51),
                    dict(enemy_id="T7"), dict(enemy_id="E0"), dict(enemy_id="E01"),
                    dict(enemy_id="E1\n"), dict(hold_ms=-1), dict(mode="nearest")):
            self.assertFalse(valid_call(policy(**bad)), bad)
        weights = dict(mode="weights", enemy_id=None, protect=0, assist=0, finish=0, spread=0)
        self.assertFalse(valid_call(policy(**weights)))
        for key in ("protect", "assist", "finish", "spread"):
            call = policy(**dict(weights, **{key: 100}))
            check("focusCall", call)
            self.assertTrue(valid_call(call))
        self.assertTrue(valid_call(policy(protect=0, assist=0, finish=0, spread=0, hold_ms=0, chase_m=3)))

    def test_position_semantics(self):
        call = position(snapshot()["frame"])
        plan = call["arguments"]["plan"]
        plan.update(mode="cease", forward_m=0, right_m=0)
        check("positionCall", call)
        self.assertTrue(valid_call(call))
        for x, y in ((1, 0), (0, -1), (False, 0)):
            plan.update(forward_m=x, right_m=y)
            self.assertFalse(valid_call(call))
        for mode in ("once", "hold", "follow", "formation"):
            call = position(snapshot()["frame"])
            plan = call["arguments"]["plan"]
            plan.update(mode=mode, forward_m=-18, right_m=24, near_m=6, far_m=12, chase_m=12)
            self.assertTrue(valid_call(call))
            check("positionCall", call)
            for bad in (dict(right_m=25), dict(forward_m=-31), dict(right_m=1.0),
                        dict(near_m=0), dict(far_m=6), dict(chase_m=11), dict(mode="walk"),
                        dict(near_m=7), dict(far_m=13), dict(chase_m=51), dict(debug=True)):
                broken = deepcopy(call)
                broken["arguments"]["plan"].update(bad)
                self.assertFalse(valid_call(broken), bad)

    def test_revision_codes(self):
        for state, codes in (("running", ("targeting", "tracking", "holding", "following", "moving")),
                             ("completed", ("arrived", "target_down", "formation_set", "formation_cleared")),
                             ("expired", ("deadline",)),
                             ("failed", ("target_lost", "unreachable", "no_contact",
                                         "target_too_far", "pursuer_too_far", "position_too_far",
                                         "position_changed", "height_gap", "no_progress"))):
            for code in codes:
                row = dict(target=EXAMPLE["frame"]["grants"][0], state=state, code=code)
                check("outcome", row)
                self.assertTrue(valid("outcome", row))
                self.assertFalse(valid("outcome", dict(row, state="accepted")))


class TacticalProcesses(unittest.IsolatedAsyncioTestCase):
    async def exchange(self, dll, state, client, call, reply, ref=None):
        expected = deepcopy(call)
        if ref:
            expected["arguments"]["policy"]["enemy_id"] = ref
        pending = asyncio.create_task(client.call(call))
        sent = await asyncio.wait_for(dll.business.get(), 2)
        self.assertEqual(sent, dict(v=2, type="command", call=expected))
        check("fromBridge", sent)
        if ref:
            self.assertFalse(valid_call(sent["call"]))
        await state.send(dll, reply)
        self.assertEqual(await pending, success(reply["receipt"]))

    async def exercise(self, mode):
        async with running(mode) as (server, folder), host(folder, mode) as client:
            state = server.bridge
            await until(lambda: state.owner is not None)
            dll = DLL()
            self.addAsyncCleanup(dll.close)
            await dll.connect(server.game_port, contract="1.1", split=True)
            await state.send(dll, EXAMPLE)
            field = await client.call(FIELD)
            check("get_battlefieldOutput", field)
            self.assertNotIn("T7", json.dumps(field))
            data = field["data"]
            self.assertEqual(data["player"]["attacker_id"], "E1")
            self.assertEqual(data["contacts"][0]["engaged_by"], [2])
            self.assertEqual(data["contacts"][0]["attacking"], 0)
            self.assertEqual(data["contacts"][0]["bearing_deg"], 36.87)
            wait = dict(tool="wait_events", arguments=dict(session_id=HELLO["session_id"],
                                                         world_id="W1", after=0, timeout_ms=0))
            self.assertEqual((await client.call(wait))["data"]["events"], EXAMPLE["frame"]["events"])
            lookup = dict(tool="get_actor", arguments=dict(target=data["grants"][0]))
            self.assertEqual((await client.call(lookup))["data"]["actor"], data["party"][0])
            self.assertEqual((await client.call(dict(tool="get_abilities", arguments={})))
                             ["data"]["abilities"], data["abilities"])

            # A new contact enters ahead of the original. The previous E1 disappears.
            await state.send(dll, snapshot(11))
            view = (await client.call(FIELD))["data"]
            self.assertEqual([c["enemy_id"] for c in view["contacts"]], ["E2", "E3"])
            self.assertNotRegex(json.dumps(view), r'T71|T89|T32')
            self.assertEqual(await client.call(focus(view, "E1")), error("not_found"))
            self.assertEqual(await client.call(focus(view, "T71")), error("invalid"))
            invalid = position(view)
            invalid["arguments"]["plan"].update(forward_m=24, right_m=24)
            self.assertEqual(await client.call(invalid), error("invalid"))
            self.assertTrue(dll.business.empty())

            # Two independent tasks. E2 goes down, E3 is still tracked by slot 2.
            first = focus(view, "E2", key="slot_one")
            first["arguments"]["targets"] = [view["grants"][0]]
            second = focus(view, "E3", key="slot_two", mode="prefer")
            for call, ref in ((first, "T71"), (second, "T89")):
                receipt = result(call, 1, ("running", "targeting"))
                await self.exchange(dll, state, client, call, receipt, ref)
                self.assertEqual(await client.call(call), success(receipt["receipt"]))
                self.assertTrue(dll.business.empty())
            terminal = result(first, 2, ("completed", "target_down"))
            await state.send(dll, terminal)
            self.assertEqual(await client.call(first), success(terminal["receipt"]))
            query = dict(tool="get_actor", arguments=dict(request_id="slot_two"))
            pending = asyncio.create_task(client.call(query))
            self.assertEqual(await asyncio.wait_for(dll.business.get(), 2),
                             dict(v=2, type="query", session_id=HELLO["session_id"], request_id="slot_two"))
            tracking = result(second, 2, ("running", "tracking"))
            await state.send(dll, tracking)
            self.assertEqual(await pending, success(tracking["receipt"]))

            weighted = focus(view, None, key="weights", mode="weights")
            await state.send(dll, result(second, 3, ("preempted", "superseded")))
            await self.exchange(dll, state, client, weighted, result(weighted, 1, ("failed", "no_contact")))
            far = focus(view, "E2", key="far")
            await self.exchange(dll, state, client, far, result(far, 1, ("failed", "target_too_far")), "T71")
            for plan_mode, code in (("once", "moving"), ("hold", "holding"), ("follow", "following")):
                order = position(view)
                args = order["arguments"]
                args["request_id"] = plan_mode
                args["plan"]["mode"] = plan_mode
                reason = {"once": "height_gap", "hold": "no_progress", "follow": "unreachable"}[plan_mode]
                ack = result(order, 1, ("running", code), ("failed", reason))
                await self.exchange(dll, state, client, order, ack)
                if plan_mode == "follow":
                    cancel = dict(tool="cancel", arguments=dict(context=view["context"], ttl_ms=500,
                                  request_id="undo", cancel_id=plan_mode, targets=args["targets"][:1]))
                    await self.exchange(dll, state, client, cancel, result(cancel, 1, ("completed", "cancelled")))
                    status = ("preempted", "cancelled")
                else:
                    status = ("completed", "arrived") if plan_mode == "once" else ("expired", "deadline")
                final = result(order, 2, status, ("failed", reason))
                await state.send(dll, final)
                self.assertEqual(await client.call(order), success(final["receipt"]))
            history = await client.call(dict(tool="get_history", arguments={"limit": 64}))
            check("get_historyOutput", history)
            codes = [r["code"] for r in history["data"]["entries"]]
            for code in ("target_too_far", "height_gap", "no_progress", "unreachable"):
                self.assertEqual(codes.count(code), 1)
            self.assertTrue(dll.business.empty())
            await dll.close()

    async def test_cli(self):
        await self.exercise("session")

    async def test_mcp(self):
        await self.exercise("mcp")

    async def test_old_shapes_reject_new_actions_without_sending(self):
        for version in ("1.0", "1.1"):
            async with running() as (server, folder), host(folder) as client:
                await until(lambda: server.bridge.owner is not None)
                dll = DLL()
                await dll.connect(server.game_port, contract=version)
                await server.bridge.send(dll, DATA["frames"]["batch"])
                view = (await client.call(FIELD))["data"]
                self.assertNotIn("focus", view["abilities"])
                for call in (focus(view), position(view)):
                    self.assertEqual(await client.call(call), error("unsupported"))
                self.assertTrue(dll.business.empty())
                await dll.close()
