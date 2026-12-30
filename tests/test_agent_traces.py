"""Protocol examples as executable expectations, without a game or Bridge."""
import json
from pathlib import Path
import unittest

FIXTURE = Path(__file__).parent / "fixtures" / "agent" / "v1.json"
DATA = json.loads(FIXTURE.read_text(encoding="utf-8"))
CASES = {case["name"]: case["steps"] for case in DATA["cases"]}
WRITES = {"move", "gesture", "cancel"}


def visible(frame, enemy_ids):
    view = {k: v for k, v in frame.items() if k not in ("events", "candidates")}
    contacts = view["contacts"] = []
    for mob in frame["candidates"]:
        if frame["perception"] == "party":
            continue
        if frame["perception"] == "shared" and mob["source"] == "unconfirmed":
            continue
        enemy_id = enemy_ids.setdefault(mob["ref"], f"E{len(enemy_ids)+1}")
        contacts.append(dict(enemy_id=enemy_id,
                             **{k: v for k, v in mob.items() if k != "ref"}))
    return view


def wrong_identity(now, seen):
    if now["session_id"] != seen["session_id"]:
        return "session_changed"
    if now["controller_id"] != seen["controller_id"]:
        return "not_granted"
    if now["world_id"] != seen["world_id"]:
        return "world_changed"
    return None


def blocked(frame, call, history, age):
    args = call["arguments"]
    now, seen = frame["context"], args["context"]
    if len({t["slot"] for t in args["targets"]}) != len(args["targets"]):
        return "invalid"
    if now["control_seq"] != seen["control_seq"] or frame["control"] != "ready":
        return "preempted"
    original = history.get(seen["snapshot_seq"])
    if not original or original["context"] != seen or age > 2000 or age >= args["ttl_ms"]:
        return "stale"
    if any(t not in frame["grants"] or t not in original["grants"] for t in args["targets"]):
        return "not_granted"
    if call["tool"] == "gesture" and args["gesture_id"] not in frame["abilities"]["gesture_ids"]:
        return "unsupported"
    return None


