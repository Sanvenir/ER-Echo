"""V2 end-to-end boundaries. No hardware, model service or microphone required."""
import asyncio
import json
import types
import unittest
from unittest.mock import patch

import test_voice_integration as base
from agent.voice_feedback import Feedback
import voice_contract as wire
from voice.presentation import Replies, sentences
from voice.live import Settings, Speech
from voice.render import SapiSynth


class RapidReceipts(unittest.TestCase):
    def test_coalesce_progress_but_never_delay_terminal_receipt_or_review(self):
        f = Feedback(coalesce=True)
        outcome = dict(state="accepted", code="queued")
        req = types.SimpleNamespace(receipt=dict(outcomes=[outcome]), targets=[dict(slot=2)],
                                    number=1, tool="move")
        f.record(req, query=False, error=False, now=0)
        self.assertIsNone(f.take(30))
        self.assertIn("排队", f.review("执行了吗", 42))
        outcome.update(state="running", code="moving")
        f.record(req, query=True, error=False, now=80)
        self.assertIsNone(f.take(350))
        outcome.update(state="completed", code="arrived")
        f.record(req, query=True, error=False, now=351)
        self.assertEqual(f.take(351), "二号已归队。")
        self.assertIsNone(f.take(600))
        f.begin(f.version)
        outcome.update(state="accepted", code="queued")
        f.record(req, query=False, error=False, now=800)
        self.assertIsNone(f.take(1600))
        self.assertIn("排队", f.review("执行了吗", 1600))
        outcome.update(state="failed", code="unreachable")
        f.record(req, query=True, error=False, now=1610)
        self.assertIn("无法到达", f.take(1610))

    def test_group_does_not_announce_a_partial_arrival_as_final(self):
        f = Feedback(coalesce=True)
        rows = [dict(state="running", code="moving"), dict(state="completed", code="arrived")]
        req = types.SimpleNamespace(receipt=dict(outcomes=rows), targets=[dict(slot=1),dict(slot=2)],
                                    number=1, tool="move")
        f.record(req, query=False, error=False, now=0)
        self.assertIsNone(f.take(750))
        self.assertEqual(f.review("执行了吗", 751), "一号正在归队。二号已归队。")
        rows[0].update(state="completed", code="arrived")
        f.record(req, query=True, error=False, now=770)
        self.assertEqual(f.take(770), "一号、二号已归队。")


class OutputIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_local_receipt_then_question_issues_one_order(self):
        s = base.TextSession()
        async with s.console(provider="local", extra=["--subtitles", "console"]):
            await s.line("二号回来")
            await s.command("move")
            answer = await asyncio.wait_for(s.proc.stdout.readline(), 3)
            self.assertIn("二号已归队", answer.decode())
            await s.line("刚才你做了什么")
            self.assertEqual(answer, await asyncio.wait_for(s.proc.stdout.readline(), 3))
            await s.line("/skip")
            self.assertEqual((await s.event("status"))["output"]["tts"], "off")
            await s.line("/speak")
            self.assertEqual(await s.event("rejected"), "output")
            self.assertTrue(s.commands.empty())
            self.assertFalse(any(e["kind"] == "simulated_audio" for e in s.events))
            self.assertNotIn("二号已归队", json.dumps(s.events, ensure_ascii=False))

    async def test_synthesis_failure_falls_back_no_second_decision(self):
        s = base.TextSession()
        async with s.console(extra=["--tts", "silent", "--voice", "Echo missing voice 73"]):
            await s.line("说两句")
            result = await s.event("played", timeout=10)
            self.assertEqual(result["status"], "failed")
            answer = await asyncio.wait_for(s.proc.stdout.readline(), 2)
            self.assertEqual(answer.decode().strip(), "小心前面。等你准备好再走！")
            await s.line("/quiet")
            self.assertTrue((await s.event("status"))["output"]["quiet"])
            await s.line("二号回来")
            await s.command("move")
            self.assertIn("已归队", (await asyncio.wait_for(s.proc.stdout.readline(), 3)).decode())
            self.assertTrue(s.commands.empty())
            self.assertEqual(sum(e["kind"] == "thinking" for e in s.events), 1)


