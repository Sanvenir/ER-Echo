"""R tests use only public tool call/reply pairs plus synthetic public mutations."""
import asyncio
from copy import deepcopy
import unittest

from agent.host import Host, Stopped
from agent.replay import exchanges
from agent.role import Role
from agent.stdio import DEFS, validate
from agent_contract_check import validate as check_schema


RECALL = exchanges("recall")
MOVE = {"action": "recall"}
SAY = {"say": "我在。"}
A1 = {"slot": 1, "actor_id": "A1"}
A2 = {"slot": 2, "actor_id": "A2"}


def ok(data):
    return {"ok": True, "data": data}


def changed(field, **changes):
    result = deepcopy(field)
    result["context"]["snapshot_seq"] += 1
    result["context"]["sample_ms"] += 100
    result.update(changes)
    return result


class Tools:
    def __init__(self, field=None):
        self.field = deepcopy(field or RECALL[0][1]["data"])
        self.page = None
        self.calls = []
        self.answers = []

    def low(self):
        self.page = deepcopy(RECALL[1][1])
        self.field = deepcopy(RECALL[2][1]["data"])

    def events(self, *kinds, request_id=None, subject=None):
        ctx = self.field["context"]
        start = self.field["cursor"]
        events = [dict(seq=start + i, sample_ms=ctx["sample_ms"] + 100, kind=kind,
                       subject=subject, request_id=request_id) for i, kind in enumerate(kinds, 1)]
        self.field = changed(self.field, cursor=start + len(events))
        self.page = ok(dict(session_id=ctx["session_id"], world_id=ctx["world_id"],
                            cursor=self.field["cursor"], gap=False, events=events))

    @property
    def writes(self):
        return [c for c in self.calls if c["tool"] in ("move", "gesture", "cancel")]

    async def __call__(self, tool, **args):
        call = dict(tool=tool, arguments=args)
        check_schema({"$ref": f"#/$defs/{tool}Call", "$defs": DEFS}, call)
        self.calls.append(deepcopy(call))
        if tool == "get_battlefield":
            reply = ok(self.field)
        elif tool == "wait_events":
            reply, self.page = self.page, None
            if reply is None:
                reply = ok(dict(session_id=args["session_id"], world_id=args["world_id"],
                                gap=False, cursor=args["after"], events=[]))
        else:
            reply = deepcopy(self.answers.pop(0))
            if reply["ok"]:
                reply["data"]["request_id"] = args["request_id"]
        validate(tool + "Output", reply)
        return deepcopy(reply)


class Model:
    def __init__(self, *answers):
        self.inputs = []
        self.answers = list(answers)

    async def __call__(self, data):
        self.inputs.append(data)
        answer = self.answers.pop(0)
        if isinstance(answer, asyncio.Future):
            return await answer
        return answer


