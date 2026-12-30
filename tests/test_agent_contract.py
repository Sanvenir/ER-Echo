"""M0 wire and tool shapes. Scenario behavior is covered by test_agent_traces."""
import hmac
import json
import unittest
from pathlib import Path

from agent_contract_check import validate


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "docs/agent/v1.schema.json").read_text(encoding="utf-8"))
FIXTURE = json.loads((ROOT / "tests/fixtures/agent/v1.json").read_text(encoding="utf-8"))
TOOLS = {"get_battlefield", "get_actor", "get_abilities", "wait_events", "move", "gesture", "cancel"}


def check(name, value):
    validate({"$defs": SCHEMA["$defs"], "$ref": f"#/$defs/{name}"}, value)


class AgentContractTests(unittest.TestCase):
    def assert_wire(self, direction, message):
        validate(SCHEMA, message)
        check(direction, message)
        other = "fromBridge" if direction == "fromGame" else "fromGame"
        with self.assertRaises(ValueError):
            check(other, message)

    def test_handshake(self):
        self.assertEqual(FIXTURE["contract"], "1.0")
        handshake = FIXTURE["handshake"]
        key = bytes.fromhex(handshake["test_key_hex"])
        self.assertEqual(len(key), 32)
        lines = handshake["lines"]
        self.assertEqual([m["type"] for m in lines], ["hello", "welcome", "ready", "lease"])
        hello, welcome, ready, _ = lines
        session = hello["session_id"]
        for i, message in enumerate(lines):
            self.assert_wire("fromBridge" if i % 2 else "fromGame", message)
            self.assertEqual(message["session_id"], session)
        for role, message in (("bridge", welcome), ("game", ready)):
            text = f"ER-Echo/1.0|{role}|{session}|{welcome['nonce']}"
            self.assertEqual(message["proof"], hmac.digest(key, text.encode("ascii"), "sha256").hex())

    def test_snapshots(self):
        for name, message in FIXTURE["frames"].items():
            with self.subTest(frame=name):
                self.assertEqual(message["type"], "snapshot")
                self.assert_wire("fromGame", message)

    def test_cases(self):
        successes = set()
        names = set()
        for case in FIXTURE["cases"]:
            self.assertNotIn(case["name"], names)
            names.add(case["name"])
            self.assertTrue(case["must_not"].strip())
            self.assertTrue(case["steps"])
            for i, step in enumerate(case["steps"]):
                with self.subTest(case=case["name"], step=i):
                    if set(step) == {"snapshot"}:
                        self.assertIn(step["snapshot"], FIXTURE["frames"])
                    elif set(step) == {"disconnect"}:
                        self.assertIs(step["disconnect"], True)
                    elif set(step) in ({"advance_ms"}, {"withhold_lease_ms"}):
                        delay = next(iter(step.values()))
                        self.assertIs(type(delay), int)
                        self.assertGreaterEqual(delay, 0)
                    elif set(step) == {"receive"}:
                        self.assert_wire("fromGame", step["receive"])
                    else:
                        self.assertEqual(set(step), {"call", "send", "receive", "reply"})
                        self.check_exchange(step)
                        if step["reply"]["ok"]:
                            successes.add(step["call"]["tool"])
        self.assertEqual(successes, TOOLS)

    def check_exchange(self, step):
        call, reply = step["call"], step["reply"]
        tool, args = call["tool"], call["arguments"]
        self.assertIn(tool, TOOLS)
        check("toolCall", call)
        check(tool + "Call", call)
        check(tool + "Input", args)
        check(tool + "Output", reply)
        if tool == "get_actor" and reply["ok"]:
            self.assertIn("actor" if "target" in args else "outcomes", reply["data"])
        if step["send"] is not None:
            self.assert_wire("fromBridge", step["send"])
        self.assertIsInstance(step["receive"], list)
        for message in step["receive"]:
            self.assert_wire("fromGame", message)

    def test_reject_invalid_shapes(self):
        frame = FIXTURE["frames"]["low"]["frame"]
        context, target = frame["context"], frame["grants"][0]
        move = dict(request_id="m", context=context, targets=[target], mode="recall", ttl_ms=100)
        check("moveInput", move)
        for name, value in [
            ("toolCall", {"tool": "debug", "arguments": {}}),
            ("action", {"tool": "get_battlefield", "arguments": {}}),
            ("get_actorInput", {"target": target, "request_id": "m"}),
            ("get_battlefieldOutput", {"ok": True, "data": frame}),
            ("get_abilitiesOutput", {"ok": False, "code": "invalid", "data": {}}),
            ("target", {"slot": 2}),
            ("target", dict(target, slot=True)),
            ("target", dict(target, slot=11)),
            ("context", dict(context, snapshot_seq=2**53)),
            ("moveInput", dict(move, debug=True)),
            ("moveInput", dict(move, ttl_ms=99)),
            ("moveInput", dict(move, ttl_ms=15001)),
            ("moveInput", dict(move, targets=[])),
            ("moveInput", dict(move, targets=[target, target])),
            ("moveInput", dict(move, request_id="bad id")),
            ("position", dict(x=0, y=float("nan"), z=0)),
            ("error", dict(ok=0, code="invalid")),
            ("error", dict(ok=False, code="arbitrary")),
            ("outcome", dict(target=target, state="completed", code="queued")),
            ("outcome", dict(target=target, state="failed", code="arrived")),
            ("outcome", dict(target=target, state="expired", code="player_override")),
        ]:
            with self.subTest(schema=name, value=value), self.assertRaises(ValueError):
                check(name, value)


if __name__ == "__main__":
    unittest.main()
