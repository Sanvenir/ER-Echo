"""Continuous-room audio through the real host with a fake device, ASR and game."""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock, patch

from agent.role import Role
from test_voice_role import VoiceFixture
from test_voice_tactical_host import quiet_field
from voice.action_log import ActionLog
from voice.capture import FRAME_BYTES, Segmenter
from voice.echo import EchoGuard
from voice.live import Settings, Speech
from voice_free_noise_trial import pulse, quiet
from voice_v33.corpus import noise


class RoomAudio(VoiceFixture):
    async def launch(self, *answers):
        await self.begin(*answers, role=Role((2,), "A", tactical=True), field=quiet_field(),
                         local_commands=True, semantic=True, conversation="B",
                         allow_speech_provider=True, spoken_feedback=True)
        self.enterContext(patch("voice.live.wire.now_ms", side_effect=lambda: self.ms))
        self.audio = []
        args = SimpleNamespace(provider="dsh", listen="free", share_transcript=True, asr="sensevoice")
        self.guard = EchoGuard()
        self.console = SimpleNamespace(
            args=args, host=self.host, sid="role", input_turn=0, quit=asyncio.Event(),
            report=lambda k, d: self.audio.append((k, d)), interrupt=Mock(), barge_in=Mock(),
            replies=SimpleNamespace(is_echo=Mock(return_value=False), echo_stats=self.guard.stats))
        self.speech = Speech(self.console, Settings(engine="sensevoice"), "free", ("fake.wav",))
        self.speech.loop = asyncio.get_running_loop()
        self.asr = self.speech.backend = Mock()
        self.asr.recognize.return_value = ("回来", None)
        self.addAsyncCleanup(self.speech.close)
        self.speech.start()

    def send(self, kind, data=b""):
        self.speech.capture(0, kind, data, self.ms)

    def reports(self, state):
        return [d for k, d in self.audio if k == "audio" and d["state"] == state]

    async def utter(self):
        self.send("start")
        self.send("end", b"synthetic")
        await self.speech.pending

    def frames(self, stream):
        s = self.speech
        segment = Segmenter(s.capture_mode, hands_free=True, free=True, silence_ms=s.silence_ms)
        for i in range(0, len(stream), FRAME_BYTES):
            self.now += .020
            for kind, data in segment.feed(stream[i:i + FRAME_BYTES]):
                self.send(kind, data)

    async def test_noise_never_reaches_decoder_even_if_it_would_return_a_move(self):
        await self.launch({"action": "recall"})
        self.frames(noise("fan") + quiet(1000) + noise("wind") + quiet(1000))
        if self.speech.pending:
            await self.speech.pending
        await self.tick(3)
        self.assertTrue(self.reports("noise"))
        self.asr.recognize.assert_not_called()
        self.console.barge_in.assert_not_called()
        self.console.interrupt.assert_not_called()
        self.assertIsNone(self.host._passive)
        self.assertFalse(self.inputs or self.tools.writes or self.reports("quality"))

    async def test_rejected_sound_preserves_pending_answer_and_does_not_stop_output(self):
        answer = asyncio.Future()
        await self.launch(answer)
        self.asr.recognize.side_effect = [("你看得见那边吗", None), ("", None), ("回来", None)]
        await self.utter()
        await self.tick(3)
        self.console.interrupt.reset_mock()
        version = self.host._feedback.version
        self.send("start")
        answer.set_result({"say": "看得见。"})
        await self.tick(3)
        self.assertFalse(self.out("say") or self.tools.writes)
        self.send("noise", {"active_ms": 200})
        await self.utter()
        self.console.replies.is_echo.return_value = True
        await self.utter()
        self.console.replies.is_echo.return_value = False
        self.speech.context = True
        self.asr.recognize_candidates.return_value = (("回来", .55), ("别回来", .51))
        await self.utter()
        await self.tick(4)
        self.assertEqual(self.out("say"), ["看得见。"])
        self.assertEqual(self.host._feedback.version, version)
        self.assertEqual(len(self.inputs), 1)
        self.assertEqual(self.asr.recognize.call_count, 3)
        self.assertFalse(self.tools.writes or self.reports("quality"))
        for state in ("noise", "unrecognized", "echo", "low_confidence"):
            self.assertEqual(len(self.reports(state)), 1)
        self.console.barge_in.assert_not_called()
        self.console.interrupt.assert_not_called()

    async def test_quality_opt_in_does_not_log_text_or_pcm(self):
        await self.launch({})
        metrics = dict(active_ms=180, floor_rms=217, peak_rms=1472, threshold=400,
                       transcript="私人内容", pcm=b"not logged", name="私人设备")
        self.assertTrue(self.speech.control("/audio-stats on"))
        self.guard.begin(bytes(16000), "私人内容", self.ms)
        self.send("start")
        self.advance(.17)
        self.guard.end(self.ms)
        self.advance(.82)
        self.guard.filter_frame(bytes(FRAME_BYTES), self.ms)
        self.send("quality", metrics)
        self.send("end", b"synthetic")
        await self.speech.pending
        self.assertTrue(self.speech.control("/audio-stats off"))
        self.send("start")
        self.send("noise", metrics)
        quality, = self.reports("quality")
        self.assertEqual((quality["turn"], quality["tts_ms"], quality["active_ms"]), (1, 170, 180))
        self.assertFalse({"pcm", "transcript", "name"} & quality.keys())
        self.assertNotIn("私人", str(self.audio))
        row = ActionLog.__new__(ActionLog)._project("audio", quality | metrics)
        self.assertEqual(row, quality)
        self.assertEqual(len(self.reports("accepted")), 1)
        self.assertEqual(self.reports("noise")[0]["turn"], 2)
        self.guard.clear()
        self.assertEqual(self.guard.stats(0, 1000), dict(tts_ms=0, echo_frames=0))

    async def test_buffered_noise_never_becomes_the_next_asr_input(self):
        await self.launch({})
        self.send("start")
        self.send("end", b"first")
        self.send("start")
        self.send("noise", {"active_ms": 140})
        await self.speech.pending
        self.asr.recognize.assert_called_once_with(b"first")
        self.assertIsNone(self.speech.turn)
        self.assertEqual(len(self.reports("noise")), 1)
        self.assertEqual(len(self.reports("accepted")), 1)

    async def test_queued_quality_tracks_the_right_turn_and_obeys_generation(self):
        await self.launch({})
        s = self.speech
        s.control("/audio-stats on")
        for peak in (600, 2100):
            self.send("start")
            s._deliver(s.revision - 1, 0, "noise", {}, self.ms)
            s.capture(1, "noise", {}, self.ms)
            self.send("quality", dict(peak_rms=peak))
            self.send("end", b"synthetic")
        await s.pending
        self.assertEqual([(d["turn"], d["peak_rms"]) for d in self.reports("quality")],
                         [(1, 600), (2, 2100)])
        self.assertFalse(self.reports("noise"))
        await s.switch("ptt")
        self.assertFalse(s.audio_stats or s.control("/audio-stats on"))

    async def test_short_command_uses_model_and_f3_keeps_its_own_source(self):
        await self.launch({})
        self.asr.recognize.return_value = ("停", None)
        await self.utter()
        await self.tick(4)
        self.assertEqual([(r["source"], r["text"]) for r in self.inputs], [("free", "停")])
        self.assertFalse(self.tools.writes)
        self.console.barge_in.assert_not_called()
        self.send("start")
        self.send("ptt_down")
        self.send("ptt_start")
        self.console.barge_in.assert_called_once()
        self.asr.recognize.return_value = ("二号回来", None)
        self.send("end", b"manual")
        await self.speech.pending
        await self.tick(4)
        self.assertEqual([w["tool"] for w in self.tools.writes], ["move"])
        self.assertEqual(self.out("voice_input")[-1]["origin"], "ptt")

    async def test_natural_pause_stays_one_wave_and_negation_reaches_provider(self):
        await self.launch({"action": "recall"})
        self.asr.recognize.return_value = ("二号不要回来", None)
        s = self.speech
        self.assertEqual(s.silence_ms, 800)
        pair = pulse(340) + quiet(660) + pulse(300)
        self.frames(pair + quiet(900))
        await s.pending
        self.advance(.02)
        await self.tick(4)
        self.asr.recognize.assert_called_once()
        self.assertIn(pair, self.asr.recognize.call_args.args[0])
        self.assertEqual([r["text"] for r in self.inputs], ["二号不要回来"])
        self.assertFalse(self.inputs[0]["view"]["actions"] or self.tools.writes)
        s.cfg = Settings(engine="sensevoice", silence_ms=440)
        self.assertEqual(s.silence_ms, 440)
