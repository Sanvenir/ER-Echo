"""Agent 1.2 with real CLI/MCP pipes and a simulated game on an ephemeral port."""
import asyncio
from copy import deepcopy
import json
import unittest

from agent_contract_check import validate
from bridge.agent_contract import TOOLS, VERSION, error, success, valid, valid_call
from bridge.agent_mcp import tools
from bridge.agent_server import _proof
from test_bridge_m2 import EXAMPLE as M2, check
from test_bridge_m2_state import result
from test_bridge_m3_history import history
from test_bridge_traces import DATA, DLL, FIELD, HELLO, MOVE, ROOT, host, running, until


FIXTURES = ROOT / "tests/fixtures/agent"
EXAMPLE = json.loads((FIXTURES / "m3.snapshot.json").read_text("utf-8"))


def action(tool, key, field=EXAMPLE["frame"], ttl=6000, **extra):
    return dict(tool=tool, arguments=dict(request_id=key, context=field["context"],
                targets=field["grants"], ttl_ms=ttl, **extra))


def cast(key="attack", spell_id=1003, aim="enemy", enemy="E1", **options):
    return action("cast", key, spell=dict(spell_id=spell_id, aim=aim, enemy_id=enemy), **options)


def rule(ttl=120000, hp=40, cooldown=8000):
    return action("set_rule", "guard", ttl=ttl,
                  rule=dict(hp_pct=hp, spell_id=1001, cooldown_ms=cooldown))


def gesture(name, hold=0):
    return action("gesture", name, expression=dict(name=name, hold_ms=hold))