class AgentTraces(unittest.TestCase):
    def check_receipt(self, receipt, submitted, latest):
        key = receipt["request_id"]
        self.assertIn(key, submitted)
        self.assertEqual([r["target"] for r in receipt["outcomes"]],
                         submitted[key]["arguments"]["targets"])
        prior = latest.get(key)
        if prior:
            if receipt["revision"] <= prior["revision"]:
                if receipt["revision"] == prior["revision"]:
                    self.assertEqual(receipt, prior)
                return
            for before, after in zip(prior["outcomes"], receipt["outcomes"]):
                if before["state"] not in ("accepted", "running"):
                    self.assertEqual(before, after)
                if before["state"] == "running":
                    self.assertNotEqual(after["state"], "accepted")
        latest[key] = receipt

    def replay(self, steps):
        submitted, latest, history, rejected = {}, {}, {}, {}
        frame, scope = None, None
        enemy_ids = {}
        for step in steps:
            if "snapshot" in step:
                frame = DATA["frames"][step["snapshot"]]["frame"]
                ctx = frame["context"]
                identity = (ctx["session_id"], ctx["controller_id"], ctx["world_id"])
                if identity != scope:
                    enemy_ids.clear()
                    history.clear()
                    scope = identity
                view = visible(frame, enemy_ids)
                history[ctx["snapshot_seq"]] = frame
                clock = ctx["sample_ms"]
                continue
            if "withhold_lease_ms" in step:
                self.assertGreaterEqual(step["withhold_lease_ms"], 2000)
                clock += step["withhold_lease_ms"]
                continue
            if "advance_ms" in step:
                clock += step["advance_ms"]
                continue
            if "disconnect" in step:
                frame = None
                continue
            if "call" not in step:
                self.assertEqual(step["receive"]["session_id"], ctx["session_id"])
                self.check_receipt(step["receive"]["receipt"], submitted, latest)
                continue
            call, send, replies = step["call"], step["send"], step["receive"]
            tool, args = call["tool"], call["arguments"]
            key = args.get("request_id")
            error = data = outgoing = None
            if frame is None:
                error = "unknown_result" if tool == "get_actor" and key in submitted else "disconnected"
            elif tool in WRITES:
                error = wrong_identity(ctx, args["context"])
                if not error and key in submitted:
                    if submitted[key] != call:
                        error = "id_conflict"
                    elif key in rejected:
                        error = rejected[key]
                    elif key in latest:
                        data = latest[key]
                    else:
                        error = "unknown_result"
                elif not error:
                    error = blocked(frame, call, history, clock - args["context"]["sample_ms"])
                    if not error:
                        if tool == "cancel":
                            self.assertIn(args["cancel_id"], submitted)
                        submitted[key] = call
                        outgoing = {"v": 2, "type": "command", "call": call}
            elif tool == "get_battlefield":
                data = view
            elif tool == "get_abilities":
                data = {k: frame[k] for k in ("context", "perception", "grants", "abilities")}
            elif tool == "get_actor" and key:
                if key not in submitted or wrong_identity(ctx, submitted[key]["arguments"]["context"]):
                    error = "not_found"
                elif key in rejected:
                    error = rejected[key]
                elif key in latest and all(r["state"] not in ("accepted", "running")
                                           for r in latest[key]["outcomes"]):
                    data = latest[key]
                else:
                    outgoing = {"v": 2, "type": "query", "session_id": ctx["session_id"],
                                "request_id": key}
            elif tool == "get_actor":
                actor = next((a for a in frame["party"] if a["target"] == args["target"]), None)
                if actor is None:
                    error = "not_found"
                else:
                    data = {"context": ctx, "actor": actor}
            elif tool == "wait_events":
                if args["session_id"] != ctx["session_id"]:
                    error = "session_changed"
                elif args["world_id"] != ctx["world_id"]:
                    error = "world_changed"
                else:
                    events = [e for e in frame["events"] if e["seq"] > args["after"]]
                    cursor = frame["cursor"]
                    gap = (args["after"] > cursor or len(events) != cursor - args["after"]
                           or any(e["seq"] != args["after"] + n for n, e in enumerate(events, 1)))
                    data = dict(session_id=ctx["session_id"], world_id=ctx["world_id"],
                                cursor=cursor, gap=gap, events=[] if gap else events)
            self.assertEqual(send, outgoing)
            if outgoing:
                if not replies:
                    error = "unknown_result"
                for msg in replies:
                    self.assertEqual(msg["session_id"], ctx["session_id"])
                    if msg["type"] == "rejected":
                        self.assertEqual(msg["request_id"], key)
                        error = msg["error"]["code"]
                        if outgoing["type"] == "command":
                            rejected[key] = error
                    else:
                        self.assertEqual(msg["receipt"]["request_id"], key)
                        self.check_receipt(msg["receipt"], submitted, latest)
                        data = latest[key]
            else:
                self.assertFalse(replies)
            self.assertEqual(step["reply"], {"ok": False, "code": error} if error
                             else {"ok": True, "data": data})

    def test_scenarios(self):
        self.assertEqual(len(CASES), len(DATA["cases"]))
        self.assertTrue({"recall", "partial", "duplicate", "respawn", "world", "disconnect",
                         "manual", "pause", "gap", "late", "scope", "cancel", "lookup",
                         "overflow", "party_only", "open", "wall_clear", "wall_hidden",
                         "lost_final", "old_retry", "interrupt", "lease_lost", "discovered"} <= CASES.keys())
        for name, steps in CASES.items():
            with self.subTest(case=name):
                self.replay(steps)

    def test_control_actor_and_evidence(self):
        start, end = [DATA["frames"][name]["frame"] for name in ("low", "arrived")]
        self.assertEqual(start["party"][0], end["party"][0])
        self.assertEqual(start["party"][1]["target"], end["party"][1]["target"])
        self.assertGreater(start["party"][1]["distance_m"], 3.5)
        self.assertLessEqual(end["party"][1]["distance_m"], 3.5)
        trace = CASES["recall"]
        self.assertEqual(trace[-2]["reply"]["data"]["outcomes"][0]["code"], "arrived")
        cursor = None
        for step in trace:
            if "call" not in step:
                continue
            tool = step["call"]["tool"]
            if tool == "wait_events":
                self.assertEqual(step["call"]["arguments"]["after"], cursor)
            if tool in ("wait_events", "get_battlefield"):
                cursor = step["reply"]["data"]["cursor"]

    def test_lease_timeout_releases_before_renewal(self):
        steps = CASES["lease_lost"]
        expired, renewed = [DATA["frames"][s["snapshot"]]["frame"]
                            for s in steps if s.get("snapshot") in ("inactive", "renewed")]
        self.assertEqual(expired["control"], "inactive")
        self.assertFalse(expired["grants"])
        self.assertGreater(renewed["context"]["control_seq"], expired["context"]["control_seq"])
        self.assertEqual(steps[-2]["reply"]["data"]["outcomes"][0]["code"], "control_lost")

    def test_walls_do_not_change_the_public_trace(self):
        left, right = CASES["wall_clear"], CASES["wall_hidden"]
        self.assertNotEqual(DATA["frames"][left[0]["snapshot"]]["frame"]["candidates"],
                            DATA["frames"][right[0]["snapshot"]]["frame"]["candidates"])
        self.assertEqual(left[1:], right[1:])
        self.assertEqual(len(left[1]["reply"]["data"]["contacts"]), 1)
