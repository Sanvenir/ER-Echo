"""Voice 07/11. One persistent CLI and real Bridge, a synthetic game on ephemeral ports."""
import asyncio
import os
import sys
from time import perf_counter, perf_counter_ns
import unittest
from unittest.mock import patch

import voice_contract as voice
from agent.role import Role, cast
from agent.stdio import ROOT, Session, _start, _stop, encode
from agent.voice_host import VoiceHost
from bridge.agent_state import POLL_TIMEOUT
from test_bridge_m2_state import result
from test_bridge_traces import DLL, running
from test_role_installed import snapshot


TEAM = tuple(range(1, 11))
# Isolated stand-in for a role. Its only inputs are the public offers and
# evidence. Neither test metadata nor a reference answer crosses the pipe.
PROVIDER = """
import sys
from agent.stdio import encode, history_lines
from voice_contract import loads, respond

for line in sys.stdin.buffer:
    request = loads(line)
    view = request["view"]
    options = view["actions"]
    intent = {}
    if request["source"] == "review" and view["can_speak"]:
        intent = {"say": "".join(history_lines(view["history"]))}
    elif options and options[0]["action"] == "position":
        intent = {"orders": [dict(options[0], slots=[s]) for s in view["slots"]]}
    elif options and options[0]["action"] == "cast":
        slots = sorted({s for a in options if a.get("spell") == options[0]["spell"]
                        for s in a.get("slots", view["slots"])})
        intent = dict(options[0], slots=slots)
    sys.stdout.buffer.write(encode(respond(request, intent)))
    sys.stdout.buffer.flush()
"""