class Contract12(unittest.TestCase):
    def test_travel_direction_is_optional_and_only_on_the_player(self):
        frame = deepcopy(EXAMPLE["frame"])
        frame["abilities"].update(travel_heading=True, scout=True)
        check("frame", frame)
        for heading in (-180, -2.5, 0, 180):
            frame["player"]["travel_heading_deg"] = heading
            check("frame", frame)
            self.assertTrue(valid("frame", frame))
        for heading in (181, -181, "90", True, None):
            frame["player"]["travel_heading_deg"] = heading
            self.assertFalse(valid("frame", frame))
        del frame["player"]["travel_heading_deg"]
        frame["party"][0]["travel_heading_deg"] = 0
        self.assertFalse(valid("frame", frame))

    def test_scout_requires_one_short_fixed_choice(self):
        for f, r in ((16, 0), (12, -3), (12, 3)):
            p = dict(mode="scout", forward_m=f, right_m=r, near_m=2, far_m=5, chase_m=15)
            self.assertTrue(valid_call(action("position", "short", ttl=8000, plan=p)))
        for changes in (dict(right_m=0), dict(forward_m=16), dict(right_m=True),
                        dict(far_m=7), dict(chase_m=25), dict(near_m=1)):
            self.assertFalse(valid_call(action("position", "bad", plan=p | changes)))
        self.assertFalse(valid_call(action("position", "long", ttl=8001, plan=p)))
        call = deepcopy(action("position", "multi", plan=p))
        call["arguments"]["targets"].append({"slot": 1, "actor_id": "A1"})
        self.assertFalse(valid_call(call))

    def test_only_bounded_observed_formation_is_projected(self):
        message = deepcopy(EXAMPLE)
        f = message["frame"]
        f["abilities"]["formation"] = True
        row = f["party"][0]["formation"] = dict(state="moving", forward_m=18, right_m=-24)
        for status in ("moving", "holding", "paused", "blocked"):
            row["state"] = status
            self.assertTrue(valid("frame", f))
            check("frame", f)
        for changes in (dict(forward_m=19), dict(right_m=1.0), dict(state="unknown"), dict(order="private")):
            f["party"][0]["formation"] = row | changes
            self.assertFalse(valid("frame", f))

    def test_dialogue_generation_is_optional_and_not_command_authority(self):
        frame = EXAMPLE["frame"]
        self.assertTrue(valid("frame", frame))
        self.assertTrue(valid("frame", dict(frame, dialogue_generation=1)))
        for value in (0, -1, True, 1.0, "A2", None, {}, 2**53):
            self.assertFalse(valid("frame", dict(frame, dialogue_generation=value)))
        self.assertFalse(valid("context", dict(frame["context"], dialogue_generation=1)))

    def test_shared_handshakes_and_version_bound_proofs(self):
        self.assertEqual(VERSION, "1.2")
        self.assertEqual(len(TOOLS), 12)
        for filename, version in (("handshake11.json", "1.1"), ("handshake12.json", "1.2")):
            data = json.loads((FIXTURES / filename).read_text("utf-8-sig"))
            hello, welcome, ready, lease = data["lines"]
            self.assertEqual(hello["contract"], version)
            self.assertEqual(welcome["contract"], version)
            for envelope in (hello, ready):
                check("fromGame", envelope)
            for envelope in (welcome, lease):
                check("fromBridge", envelope)
            for role, msg in (("bridge", welcome), ("game", ready)):
                args = bytes.fromhex(data["test_key_hex"]), role, hello["session_id"], welcome["nonce"]
                self.assertEqual(_proof(*args, version), msg["proof"])
                self.assertNotEqual(_proof(*args, "1.0"), msg["proof"])

    def test_spell_inventory_is_closed_and_bounded(self):
        check("fromGame", EXAMPLE)
        self.assertTrue(valid("fromGame", EXAMPLE))
        spell = EXAMPLE["frame"]["party"][0]["spells"][0]
        for changes in (dict(slot=-1), dict(slot=12), dict(fp_cost=65536), dict(fp_cost=0.0),
                        dict(range_m=36), dict(spell_id=True), dict(spell_id=0), dict(spell_id=2**31),
                        dict(kind="fire"), dict(reason="ok"), dict(extra=1)):
            self.assertFalse(valid("equippedSpell", dict(spell, **changes)))
        self.assertTrue(valid("spells", []))
        full = [dict(spell, slot=i, kind="unsupported", reason="unsupported") for i in range(12)]
        self.assertTrue(valid("spells", full))
        self.assertFalse(valid("spells", full + [spell]))
        mixed = deepcopy(EXAMPLE)
        del mixed["frame"]["party"][0]["spells"]
        self.assertFalse(valid("fromGame", mixed))
        for reason in ("ready", "no_fp", "requirements", "no_catalyst", "unsupported"):
            self.assertTrue(valid("equippedSpell", dict(spell, reason=reason)))

    def test_closed_tool_forms_and_mcp_declarations(self):
        declarations = {t["name"]: t for t in tools()}
        self.assertEqual(set(declarations), set(TOOLS))
        for call in (cast(), cast("heal", 1001, "player", None), cast("buff", 1002, "self", None),
                     rule(1000, 10, 1000), rule(120000, 90, 30000), history(1), history(),
                     gesture("rest", 500), gesture("calm", 10000), gesture("cheer"),
                     action("gesture", "number", gesture_id=22)):
            self.assertTrue(valid_call(call), call)
            check("toolCall", call)
            validate(declarations[call["tool"]]["inputSchema"], call["arguments"])
        missing = cast()
        del missing["arguments"]["spell"]["enemy_id"]
        mixed = gesture("point")
        mixed["arguments"]["gesture_id"] = 20
        for call in (missing, mixed, cast(enemy=None), cast(aim="player"), cast(aim="self"),
                     cast(enemy="T7"), cast(aim="ally"), cast(spell_id=0), cast(ttl=15001),
                     rule(999), rule(120001), rule(hp=9), rule(hp=91), rule(cooldown=999),
                     rule(cooldown=30001), gesture("unknown"), gesture("rest", 499),
                     gesture("calm", 10001), gesture("point", 500), gesture("happy", True),
                     history(0), history(65)):
            self.assertFalse(valid_call(call), call)
            with self.assertRaises(ValueError):
                validate(declarations[call["tool"]]["inputSchema"], call["arguments"])
        # Factoring the shared target in MCP must not loosen state/code pairs.
        for state, codes in (
                ("running", "preparing casting armed returning waiting_fp cooldown healed holding ending"),
                ("completed", "effect_observed effect_unknown"),
                ("failed", "no_fp no_catalyst requirements not_equipped wrong_target out_of_range "
                           "interrupted target_lost unsupported busy unavailable unreachable")):
            for code in codes.split():
                output = success(result(cast(), 1, (state, code))["receipt"])
                self.assertTrue(valid("castOutput", output))
                validate(declarations["cast"]["outputSchema"], output)
                output["data"]["outcomes"][0]["state"] = "accepted"
                self.assertFalse(valid("castOutput", output))
                with self.assertRaises(ValueError):
                    validate(declarations["cast"]["outputSchema"], output)