class RoleTests(unittest.IsolatedAsyncioTestCase):
    async def make(self, *answers, role=Role((2,)), field=None, order=None):
        self.tools, self.model, self.log, self.now = Tools(field), Model(*answers), [], 0
        self.host = Host(role, self.tools, self.model, lambda k, v: self.log.append((k, v)),
                         order=order, clock=lambda: self.now)
        self.addAsyncCleanup(self.host.close)
        if order:
            self.tools.answers.append(RECALL[5][1])
        await self.host.start()

    async def tick(self):
        await self.host.step()
        await asyncio.sleep(0)

    def outputs(self, kind):
        return [v for k, v in self.log if k == kind]

    async def low(self):
        self.tools.low()
        await self.tick()

    async def test_starts_already_low_evaluates_once_without_inventing_events(self):
        field = deepcopy(RECALL[2][1]["data"])
        await self.make(SAY, field=field)
        await self.tick()
        await self.tick()
        self.assertEqual(self.outputs("say"), [SAY["say"]])
        self.assertEqual(self.model.inputs[0]["events"], [])
        self.tools.events("player_low_hp")
        await self.tick()
        self.assertEqual(len(self.model.inputs), 1)
        await self.make(field=field, role=Role((2,), "A"))
        await self.tick()
        self.assertFalse(self.model.inputs)

    async def test_startup_low_discards_late_reaction_after_recovery(self):
        await self.make(MOVE, field=deepcopy(RECALL[2][1]["data"]))
        self.tools.field = changed(self.tools.field)
        self.tools.field["player"]["hp"] = 800
        await self.tick()
        await self.tick()
        self.assertFalse(self.tools.writes)
        self.assertIn("recovered", self.outputs("discard"))

    async def test_abc_same_event_no_player_input(self):
        for mode, goal, allowed in [("A", None, False), ("B", None, False),
                                    ("B", "protect", True), ("C", None, True)]:
            with self.subTest(mode=mode, goal=goal):
                await self.make(MOVE, role=Role((2,), mode, goal))
                self.tools.answers.append(RECALL[5][1])
                await self.low()
                await self.tick()
                self.assertEqual(len(self.model.inputs), int(allowed))
                self.assertEqual(len(self.tools.writes), int(allowed))
                if allowed:
                    call = self.tools.writes[0]
                    self.assertEqual(call["tool"], "move")
                    self.assertEqual(call["arguments"], dict(RECALL[5][0]["arguments"],
                                     request_id=call["arguments"]["request_id"]))
                self.assertFalse(self.outputs("say"))

    async def test_b_goal_cannot_gesture_and_a_only_explicit(self):
        await self.make({"action": "gesture", "gesture_id": 60}, role=Role((2,), "B", "protect"))
        await self.low()
        await self.tick()
        self.assertFalse(self.tools.writes)
        await self.make(role=Role((2,), "A"), order=MOVE)
        await self.low()
        self.assertEqual(len(self.tools.writes), 1)
        self.assertFalse(self.model.inputs)

    async def test_repeated_low_is_one_episode_until_recovery(self):
        await self.make(SAY, {})
        await self.low()
        self.tools.events("player_low_hp", "player_low_hp")
        await self.tick()
        self.tools.events("player_low_hp")
        await self.tick()
        self.assertEqual(self.outputs("say"), [SAY["say"]])
        self.assertEqual(len(self.model.inputs), 1)
        self.tools.field = changed(self.tools.field)
        self.tools.field["player"]["hp"] = 501
        await self.tick()
        self.tools.events("player_low_hp", "hit", "hit")
        self.tools.field["player"]["hp"] = 400
        await self.tick()
        await self.tick()
        self.assertEqual([e["kind"] for e in self.model.inputs[-1]["events"]], ["player_low_hp", "hit"])
        self.assertEqual(self.outputs("decision"), ["say", "silent"])
        self.assertFalse(self.tools.writes)

    async def test_late_return_during_order_or_pause_cannot_speak_or_act(self):
        for control in ("player", "paused", "inactive", "ready"):
            for answer in (SAY, MOVE):
                with self.subTest(control=control, answer=answer):
                    future = asyncio.get_running_loop().create_future()
                    await self.make(future)
                    await self.low()
                    self.assertEqual(len(self.model.inputs), 1)
                    self.tools.events("player_order" if control == "player" else "control_changed")
                    self.tools.field["control"] = control
                    self.tools.field["context"]["control_seq"] += 1
                    if control in ("paused", "inactive"):
                        with self.assertRaises(Stopped):
                            await self.tick()
                        await self.host.close()
                    else:
                        await self.tick()
                        self.tools.field = changed(self.tools.field, control="ready")
                        self.tools.field["context"]["control_seq"] += 1
                        await self.tick()
                    if not future.cancelled():
                        future.set_result(answer)
                        await self.tick()
                    self.assertTrue(future.cancelled())
                    self.assertFalse(self.outputs("say") or self.tools.writes)

    async def test_player_order_after_model_finishes_and_after_submission(self):
        for answer in (MOVE, SAY):
            await self.make(answer)
            await self.low()
            self.assertTrue(self.host.turn.task.done())
            self.tools.events("player_order")
            self.tools.field.update(control="player")
            self.tools.field["context"]["control_seq"] = 4
            await self.tick()
            self.tools.events("control_changed")
            self.tools.field.update(control="ready")
            self.tools.field["context"]["control_seq"] = 5
            await self.tick()
            await self.tick()
            self.assertFalse(self.outputs("say") or self.tools.writes)
        await self.make(MOVE)
        self.tools.answers.extend(b for _, b in exchanges("interrupt")[:2])
        await self.low()
        await self.tick()
        key = self.tools.writes[0]["arguments"]["request_id"]
        self.tools.events("result_changed", request_id=key)
        await self.tick()
        await self.tick()
        self.assertEqual(self.outputs("receipt")[-1]["outcomes"][0]["code"], "player_override")
        self.assertEqual(len(self.model.inputs), 1)
        self.assertFalse(self.host.pending or self.outputs("say"))
        self.assertEqual(len(self.tools.writes), 1)

    async def test_finished_decision_rechecked_without_event(self):
        for change in ("controller_id", "session_id", "world_id", "control_seq",
                       "death", "respawn", "grants", "perception", "player_down", "abilities"):
            with self.subTest(change=change):
                await self.make(MOVE)
                await self.low()
                f = self.tools.field = changed(self.tools.field)
                if change == "death":
                    f["party"][1]["hp"] = 0
                elif change == "player_down":
                    f["player"]["action"] = "down"
                elif change == "grants":
                    f["grants"] = []
                elif change == "abilities":
                    f["abilities"]["recall"] = False
                elif change == "respawn":
                    f["grants"][0]["actor_id"] = "A4"
                    f["party"][1]["target"]["actor_id"] = "A4"
                elif change == "perception":
                    f.update(perception="party", contacts=[])
                else:
                    f["context"][change] = {"control_seq": 4, "session_id": "2" * 32}.get(change, "other")
                await self.tick()
                self.assertFalse(self.tools.writes)
                self.assertIsNone(self.host.turn)

    async def test_new_snapshot_cannot_replace_original_context(self):
        await self.make(MOVE)
        await self.low()
        self.tools.answers.append(RECALL[5][1])
        self.tools.field = changed(self.tools.field)
        await self.tick()
        self.assertEqual(self.tools.writes[0]["arguments"]["context"], RECALL[2][1]["data"]["context"])

    async def test_stale_decision_is_reconsidered_once_from_new_snapshot(self):
        for source in ("local", "sample"):
            with self.subTest(source=source):
                await self.make(MOVE, {})
                await self.low()
                self.tools.field = changed(self.tools.field)
                if source == "local":
                    self.now = 2.1
                else:
                    self.tools.field["context"]["sample_ms"] += 2100
                await self.tick()
                await self.tick()
                await self.tick()
                self.assertEqual(self.outputs("discard"), ["stale"])
                self.assertEqual(self.outputs("decision"), ["silent"])
                self.assertEqual(self.model.inputs[-1]["events"], [])
                self.assertFalse(self.tools.writes)

    async def test_gap_resets_cursor_and_does_not_replay(self):
        await self.make(MOVE)
        await self.low()
        self.tools.page = exchanges("gap")[0][1]
        self.tools.field = changed(self.tools.field, cursor=42)
        await self.tick()
        await self.tick()
        self.assertEqual(self.tools.calls[-2]["arguments"]["after"], 42)
        self.assertEqual(len(self.model.inputs), 1)
        self.assertFalse(self.tools.writes)
        self.assertEqual(self.outputs("discard"), ["gap"])

    async def test_newer_snapshot_does_not_skip_intervening_order(self):
        await self.make(MOVE)
        self.tools.low()
        self.tools.field["cursor"] = 2
        await self.tick()
        self.assertFalse(self.model.inputs)
        self.tools.field["cursor"] = 1
        self.tools.events("player_order")
        await self.tick()
        self.assertEqual(self.tools.calls[-2]["arguments"]["after"], 1)
        self.assertFalse(self.model.inputs or self.tools.writes)

    async def test_disconnect_or_world_change(self):
        for code in ("world_changed", "session_changed", "disconnected"):
            await self.make(SAY)
            await self.low()
            self.tools.page = dict(ok=False, code=code)
            if code == "world_changed":
                self.tools.field = changed(self.tools.field, cursor=0)
                self.tools.field["context"]["world_id"] = "W2"
                await self.tick()
                await self.tick()
                self.assertEqual(self.tools.calls[-2]["arguments"]["world_id"], "W2")
            else:
                with self.assertRaises(Stopped):
                    await self.tick()
                await self.host.close()
            self.assertFalse(self.outputs("say"))

    async def test_unknown_result_then_running_and_lost_final_only_query_same_id(self):
        await self.make(MOVE, SAY)
        self.tools.answers.extend([b for _, b in exchanges("lookup")] + [RECALL[6][1]])
        await self.low()
        await self.tick()
        key = self.tools.writes[0]["arguments"]["request_id"]
        self.now = 0.6
        await self.tick()
        self.assertFalse(self.outputs("say"))
        self.assertEqual(len(self.model.inputs), 1)
        self.tools.events("result_changed", request_id=key)
        await self.tick()
        await self.tick()
        await self.tick()
        self.tools.events("result_changed", request_id=key)
        await self.tick()
        self.assertEqual(len(self.tools.writes), 1)
        queries = [c["arguments"] for c in self.tools.calls if c["tool"] == "get_actor"]
        self.assertEqual(queries, [{"request_id": key}] * 2)
        self.assertEqual(self.outputs("say"), [SAY["say"]])
        self.assertEqual(self.model.inputs[-1]["result"]["outcomes"][0]["code"], "arrived")

    async def test_receipt_timeout_does_not_reopen_actions(self):
        await self.make(MOVE, SAY)
        self.tools.answers.extend([RECALL[5][1], RECALL[6][1]])
        await self.low()
        await self.tick()
        key = self.tools.writes[0]["arguments"]["request_id"]
        self.tools.events("result_changed", request_id=key)
        await self.tick()
        await self.tick()
        self.assertEqual(self.model.inputs[-1]["actions"], [])
        self.now = 2.1
        self.tools.field = changed(self.tools.field)
        await self.tick()
        self.tools.events("player_low_hp")
        await self.tick()
        self.assertEqual(len(self.model.inputs), 2)
        self.assertFalse(self.outputs("say"))
        self.assertEqual(len(self.tools.writes), 1)

    async def test_result_and_new_alert_in_same_page(self):
        await self.make(MOVE, order=MOVE)
        self.tools.answers.append(RECALL[6][1])
        key = self.tools.writes[0]["arguments"]["request_id"]
        self.tools.events("result_changed", "player_low_hp", request_id=key)
        self.tools.page["data"]["events"][-1]["request_id"] = None
        self.tools.field["player"]["hp"] = 350
        await self.tick()
        await self.tick()
        turn = self.model.inputs[-1]
        self.assertEqual(turn["result"]["outcomes"][0]["code"], "arrived")
        self.assertEqual(turn["events"][0]["kind"], "player_low_hp")
        self.assertIn(MOVE, turn["actions"])

    async def test_expire_even_if_snapshot_is_always_ahead(self):
        future = asyncio.get_running_loop().create_future()
        await self.make(future)
        await self.low()
        self.now = 2.1
        self.tools.field = changed(self.tools.field, cursor=2)
        await self.tick()
        self.assertTrue(future.cancelled())
        self.tools.field["cursor"] = 1
        self.tools.events("player_order")
        await self.tick()
        self.assertEqual(self.tools.calls[-2]["arguments"]["timeout_ms"], 0)
        self.assertFalse(self.tools.writes)

    async def test_recovery_suppresses_late_low_alert(self):
        await self.make(SAY)
        await self.low()
        self.tools.field = changed(self.tools.field)
        self.tools.field["player"]["hp"] = 900
        await self.tick()
        self.assertFalse(self.outputs("say"))
        self.assertEqual(self.outputs("discard"), ["recovered"])

    async def test_queue_full_does_not_resubmit_and_wrong_evidence_fails_closed(self):
        await self.make(MOVE)
        self.tools.answers.append(exchanges("overflow")[0][1])
        await self.low()
        await self.tick()
        self.tools.events("player_low_hp")
        await self.tick()
        self.assertEqual(len(self.tools.writes), 1)
        self.assertFalse(self.host.pending or self.outputs("say"))
        await self.make(MOVE)
        self.tools.answers.append(exchanges("duplicate")[1][1])
        await self.low()
        with self.assertRaisesRegex(ValueError, "action mismatch"):
            await self.tick()
        self.assertFalse(self.outputs("say"))

    async def test_revision_and_identity(self):
        await self.make(MOVE)
        await self.low()
        self.tools.answers.extend([exchanges("lookup")[1][1], RECALL[5][1], RECALL[5][1]])
        await self.tick()
        self.now = 0.6
        await self.tick()
        self.assertEqual([r["revision"] for r in self.outputs("receipt")], [2])
        bad = deepcopy(self.tools.answers[0])
        bad["data"]["outcomes"][0]["target"] = A1
        self.tools.answers = [bad]
        self.now = 1.2
        with self.assertRaisesRegex(ValueError, "identity"):
            await self.tick()

    async def test_cancel_only_previous_request_with_fresh_id(self):
        await self.make(MOVE, {"action": "cancel"})
        self.tools.answers.extend(b for _, b in exchanges("cancel"))
        await self.low()
        await self.tick()
        self.tools.events("lock_changed")
        await self.tick()
        await self.tick()
        original, cancel = (c["arguments"] for c in self.tools.writes)
        self.assertEqual(cancel["cancel_id"], original["request_id"])
        self.assertNotEqual(cancel["request_id"], original["request_id"])
        self.assertEqual(cancel["targets"], [A2])
        self.now = 0.8
        await self.tick()
        self.assertFalse(self.host.pending or self.outputs("say"))

    async def test_group_partial_receipt_and_unauthorized_slot(self):
        field = dict(RECALL[2][1]["data"], grants=[A2, A1])
        gesture = {"action": "gesture", "gesture_id": 60}
        await self.make(gesture, field=field, role=Role("all"))
        self.tools.answers.append(exchanges("partial")[0][1])
        self.tools.events("lock_changed")
        await self.tick()
        await self.tick()
        self.assertEqual(self.tools.writes[0]["arguments"]["targets"], [A1, A2])
        self.assertTrue(self.host.pending)
        self.assertFalse(self.outputs("say"))
        with self.assertRaises(Stopped):
            await self.make(role=Role((1, 2), "A"), order=MOVE)

    async def test_group_change_polls_only_until_the_last_original_row_finishes(self):
        for slots in ("all", (1, 2)):
            with self.subTest(slots=slots):
                field = dict(RECALL[2][1]["data"], grants=[A1, A2])
                gesture = {"action": "gesture", "gesture_id": 60}
                await self.make(gesture, SAY, role=Role(slots), field=field)
                partial = exchanges("partial")[0][1]  # A1 busy, A2 still performing
                final = deepcopy(partial)
                final["data"]["revision"] += 1
                final["data"]["outcomes"][1].update(state="completed", code="animation_finished")
                self.tools.answers.extend([partial, partial, final])
                self.tools.events("lock_changed")
                await self.tick()
                await self.tick()
                key = self.tools.writes[0]["arguments"]["request_id"]
                self.tools.events("gone", subject=A1)
                self.tools.field["grants"] = [A2]
                self.tools.field["party"] = [dict(field["party"][1], task_id=key, action="gesture")]
                await self.tick()
                self.assertEqual(self.host.targets, [A2] if slots == "all" else [])
                self.tools.events("lock_changed")
                await self.tick()
                await self.tick()
                self.assertIn(key, self.host.pending)
                self.assertEqual(len(self.model.inputs), 1)
                queries = [c["arguments"] for c in self.tools.calls if c["tool"] == "get_actor"]
                self.assertEqual(queries, [{"request_id": key}])

                # Returning to the same lineup never restores its right to cancel
                # the old command or report its completion in a new role turn.
                self.tools.field = changed(self.tools.field, grants=[A1, A2], party=field["party"])
                await self.tick()
                with self.assertRaisesRegex(ValueError, "previous binding"):
                    await self.host._send({"action": "cancel"}, self.tools.field["context"])
                self.tools.events("result_changed", request_id=key)
                await self.tick()
                await self.tick()
                self.assertEqual(self.outputs("receipt")[-1]["revision"], final["data"]["revision"])
                self.assertFalse(self.host.pending or self.host.result or self.outputs("say"))
                self.assertEqual(len(self.model.inputs), 1)
                self.tools.events("hit")
                await self.tick()
                await self.tick()
                self.assertIsNone(self.model.inputs[-1]["result"])
                self.assertEqual(self.outputs("say"), [SAY["say"]])
                self.assertEqual(len(self.tools.writes), 1)

    async def test_new_actor_cannot_cancel_prior_request_and_player_order_ends_queries(self):
        await self.make(MOVE, {"action": "cancel"})
        self.tools.answers.extend([RECALL[5][1], RECALL[5][1]])
        await self.low()
        await self.tick()
        self.tools.field = changed(self.tools.field)
        self.tools.field["grants"][0]["actor_id"] = "A4"
        self.tools.field["party"][1]["target"]["actor_id"] = "A4"
        await self.tick()
        self.tools.events("hit")
        await self.tick()
        await self.tick()
        await self.tick()
        self.assertEqual(len(self.model.inputs), 1)
        self.assertEqual(len(self.tools.writes), 1)
        self.assertTrue(self.host.pending)
        self.tools.events("player_order")
        self.tools.field["context"]["control_seq"] += 1
        await self.tick()
        self.now = 1.0
        await self.tick()
        self.assertFalse(self.host.pending)
        self.assertEqual(sum(c["tool"] == "get_actor" for c in self.tools.calls), 1)

    async def test_malicious_or_invalid_decision_does_not_expand_binding(self):
        for intent in (dict(MOVE, targets=[A1]), dict(MOVE, context={}), {"action": "debug"},
                       {"action": "cancel"}, {"say": "two\nlines"}, {"action": "gesture", "gesture_id": 23},
                       {"action": "gesture", "gesture_id": 20}, {"action": "gesture", "gesture_id": 60.0}):
            field = deepcopy(RECALL[0][1]["data"])
            field["grants"].append(A1)
            field["abilities"]["gesture_ids"].extend([20, 23])
            await self.make(intent, field=field)
            self.tools.events("hit")
            await self.tick()
            await self.tick()
            self.assertEqual(self.model.inputs[0]["actors"], [A2])
            self.assertFalse(self.outputs("say") or self.tools.writes)
            self.assertEqual(self.outputs("decision"), ["invalid"])

    async def test_walls_and_discovery(self):
        records = []
        for name in ("wall_clear", "wall_hidden"):
            pairs = exchanges(name)
            field = pairs[0][1]["data"]
            await self.make({}, {}, field=field)
            self.tools.page = pairs[2][1]
            await self.tick()
            self.assertEqual(self.tools.calls[1]["arguments"]["after"], 1)
            # Both fixtures start at 320/1000 HP. Only that visible state
            # should trigger an initial evaluation, without a made-up hit.
            self.assertEqual(len(self.model.inputs), 1)
            self.assertEqual(self.model.inputs[0]["events"], [])
            await self.tick()
            self.tools.events("hit")
            await self.tick()
            await self.tick()
            self.assertEqual(len(self.model.inputs), 2)
            records.append((self.model.inputs[:], self.log[:]))
        self.assertEqual(records[0], records[1])
        self.assertEqual(len(self.model.inputs[0]["contacts"]), 1)
        for token in ("context", "request_id", "task_id", "ref", "frames", "candidates", "must_not"):
            self.assertNotIn(f"'{token}'", str(self.model.inputs))
        self.model.answers.append({})
        self.tools.events("lock_changed")
        self.tools.field = changed(self.tools.field, contacts=exchanges("discovered")[1][1]["data"]["contacts"])
        await self.tick()
        self.assertEqual([e["enemy_id"] for e in self.model.inputs[2]["contacts"]], ["E2", "E1"])

    async def test_no_wall_wake_when_healthy(self):
        for name in ("wall_clear", "wall_hidden"):
            pairs = exchanges(name)
            field = deepcopy(pairs[0][1]["data"])
            field["player"]["hp"] = 750
            await self.make(field=field)
            self.tools.page = pairs[2][1]
            await self.tick()
            await self.tick()
            self.assertFalse(self.model.inputs)
            self.assertFalse(self.tools.writes)

    async def test_no_open_contacts_after_narrowing_perception(self):
        await self.make(SAY, {}, field=exchanges("open")[0][1]["data"])
        self.tools.events("hit")
        await self.tick()
        self.tools.field = changed(self.tools.field, perception="party", contacts=[])
        await self.tick()
        self.tools.events("hit")
        await self.tick()
        await self.tick()
        self.assertFalse(self.outputs("say"))
        self.assertEqual(self.model.inputs[1]["contacts"], [])
        self.assertNotIn("unconfirmed", str(self.model.inputs[1]))
        with self.assertRaisesRegex(ValueError, "unexpected contact"):
            await self.make(field=dict(exchanges("open")[0][1]["data"], perception="shared"))