class VoicePressure(unittest.IsolatedAsyncioTestCase):
    async def connect(self, slots):
        self.child = await _start((sys.executable, "-B", "-S", "-c", PROVIDER), ROOT)
        self.addAsyncCleanup(_stop, self.child, graceful=True)
        server, folder = await self.enterAsyncContext(running(slots=slots))
        self.state = server.bridge
        self.state.clock = perf_counter
        self.sent = {}
        self.state.timing = self.sent.__setitem__
        self.dll = DLL()
        await self.dll.connect(server.game_port, contract="1.2")
        self.addAsyncCleanup(self.dll.close)
        with patch.dict(os.environ, ER_ECHO_AGENT_DIR=str(folder)):
            self.session = await self.enterAsyncContext(Session(cwd=ROOT))
        await self.dll.expect_lease(True)
        msg = snapshot(self.dll.session)
        if slots == (1, 2):
            party = msg["frame"]["party"]
            heal = next(a["spells"] for a in party if a["target"]["slot"] == 10)
            for actor in party:
                if actor["target"]["slot"] in slots:
                    actor["spells"] = heal
        await self.state.send(self.dll, msg)

        self.log, self.calls, self.requests = [], [], []
        self.turn = 0
        self.busy = False
        self.host = VoiceHost(Role(slots, "A"), self.call, self.provider, self.emit,
                              sid="pressure", timing=True)
        self.addAsyncCleanup(self.host.close)
        await self.host.start()

    async def provider(self, request):
        self.requests.append(request)
        self.child.stdin.write(encode(request))
        await self.child.stdin.drain()
        return voice.loads(await self.child.stdout.readline())

    def feed(self, text):
        self.turn += 1
        args = ("pressure", self.turn, self.host.epoch)
        self.assertTrue(self.host.feed(voice.event("start", *args, source="text")))
        entered = perf_counter_ns()
        self.assertTrue(self.host.feed(voice.event("final", *args, text=text)))
        return entered

    async def decide(self, text):
        self.feed(text)
        start = len(self.log)
        async with asyncio.timeout(4):
            while not any(kind == "voice_decision" for kind, _ in self.log[start:]):
                await self.host.step()

    async def call(self, tool, **args):
        # Observe overlapping calls instead of hiding them behind a test lock.
        self.assertFalse(self.busy, tool)
        self.busy = True
        self.calls.append((tool, args.get("request_id")))
        try:
            return await self.session(tool, **args)
        finally:
            self.busy = False

    def emit(self, kind, data):
        self.log.append((kind, data))

    async def command(self, tool, *slots):
        msg = await asyncio.wait_for(self.dll.business.get(), 2)
        self.assertEqual(msg["type"], "command")
        call = msg["call"]
        self.assertEqual(call["tool"], tool)
        self.assertEqual(call["arguments"]["targets"],
                         [dict(slot=s, actor_id=f"A{s}") for s in slots])
        return call

    async def test_07_partial_cast_review_is_per_slot_and_read_only(self):
        heal = cast(101, "player")
        await self.connect((1, 2))
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.decide("你们奶我"))
            call = await self.command("cast", 1, 2)
            self.assertEqual(call["arguments"]["spell"], heal["spell"])
            await self.state.send(self.dll, result(call, 1, ("completed", "effect_observed"),
                                                   ("failed", "no_fp")))
        self.assertFalse(self.host.pending)
        reviews = len(self.calls)
        await self.decide("刚刚为什么没奶上")
        reads = [name for name, _ in self.calls[reviews:]]
        self.assertIn("get_history", reads)
        self.assertLessEqual(set(reads), {"get_history", "get_battlefield", "wait_events"})
        initial, request = self.requests
        self.assertEqual([initial["source"], request["source"]], ["player", "review"])
        view = request["view"]
        expected = [dict(slot=1, kind="cast", code="effect_observed"),
                    dict(slot=2, kind="cast", code="no_fp")]
        self.assertEqual(view["result"], expected)
        self.assertEqual(view["history"], [dict(row, age_ms=0) for row in expected])
        self.assertEqual(view["actions"], [])
        wire = (encode(initial) + encode(request)).decode()
        for private in (self.dll.session, call["arguments"]["request_id"], "request_id",
                        "actor_id", "controller_id", "task_id", "同一档案"):
            self.assertNotIn(private, wire)
        with self.assertRaises(ValueError):
            voice.accept(request, voice.respond(request, heal))
        self.assertEqual([v for k, v in self.log if k == "say"],
                         ["1 号的施法记录显示，观察到施法效果。2 号的施法记录显示，FP 不足。"])
        self.assertEqual(list(self.sent), [call["arguments"]["request_id"]])
        self.assertTrue(self.dll.business.empty())

    async def test_11_ten_due_polls_and_urgent_recall_share_one_fifo(self):
        await self.connect(TEAM)
        commands = {}
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.decide("跟着我"))
            for slot in TEAM:
                call = await self.command("position", slot)
                commands[call["arguments"]["request_id"]] = call
                # The next group cannot arrive until Bridge has consumed this reply.
                self.dll.writer.write(encode(result(call, 1, ("running", "following"))))
        self.assertEqual(len(commands), 10)
        self.assertEqual(set(self.host.pending), set(commands))

        # Make all ten queries due at once. The game withholds the result
        # for 500 ms, but the read-only poll must free the FIFO sooner.
        msg = snapshot(self.dll.session, seq=11)
        frame = msg["frame"]
        frame.update(cursor=10, events=[
            dict(seq=i, sample_ms=frame["context"]["sample_ms"], kind="result_changed",
                 subject=None, request_id=key) for i, key in enumerate(commands, 1)])
        await self.state.send(self.dll, msg)
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.host.step())
            query = await asyncio.wait_for(self.dll.business.get(), 2)
            first = query["request_id"]
            self.assertEqual(query, dict(v=2, type="query", session_id=self.dll.session, request_id=first))
            self.assertIn(first, commands)
            self.assertTrue(self.busy)
            entered = self.feed("十号回来")
        self.assertIn(("error", dict(request_id=first, code="unknown_result")), self.log)
        self.assertEqual(set(self.host.pending), set(commands))
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.host.step())
            move = await self.command("move", 10)
            self.assertEqual(move["arguments"]["mode"], "recall")
            await self.state.send(self.dll, result(move, 1, ("completed", "arrived")))
        key = move["arguments"]["request_id"]
        self.assertEqual([(v["source"], v["action"]) for k, v in self.log if k == "voice_decision"],
                         [("provider", "orders"), ("local", "recall")])
        self.assertEqual(len(self.requests), 1)
        wait_ms = (self.sent[key] - entered) / 1e6
        failed, = [v for k, v in self.log if k == "timing" and v["stage"] == "poll" and not v["ok"]]
        # Allow for the Windows monotonic clock tick at the timeout boundary.
        self.assertGreaterEqual(failed["elapsed_ms"], POLL_TIMEOUT * 1000 - 30)
        self.assertGreater(wait_ms, 0)
        self.assertLess(wait_ms, 500, "recall waited for the slow game result")
        if "ER_ECHO_TEST_SAMPLES" in os.environ:
            print(f"synthetic ten-slot poll_ms={failed['elapsed_ms']} "
                  f"final_to_bridge_ms={wait_ms:.3f} timeouts=1")
        self.assertEqual([t for t in self.calls if t[0] in ("get_actor", "move")],
                         [("get_actor", first), ("move", key)])

        # A late result belongs to its original position task. An unsolicited
        # update is cached by the Bridge until Host asks by ID, even after timeout.
        msg = snapshot(self.dll.session, seq=12)
        frame = msg["frame"]
        frame.update(cursor=11, events=[dict(seq=11, sample_ms=frame["context"]["sample_ms"],
                                             kind="result_changed", subject=None, request_id=first)])
        updates = [result(c, 2, ("failed", "interrupted")) for c in commands.values()]
        await asyncio.sleep(max(0, .5 - (perf_counter_ns() - entered) / 1e9))
        await self.state.send(self.dll, *updates, msg)
        for _ in TEAM:
            await self.host.step()
        self.assertFalse(self.host.pending)
        self.assertCountEqual([k for name, k in self.calls if name == "get_actor"],
                              [first, *commands])
        self.assertCountEqual([r["request_id"] for k, r in self.log
                               if k == "receipt" and r["revision"] == 2], commands)
        self.assertEqual(list(self.sent), [*commands, key])
        self.assertEqual([k for name, k in self.calls if name in ("position", "move")],
                         [*commands, key])
        self.assertTrue(self.dll.business.empty())
