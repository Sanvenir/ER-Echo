"""V3 input/output isolation. All devices, recognition and synthesis are simulated."""
import asyncio
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import voice_contract as wire
from voice.capture import Capture, FRAME_BYTES, FRAME_MS, Segmenter, _PCM
from voice.live import Settings, Speech, validate_name
from voice.presentation import Replies, sentences


SILENCE = bytes(FRAME_BYTES)
LOUD = _PCM.pack(*([1200, -1200] * (FRAME_BYTES // 4)))


class Session:
    def __init__(self):
        self.sid = "demo"
        self.events = []
        self.messages = []
        self.input_turn = 0
        self.args = SimpleNamespace(context="off", provider="local", share_transcript=False)
        self.quit = asyncio.Event()
        self.host = SimpleNamespace(epoch=1, feed=self.feed, discard_speech=Mock())
        self.interrupt = Mock()

    def feed(self, message):
        self.messages.append(wire.validate(message))
        return True

    def report(self, kind, data):
        self.events.append((kind, data))


class Decoder:
    def __init__(self):
        self.result = "二号回来"
        self.closed = False

    def recognize(self, pcm):
        return self.result, .99

    def close(self):
        self.closed = True


class FakeCapture:
    def __init__(self, mode, callback, **options):
        self.mode, self.callback, self.options = mode, callback, options
        self.device = options["device"]
        self.generation = 1
        self.closed = self.muted = False

    def start(self):
        self.started_muted = self.muted
        self.emit("muted" if self.muted else "recording")

    def emit(self, kind):
        self.callback(self.generation, kind, b"", wire.now_ms())

    def set_muted(self, state):
        self.muted = state

    def close(self):
        self.closed = True

    def wait_closed(self, timeout):
        return self.closed


class Input(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.console = Session()
        self.decoder = Decoder()
        self.audio = Speech(self.console, Settings(), "ptt", ("dummy",))
        self.addAsyncCleanup(self.audio.close)
        with patch("voice.asr.load", return_value=self.decoder):
            await self.audio.load()
        self.audio.start()

    def send(self):
        now = wire.now_ms()
        self.audio.capture(self.audio.generation, "start", b"", now)
        self.audio.capture(self.audio.generation, "end", LOUD * 5, now)

    async def test_switch_modes_clear_followup_and_text_prevents_reactivation(self):
        a = self.audio
        with patch("voice.capture.Capture", side_effect=AssertionError("real device")):
            self.assertTrue(await a.switch("wake"))
            self.decoder.result = "小月"
            self.send()
            await a.pending
            self.assertGreater(a.gate.until, 0)
            self.assertTrue(await a.switch("open"))
            self.assertEqual(a.gate.until, 0)
            self.assertEqual(a.gate.select("回来", .95, 10, 100)[1], "not_addressed")
            a.mute(True)
            self.assertTrue(await a.switch("text"))
            self.assertTrue(self.decoder.closed)
            self.assertTrue(a.control("/unmute"))
            self.assertTrue(a.muted)
            self.assertFalse(a.control("/replay 1"))
            self.assertFalse(a.control("/resume"))
            self.send()
            self.assertEqual(a.status, "text")
            self.assertFalse([m for m in self.console.messages if m["kind"] == "final"])
            with patch("voice.asr.load", return_value=Decoder()):
                self.assertTrue(await a.switch("ptt"))
            self.assertTrue(a.muted)
            self.assertEqual(a.status, "muted")

    async def test_bad_name_or_provider_cannot_widen_input(self):
        self.console.args.provider = "dsh"
        self.console.args.share_transcript = True
        for mode in ("open", "wake"):
            with self.assertRaises(ValueError):
                self.audio.switch(mode)
        for name in ("二号", "别停下", "", "a", "不回来", "/mute", "x\n"):
            with self.assertRaises(ValueError):
                self.audio.switch("ptt", name=name)
        self.assertEqual(self.audio.describe()["listen"], "ptt")
        self.assertEqual(validate_name("初岚"), "初岚")
        self.console.args.provider = "console"
        self.assertTrue(await self.audio.switch("wake"))

    async def test_continuous_sharing_is_bounded_by_the_initial_choice(self):
        args = self.console.args
        args.listen = "ptt"
        with self.assertRaises(ValueError):
            self.audio.switch("free")  # local commands without sharing
        args.share_transcript = True
        for provider in ("dsh", "mcode", "stdio", "console"):
            args.provider, args.command = provider, "external"
            for mode in ("open", "wake", "free"):
                with self.subTest(provider=provider, mode=mode), self.assertRaises(ValueError):
                    self.audio.switch(mode)
        args.provider, args.command = "console", None
        self.assertTrue(await self.audio.switch("wake"))
        self.assertTrue(await self.audio.switch("open"))
        with self.assertRaises(ValueError):
            self.audio.switch("free")
        args.provider, args.listen = "dsh", "wake"
        self.assertTrue(await self.audio.switch("ptt"))
        self.assertTrue(await self.audio.switch("wake"))
        with self.assertRaises(ValueError):
            self.audio.switch("free")
        args.listen = "free"
        for mode in ("free", "ptt", "wake", "free"):
            self.assertTrue(await self.audio.switch(mode))
        with self.assertRaises(ValueError):
            self.audio.switch("open")

    async def test_free_wav_replay_and_push_to_talk_use_distinct_sources(self):
        from voice_free_noise_trial import pulse
        args = self.console.args
        args.provider, args.share_transcript, args.listen = "dsh", True, "free"
        self.decoder.result = "这里风景真好"
        with (patch("voice.capture.Capture", side_effect=AssertionError("no microphone")),
              patch("voice.live.read_wave", return_value=pulse(260))):
            for mode in ("free", "wake", "ptt"):
                self.assertTrue(await self.audio.switch(mode))
                self.assertTrue(self.audio.control("/replay 1"))
                await self.audio.playback
                await self.audio.pending
        self.assertEqual([m.get("source", m["kind"]) for m in self.console.messages],
                         ["free", "final", "wake", "abort", "ptt", "final"])
        self.assertNotIn("风景", str(self.console.events))

    async def test_f3_can_interrupt_ambient_speech_without_waking_the_role(self):
        a = self.audio
        self.assertTrue(await a.switch("wake"))
        now = wire.now_ms()
        for kind in ("start", "ptt_down", "ptt_start"):
            a.capture(a.generation, kind, b"", now)
        a.capture(a.generation, "end", LOUD * 6, now)
        await a.pending
        self.assertEqual(a.gate.until, 0)
        self.assertEqual(a.mode, "wake")
        self.send()
        await a.pending
        self.assertEqual([m.get("source", m["kind"]) for m in self.console.messages],
                         ["wake", "abort", "ptt", "final", "wake", "abort"])
        self.assertEqual(self.console.messages[3]["text"], "二号回来")
        self.assertEqual([d["source"] for k, d in self.console.events if k == "input"], ["ptt"])

    async def test_echo_and_host_rejection_do_not_extend_a_wake_window(self):
        a = self.audio
        self.assertTrue(await a.switch("wake"))
        a.replies = Mock()
        self.console.barge_in = Mock()
        self.decoder.result = "小月二号回来"
        a.replies.is_echo.return_value = True
        self.send()
        await a.pending
        self.assertEqual(a.gate.until, 0)
        self.assertEqual(self.console.events[-1][1]["state"], "echo")
        a.replies.is_echo.return_value = False
        self.console.host.feed = lambda m: m["kind"] != "final"
        self.send()
        await a.pending
        self.assertEqual(a.gate.until, 0)
        self.assertEqual(self.console.events[-1][1]["state"], "inactive")

    async def test_stale_source_with_reused_generation_does_not_cross_switch(self):
        a = Speech(self.console, Settings(), "ptt")
        with (patch("voice.asr.load", side_effect=lambda *args, **kw: Decoder()),
              patch("voice.capture.Capture", FakeCapture), patch("voice.capture.pressed", return_value=False)):
            try:
                await a.load()
                a.start()
                await asyncio.sleep(0)
                retired = a.mic
                retired.device = 7
                retired.emit("start")
                self.assertTrue(await a.switch("open", name="初岚"))
                await asyncio.sleep(0)
                self.assertTrue(retired.closed)
                self.assertEqual(a.mic.generation, retired.generation)
                self.assertEqual(a.mic.device, 7)
                self.assertTrue(a.mic.options["fresh_start"])
                retired.emit("start")
                retired.emit("offline")
                await asyncio.sleep(0)
                self.assertEqual(a.status, "recording")
                self.assertFalse(self.console.messages)
                a.mute(True)
                self.assertTrue(await a.switch("wake"))
                self.assertTrue(a.mic.started_muted)
                self.assertTrue(await a.switch("text"))
                self.assertIsNone(a.mic)
            finally:
                await a.close()

    async def test_late_recognition_never_binds_new_name(self):
        waiting, go = threading.Event(), threading.Event()

        def slow(pcm):
            waiting.set()
            go.wait(2)
            return "小月二号回来", .98

        self.decoder.recognize = slow
        self.send()
        self.assertTrue(await asyncio.to_thread(waiting.wait, 1))
        newer = Decoder()
        with patch("voice.asr.load", return_value=newer) as load:
            switch = self.audio.switch("wake", name="初岚")
            go.set()
            self.assertTrue(await switch)
            self.assertEqual(load.call_args.kwargs["hotwords"], ("初岚",))
        self.assertTrue(self.decoder.closed)
        self.assertEqual([m["kind"] for m in self.console.messages], ["start", "abort"])
        newer.result = "小月二号回来"
        self.send()
        await self.audio.pending
        self.assertEqual(self.console.events[-1][1]["state"], "not_awake")
        newer.result = "初岚二号回来"
        self.send()
        await self.audio.pending
        self.assertEqual(self.console.messages[-1]["text"], "二号回来")

    async def test_text_preempts_loading_and_failed_restart_stays_text(self):
        waiting, go = threading.Event(), threading.Event()
        newer = Decoder()

        def slow(*a, **kw):
            waiting.set()
            go.wait(2)
            return newer

        with patch("voice.asr.load", side_effect=slow):
            outdated = self.audio.switch("open", name="初岚")
            self.assertTrue(await asyncio.to_thread(waiting.wait, 1))
            latest = self.audio.switch("text")
            go.set()
            self.assertFalse(await outdated)
            self.assertTrue(await latest)
        self.assertTrue(newer.closed)
        with patch("voice.asr.load", side_effect=OSError("secret")):
            self.assertFalse(await self.audio.switch("ptt"))
        self.assertEqual(self.audio.mode, "text")
        self.assertNotIn("secret", str(self.console.events))

    def test_fresh_capture_requires_release_or_silence(self):
        for mode in ("open", "ptt", "wake"):
            # Construction and segmentation only. No worker or device starts.
            c = Capture(mode, lambda *_: None, fresh_start=True)
            gate = c._segmenter
            for _ in range(6):
                self.assertFalse(gate.feed(LOUD, pressed=True))
            for _ in range(13):
                self.assertFalse(gate.feed(SILENCE))
            self.assertEqual([e for _ in range(4) for e in gate.feed(LOUD, pressed=True)],
                             [("start", b"")])
            c.close()

    async def test_virtual_half_hour_open_mix(self):
        self.assertTrue(await self.audio.switch("open"))
        detector = Segmenter("open")
        minute = 60_000 // FRAME_MS
        # 90,000 frames at virtual 20 ms intervals. One addressed and one
        # unaddressed turn per minute, with a click between the two.
        now = 1000
        with patch.object(wire, "now_ms", lambda: now):
            for frame in range(30 * minute):
                phase = frame % minute
                active = 20 <= phase < 30 or 1500 <= phase < 1510
                chunk = LOUD if active or phase == 750 else SILENCE
                for kind, data in detector.feed(chunk):
                    self.decoder.result = "二号回来" if phase < 1000 else "他说二号回来"
                    self.audio.capture(self.audio.generation, kind, data, now)
                    if kind == "end":
                        await self.audio.pending
                now += FRAME_MS
        kinds = [m["kind"] for m in self.console.messages]
        self.assertEqual((kinds.count("start"), kinds.count("final"), kinds.count("abort")), (60, 30, 30))
        self.assertIsNone(self.audio.turn)
        self.assertLessEqual(len(detector._pre), 8)
        self.assertFalse(detector._audio)


class Synth:
    def __init__(self):
        self.requests = []

    def prewarm(self):
        pass

    async def synthesize(self, text, **options):
        self.requests.append((text, options))
        return SILENCE


class Output(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.lines, self.events = [], []
        self.synth = Synth()
        args = SimpleNamespace(tts="silent", mood="auto", voice="base", volume=37, rate=-1,
                               output_device=None, subtitles="console")
        with patch("voice.playback.SapiSynth", return_value=self.synth):
            self.r = Replies("demo", args, self.lines.append,
                             lambda k, data: self.events.append(dict(kind=k, **data)))
        self.addAsyncCleanup(self.r.close)
        self.r.set_epoch(1)

    async def wait(self, **fields):
        async with asyncio.timeout(2):
            while not any(ev.items() >= fields.items() for ev in self.events):
                await asyncio.sleep(.005)

    async def test_punctuation_voice_per_turn_override_and_deliberate_pause(self):
        text = "「等等……」出发！"
        self.assertEqual(sentences(text), ["「等等……」", "出发！"])
        self.r.set_role(voice="Voice A", mood="calm", rate=2, pause_ms=80)
        self.r.say(text, 1)
        await self.wait(turn=1, part=2, status="done")
        self.assertEqual(self.lines, sentences(text))
        played = [ev["at_ms"] for ev in self.events if ev.get("state") == "playing"]
        self.assertGreaterEqual(played[1] - played[0], 75)
        self.assertEqual(self.synth.requests[0][1], dict(voice="Voice A", rate=2, volume=37, mood="calm"))
        self.r.say("快撤！", 1, mood="urgent")
        await self.wait(turn=2, status="done")
        self.assertEqual(self.synth.requests[-1][1]["mood"], "urgent")

    async def test_switch_during_pause_rejects_old_events_and_clears_audio(self):
        r = self.r
        r.set_role(voice="Voice A", pause_ms=120)
        r.say("第一句。不要再播。", 1)
        await self.wait(turn=1, part=1, status="done")
        guard = r.player._echo
        guard.begin(LOUD * 6, "第一句", 1000)
        for t in range(1000, 1080, 20):
            guard.filter_frame(LOUD, t)
        self.assertTrue(r.is_echo("第一句", 1040))
        r.set_role(voice="Voice B")
        self.assertFalse(r.is_echo("第一句", 1040))
        count = len(self.events)
        r.played(wire.event("played", "demo", 1, 1, part=1, status="done"))
        r.state("playing", dict(turn=1, epoch=1, part=2))
        self.assertEqual(len(self.events), count)
        r.say("新角色。", 1)
        await self.wait(turn=2, status="done")
        await asyncio.sleep(.14)
        self.assertEqual(self.lines, ["第一句。", "新角色。"])
        self.assertEqual(self.synth.requests[-1][1]["voice"], "Voice B")

    async def test_quiet_persists_and_text_pause_expires(self):
        self.r.control("/quiet", self.r.interrupt)
        self.r.set_role(voice="Voice B", mood="sad", pause_ms=150)
        self.r.say("收到。过时了。", 1, ttl_ms=40)
        await self.wait(state="expired")
        self.assertTrue(self.r.quiet)
        self.assertFalse(self.synth.requests)
        self.assertEqual(self.lines, ["收到。"])
        self.r.set_role()
        self.assertTrue(self.r.quiet)
        self.assertEqual(self.r.describe()["playback"]["voice"], "base")
        self.assertEqual(self.r.describe()["playback"]["rate"], -1)

    async def test_interrupt_or_epoch_change_while_paused_prevents_next_part(self):
        for turn in (1, 2):
            self.r.say("可以。下一句。", 1, pause_ms=75)
            await self.wait(turn=turn, status="done")
            if turn == 1:
                self.r.interrupt()
            else:
                self.r.set_epoch(2)
            await asyncio.sleep(.1)
        self.assertEqual(self.lines, ["可以。", "可以。"])
        self.assertFalse(self.r.describe()["current"])

    async def test_invalid_parameters_never_switch_profiles(self):
        self.r.set_role(voice="Voice A", pause_ms=100)
        for options in (dict(voice="\n"), dict(pause_ms=True), dict(rate=-11),
                        dict(pause_ms=3001), dict(mood="/command")):
            with self.assertRaises(ValueError):
                self.r.set_role(**options)
        self.assertEqual(self.r.describe()["playback"]["voice"], "Voice A")
        self.assertEqual(self.r.pause_ms, 100)