class Presentation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events, self.lines = [], []
        args = types.SimpleNamespace(tts="silent", volume=70, output_device=None,
                                     rate=0, voice=None, mood="auto", subtitles=None)
        self.r = Replies("demo", args, self.lines.append, self.report)
        self.r.set_epoch(2)
        self.addAsyncCleanup(self.r.close)

    def report(self, kind, data):
        self.events.append(dict(kind=kind, **data))

    async def wait(self, **fields):
        async with asyncio.timeout(3):
            while not any(e.items() >= fields.items() for e in self.events):
                await asyncio.sleep(.005)

    async def test_parts_only_when_playing(self):
        with patch.object(SapiSynth, "synthesize", return_value=bytes(1600)):
            self.r.say("小心！你还好吗？", 2)
            await self.wait(status="done", part=2)
        self.assertEqual(self.lines, ["小心！", "你还好吗？"])
        self.assertEqual([e["mood"] for e in self.events if e.get("state") == "playing"],
                         ["urgent", "calm"])
        self.assertNotIn("小心", json.dumps(self.events, ensure_ascii=False))
        self.assertEqual(len(sentences("小心！" * 50)), 16)

    async def test_barge_and_late_part_cannot_revive(self):
        with patch.object(SapiSynth, "synthesize", return_value=bytes(32000)):
            self.r.say("看这里。第二句。", 2)
            await self.wait(state="playing")
            self.r.interrupt(wire.now_ms())
            self.r.state("playing", dict(turn=1, epoch=2, part=2))
            self.r.played(wire.event("played", "demo", 1, 2, part=1, status="done"))
            await self.wait(state="stopped")
            self.assertGreaterEqual(next(e["barge_ms"] for e in self.events if "barge_ms" in e), 0)
            self.r.set_epoch(3)
            self.r.say("不应出现。", 2)
            self.r.say("新的回答。", 3)
            await self.wait(state="playing", epoch=3)
            self.r.control("/speaker 1", self.r.interrupt)
            await self.wait(status="interrupted", epoch=3)
            self.assertEqual(self.r.describe()["playback"]["device"], 1)
            self.assertEqual(self.lines, ["看这里。", "新的回答。"])

    async def test_cut_during_synthesis_and_volume_control(self):
        async def slow(*args, **kwargs):
            await asyncio.sleep(3)
        with patch.object(SapiSynth, "synthesize", slow):
            self.r.say("上一句。", 2)
            await self.wait(state="synthesizing")
            with self.assertRaises(ValueError):
                self.r.control("/volume 101", self.r.interrupt)
            self.r.control("/volume 10", self.r.interrupt)
            await self.wait(status="interrupted")
            self.assertEqual(self.r.describe()["playback"]["volume"], 10)
            self.assertEqual(self.lines, [])

    async def test_echo_evidence_aborts_before_command_and_wake_window(self):
        received = []

        def feed(message):
            received.append(message["kind"])
            return True

        host = types.SimpleNamespace(feed=feed, epoch=2, discard_speech=lambda: None)
        console = types.SimpleNamespace(args=types.SimpleNamespace(context="on"), input_turn=0,
                                        sid="demo", host=host, quit=asyncio.Event(), replies=self.r,
                                        barge_in=self.r.interrupt, report=self.report)
        speech = Speech(console, Settings(), "wake")
        speech.loop = asyncio.get_running_loop()
        speech.backend = types.SimpleNamespace(
            recognize_candidates=lambda _: (("小月二号回来", .99),), close=lambda: None)
        self.addAsyncCleanup(speech.close)
        with patch.object(self.r, "is_echo", return_value=True):
            speech.capture(0, "start", b"", wire.now_ms())
            speech.capture(0, "end", bytes(8000), wire.now_ms())
            await speech.pending
        self.assertEqual(received, ["start", "abort"])
        self.assertEqual(speech.gate.until, 0)
        self.assertEqual(self.events[-1]["state"], "echo")
