"""Real CLI and Bridge, synthetic ACP sessions and a simulated game on loopback."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

import test_voice_integration as integration


# This child deliberately withholds end_turn and sends a valid obsolete reply
# *after* cancellation, or drops the pipe entirely after a partial reply. Only
# the test marker and the fake ACP protocol ever cross the process boundary.
PEER = r"""
import json, sys
from pathlib import Path
fault, marker = sys.argv[1:3]
sid = old = None

def send(**body):
    print(json.dumps(dict(jsonrpc="2.0", **body)), flush=True)

def chunk(text):
    send(method="session/update", params=dict(sessionId=sid,
         update=dict(sessionUpdate="agent_message_chunk", content=dict(type="text", text=text))))

for line in sys.stdin.buffer:
    request = json.loads(line)
    method, p = request["method"], request["params"]
    serial = request.get("id")
    if method == "initialize":
        send(id=serial, result=dict(protocolVersion=1, agentCapabilities={"sessionCapabilities":{"close":{}}}))
    elif method == "session/new":
        sid = str(serial)
        send(id=serial, result=dict(sessionId=sid))
    elif method == "session/prompt":
        data = json.loads(p["prompt"][0]["text"].splitlines()[-1])
        if data["source"] == "review":
            chunk(json.dumps({"say":"review"}))
        else:
            if data["view"].get("tactical"):
                key = next(k for k,v in data["picks"].items() if v.startswith("短时跟随 ["))
                plan = {"pick":key, "offset":[-2,2]}
            else:
                plan = next(i for i in data["view"]["actions"] if i["action"] == "position")
                plan["plan"].update(forward_m=-2, right_m=2)
            output = json.dumps(plan)
            if "绕" in data["text"]:
                chunk(output[:5])
                Path(marker).touch()
                if fault == "disconnect":
                    sys.exit(0)
                old = (serial, output[5:])
                continue
            chunk(output)
        send(id=serial, result={"stopReason":"end_turn"})
    elif method == "session/cancel" and old:
        chunk(old[1])
        send(id=old[0], result={"stopReason":"end_turn"})
        old = None
    elif method == "session/close":
        send(id=serial, result={})
"""


class ContextPressure(unittest.IsolatedAsyncioTestCase):
    async def trial(self, provider, fault, urgent, context):
        with tempfile.TemporaryDirectory(prefix="acp-test-") as td:
            script, marker = Path(td) / "peer.py", Path(td) / "pending"
            script.write_text(PEER, encoding="utf8")
            argv = [sys.executable, "-I", "-B", "-u", "-S", str(script), fault, str(marker)]
            c = integration.TextSession()
            async with c.console(provider=provider, provider_command=argv, extra=("--context", context)):
                sent = {}
                c.state.timing = sent.__setitem__
                await c.line("我要引怪，你在我右后方隔三米跟着")
                await c.event("voice_decision", match=lambda row: row["source"] == "provider")
                previous = await c.command("position", "running", "following")
                await c.line("我引怪，你绕到我右后方跟着")
                await c.event("thinking")
                # Prove the model actually received the second request before
                # interrupting. No sleeps stand in for progress.
                async with asyncio.timeout(4):
                    while not marker.exists():
                        await asyncio.sleep(.01)
                if fault == "disconnect":
                    await c.event("discard", match=lambda reason: reason == "model_error")
                start = time.perf_counter_ns()
                await c.line(urgent)
                if urgent == "停":
                    write = await c.command("cancel", "completed", "cancelled")
                    self.assertEqual(write["cancel_id"], previous["request_id"])
                    original = c.results[previous["request_id"]]
                    original["receipt"]["outcomes"][0].update(state="preempted", code="cancelled")
                    original["receipt"]["revision"] += 1
                    await c.state.send(c.dll, original)
                else:
                    write = await c.command("move")
                    self.assertEqual(write["mode"], "recall")
                elapsed = (sent[write["request_id"]] - start) / 1e6
                self.assertGreaterEqual(elapsed, 0)
                self.assertLess(elapsed, 500)
                await c.line("刚才你做了什么？")
                self.assertEqual(await asyncio.wait_for(c.proc.stdout.readline(), 4), b"review\n")
                await c.event("simulated_audio")
                self.assertTrue(c.commands.empty())
                self.assertEqual(set(sent), {previous["request_id"], write["request_id"]})
                self.assertEqual(sum(e["kind"] == "submit" for e in c.events), 2)
                statuses = [e["data"]["status"] for e in c.events if e["kind"] == "provider_time"]
                interrupted = "failed" if fault == "disconnect" else "cancelled"
                self.assertEqual(statuses, ["returned", interrupted, "returned"])
                self.assertTrue(any(e["kind"] == "voice_decision" and e["data"]["source"] == "local"
                                    for e in c.events))
                return elapsed

    async def test_local_interrupts_without_waiting_for_the_model(self):
        compare = os.environ.get("ECHO_ACP_CONTEXT") == "1"
        for provider in ("dsh", "mcode"):
            for fault in ("slow", "disconnect"):
                for urgent in ("停", "二号回来"):
                    for context in (("off", "on") if compare else ("on",)):
                        with self.subTest(provider=provider, fault=fault, urgent=urgent, context=context):
                            ms = await self.trial(provider, fault, urgent, context)
                            if compare:
                                print(provider, fault, urgent, context, round(ms, 1), flush=True)