class M3Processes(unittest.IsolatedAsyncioTestCase):
    async def test_scout_needs_uncommitted_actor_on_both_snapshots(self):
        async with running("session", slots=(2,)) as (server, folder), host(folder, "session") as client:
            self.bridge, self.client, self.dll = server.bridge, client, DLL()
            self.addAsyncCleanup(self.dll.close)
            await until(lambda: self.bridge.owner is not None)
            await self.dll.connect(server.game_port, contract="1.2", scoped=True)
            message = deepcopy(EXAMPLE)
            frame = message["frame"]
            frame["abilities"]["formation"] = True
            actor = frame["party"][0]
            actor.update(exclusive=True, combat_order="free", native_combat=True)
            plan = dict(mode="scout", forward_m=16, right_m=0, near_m=2, far_m=5, chase_m=15)
            await self.bridge.send(self.dll, message)
            old = (await client.call(FIELD))["data"]
            frame["context"].update(snapshot_seq=11, sample_ms=10100)
            frame["abilities"]["scout"] = True
            await self.bridge.send(self.dll, message)
            view = (await client.call(FIELD))["data"]
            self.assertEqual(await client.call(action("position", "late", old, plan=plan)), error("unsupported"))
            await self.submit(action("position", "step", view, plan=plan), "completed", "arrived")
            frame["context"].update(snapshot_seq=12, sample_ms=10200)
            actor["formation"] = dict(state="holding", forward_m=3, right_m=0)
            await self.bridge.send(self.dll, message)
            self.assertEqual(await client.call(action("position", "changed", view, plan=plan)), error("unsupported"))

    async def test_persistent_position_over_real_bridge(self):
        async with running("session", slots=(2,)) as (server, folder), host(folder, "session") as client:
            self.bridge, self.client, self.dll = server.bridge, client, DLL()
            self.addAsyncCleanup(self.dll.close)
            await until(lambda: self.bridge.owner is not None)
            await self.dll.connect(server.game_port, contract="1.2", scoped=True)
            original = deepcopy(EXAMPLE)
            await self.bridge.send(self.dll, original)
            plan = dict(mode="formation", forward_m=15, right_m=0, near_m=1, far_m=2, chase_m=15)
            view = (await client.call(FIELD))["data"]
            self.assertEqual(await client.call(action("position", "unsupported", view, plan=plan)),
                             error("unsupported"))
            frame = original["frame"]
            frame["context"].update(snapshot_seq=11, sample_ms=10100)
            frame["abilities"]["formation"] = True
            await self.bridge.send(self.dll, original)
            view = (await client.call(FIELD))["data"]
            await self.submit(action("position", "front", view, plan=plan), "completed", "formation_set")
            frame["context"].update(snapshot_seq=12, sample_ms=10200)
            frame["party"][0].update(exclusive=True, combat_order="free", native_combat=False,
                                    formation=dict(forward_m=15, right_m=0, state="moving"))
            await self.bridge.send(self.dll, original)
            view = (await client.call(FIELD))["data"]
            self.assertEqual(view["party"][0]["formation"]["state"], "moving")
            await self.submit(action("position", "stop", view, plan=dict(plan, mode="cease", forward_m=0)),
                              "running", "holding")
            await self.submit(action("position", "clear", view, plan=dict(plan, mode="disband", forward_m=0)),
                              "completed", "formation_cleared")

    async def test_dialogue_generation_only_reaches_single_slot_session_owner(self):
        for mode, slots in (("session", (2,)), ("session", (1, 2)), ("mcp", (2,))):
            with self.subTest(mode=mode, slots=slots):
                async with running(mode, slots=slots) as (server, folder), host(folder, mode) as client:
                    await until(lambda: server.bridge.owner is not None)
                    dll = DLL()
                    self.addAsyncCleanup(dll.close)
                    await dll.connect(server.game_port, contract="1.2", scoped=True)
                    message = deepcopy(EXAMPLE)
                    frame = message["frame"]
                    frame["dialogue_generation"] = 7
                    await server.bridge.send(dll, message)
                    view = (await client.call(FIELD))["data"]
                    check("battlefield", view)
                    self.assertNotIn("dialogue_generation", view["context"])
                    if mode != "session" or len(slots) != 1:
                        self.assertNotIn("dialogue_generation", view)
                        await dll.close()
                        continue
                    self.assertEqual(view["dialogue_generation"], 7)
                    async with host(folder, "get_battlefield") as observer:
                        self.assertNotIn("dialogue_generation", (await observer.call(FIELD))["data"])
                    frame["context"].update(snapshot_seq=11, sample_ms=10100)
                    frame["grants"] = []
                    frame["party"] = []
                    await server.bridge.send(dll, message)
                    absent = (await client.call(FIELD))["data"]
                    self.assertEqual(absent["dialogue_generation"], 7)
                    self.assertEqual(absent["grants"], [])
                    self.assertEqual(await client.call(cast()), error("not_granted"))
                    frame["context"].update(snapshot_seq=12, sample_ms=10200)
                    del frame["dialogue_generation"]
                    await server.bridge.send(dll, message)
                    self.assertNotIn("dialogue_generation", (await client.call(FIELD))["data"])
                    self.assertTrue(dll.business.empty())
                    await dll.close()

    async def submit(self, call, state, code, ref=None):
        expected = deepcopy(call)
        if ref:
            expected["arguments"]["spell"]["enemy_id"] = ref
        pending = asyncio.create_task(self.client.call(call))
        wire = await asyncio.wait_for(self.dll.business.get(), 2)
        self.assertEqual(wire, dict(v=2, type="command", call=expected))
        check("fromBridge", wire)
        first = result(call, 1, (state, code))
        await self.bridge.send(self.dll, first)
        self.assertEqual(await pending, success(first["receipt"]))
        self.assertEqual(await self.client.call(call), success(first["receipt"]))
        self.assertTrue(self.dll.business.empty())

    async def replay(self, mode):
        async with running(mode, slots=(2,)) as (server, folder), host(folder, mode) as client:
            self.bridge, self.client, self.dll = server.bridge, client, DLL()
            self.addAsyncCleanup(self.dll.close)
            await until(lambda: self.bridge.owner is not None)
            await self.dll.connect(server.game_port, contract="1.2", split=True)
            await self.bridge.send(self.dll, EXAMPLE)
            view = (await client.call(FIELD))["data"]
            check("battlefield", view)
            self.assertNotIn("T7", json.dumps(view))
            actor = (await client.call(dict(tool="get_actor", arguments=dict(target=view["grants"][0]))))
            self.assertEqual(actor["data"]["actor"]["spells"], EXAMPLE["frame"]["party"][0]["spells"])
            self.assertTrue(view["abilities"]["cast"] and view["abilities"]["set_rule"])
            self.assertEqual(await client.call(cast(enemy="E9")), error("not_found"))
            self.assertEqual(await client.call(cast(enemy="T7")), error("invalid"))
            self.assertEqual(await client.call(rule(ttl=999)), error("invalid"))
            self.assertEqual(await client.call(gesture("rest", 499)), error("invalid"))
            attack = cast()
            await self.submit(attack, "running", "preparing", "T7")
            self.assertEqual(self.bridge.requests["attack"].call, attack)
            self.assertEqual(await client.call(cast(spell_id=1004)), error("id_conflict"))
            await self.bridge.send(self.dll, result(attack, 2, ("running", "casting")))
            lookup = dict(tool="get_actor", arguments=dict(request_id="attack"))
            pending = asyncio.create_task(client.call(lookup))
            self.assertEqual(await asyncio.wait_for(self.dll.business.get(), 2),
                             dict(v=2, type="query", session_id=HELLO["session_id"], request_id="attack"))
            end = result(attack, 3, ("completed", "effect_unknown"))
            await self.bridge.send(self.dll, end)
            self.assertEqual(await pending, success(end["receipt"]))
            await self.submit(cast("heal", 1001, "player", None), "completed", "effect_observed")
            await self.submit(cast("buff", 1002, "self", None), "failed", "no_fp")
            await self.submit(cast("prayer", 1004), "failed", "no_catalyst", "T7")
            await self.submit(rule(), "running", "armed")
            for i, code in enumerate(("returning", "waiting_fp", "casting", "healed", "cooldown", "armed"), 2):
                await self.bridge.send(self.dll, result(rule(), i, ("running", code)))
            await self.submit(action("cancel", "stop", cancel_id="guard"), "completed", "cancelled")
            await self.bridge.send(self.dll, result(rule(), 8, ("preempted", "cancelled")))
            for name in ("point", "beckon", "cheer", "point_down", "happy"):
                await self.submit(gesture(name), "completed", "animation_finished")
            for name, hold in (("rest", 0), ("calm", 1500)):
                pose = gesture(name, hold)
                await self.submit(pose, "running", "holding")
                await self.bridge.send(self.dll, result(pose, 2, ("running", "ending")),
                                       result(pose, 3, ("completed", "animation_finished")))
            await self.submit(action("gesture", "old", gesture_id=22), "failed", "interrupted")
            rows = (await client.call(history()))["data"]["entries"]
            self.assertEqual([r["code"] for r in rows if r["request_id"] == "attack"],
                             ["preparing", "casting", "effect_unknown"])
            self.assertEqual([r["code"] for r in rows if r["kind"] == "set_rule"],
                             ["armed", "returning", "waiting_fp", "casting", "healed", "cooldown", "armed", "cancelled"])
            self.assertEqual((await client.call(history(2)))["data"]["entries"], rows[-2:])
            self.assertNotRegex(json.dumps(rows), r'T7|E1|enemy_id|pos"|spell_id')
            async with host(folder, "get_history") as observer:
                public = (await observer.call(history()))["data"]["entries"]
                self.assertEqual([r["kind"] for r in public], ["contacts_changed"])
            self.assertTrue(self.dll.business.empty())
            await self.dll.close()

    async def test_cli(self):
        await self.replay("session")

    async def test_mcp(self):
        await self.replay("mcp")

    async def test_legacy_dlls_and_rust_minimal_frames(self):
        for version, example in (("1.0", DATA["frames"]["low"]), ("1.1", M2),
                                 ("1.2", DATA["frames"]["low"]), ("1.2", M2)):
            with self.subTest(version=version, fields=example["frame"]["abilities"]):
                async with running() as (server, folder), host(folder) as client:
                    await until(lambda: server.bridge.owner is not None)
                    dll = DLL()
                    await dll.connect(server.game_port, contract=version)
                    await server.bridge.send(dll, example)
                    view = (await client.call(FIELD))["data"]
                    self.assertNotIn("cast", view["abilities"])
                    self.assertNotIn("spells", view["party"][0])
                    for call in (cast(), rule(), gesture("point"), gesture("rest")):
                        self.assertEqual(await client.call(call), error("unsupported"))
                    self.assertTrue((await client.call(history()))["ok"])
                    self.assertTrue(dll.business.empty())
                    pending = asyncio.create_task(client.call(MOVE))
                    self.assertEqual((await asyncio.wait_for(dll.business.get(), 2))["call"], MOVE)
                    await server.bridge.send(dll, result(MOVE, 1, ("completed", "arrived")))
                    self.assertEqual((await pending)["data"]["outcomes"][0]["code"], "arrived")
                    await dll.close()

    async def test_two_frame_visibility_permissions_and_control(self):
        async with running(slots=(2,)) as (server, folder), host(folder) as client:
            await until(lambda: server.bridge.owner is not None)
            dll = DLL()
            await dll.connect(server.game_port, contract="1.2")
            state = server.bridge
            await state.send(dll, EXAMPLE)
            hidden = deepcopy(EXAMPLE)
            frame = hidden["frame"]
            frame["context"]["snapshot_seq"] = 11
            frame["candidates"][0]["source"] = "unconfirmed"
            await state.send(dll, hidden)
            self.assertEqual(await client.call(cast()), error("not_found"))
            invisible = (await client.call(FIELD))["data"]
            self.assertEqual(invisible["contacts"], [])
            fresh = deepcopy(EXAMPLE)
            fresh["frame"]["context"]["snapshot_seq"] = 12
            fresh["frame"]["abilities"]["gesture_ids"] = [90]
            await state.send(dll, fresh)
            self.assertEqual(await client.call(cast(field=invisible)), error("not_found"))
            self.assertEqual(await client.call(gesture("rest")), error("unsupported"))
            self.assertEqual(await client.call(gesture("calm")), error("unsupported"))
            fresh["frame"]["abilities"].update(cast=False, set_rule=False)
            fresh["frame"]["context"]["snapshot_seq"] = 13
            await state.send(dll, fresh)
            for call in (cast(), rule()):
                self.assertEqual(await client.call(call), error("unsupported"))
            fresh["frame"]["context"].update(snapshot_seq=14, control_seq=4)
            fresh["frame"]["control"] = "player"
            await state.send(dll, fresh)
            self.assertEqual((await client.call(history()))["data"]["entries"], [])
            for call in (cast(), rule(), gesture("point")):
                self.assertEqual(await client.call(call), error("preempted"))
            self.assertTrue(dll.business.empty())
            await dll.close()
