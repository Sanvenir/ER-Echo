"""G V1 tests. Never open hardware or require a speech engine."""
import asyncio
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from agent.voice_host import _short
from voice.live import Gate, Settings, Speech, audio_notice, read_wave
import voice_contract as wire


class InputTests(unittest.TestCase):
    def test_alternate_never_opens_or_enlarges_a_wake_window(self):
        gate = Gate("wake", Settings())
        self.assertEqual(gate.hypotheses((("二号回来",.34),("小月二号回来",.41)),1,80),
                         (None,"low_confidence",()))
        self.assertEqual(gate.until,0)
        text,reason,context = gate.hypotheses((("小月别回来",.52),("小月回来",.55)),81,160)
        self.assertEqual((text,reason),("别回来","low_confidence"))
        self.assertEqual(context,(("别回来",.52),("回来",.55)))
        self.assertEqual(gate.until,0)
        self.assertEqual(gate.hypotheses((("小月二号回来",.97),),161,240),
                         ("二号回来","accepted",()))
        self.assertEqual(gate.until,3240)

    def test_unscored_or_unaddressed_never_promotes_other_alternates(self):
        gate = Gate("open",Settings())
        self.assertEqual(gate.hypotheses((("二号回来",None),),1,2), (None,"unscored",()))
        self.assertEqual(gate.hypotheses((),1,2),(None,"unrecognized",()))
        rows = (("有人说二号回来",.91),("二号回来",.94))
        self.assertEqual(gate.hypotheses(rows,1,2),(None,"not_addressed",()))

    def test_wake_timeout_rolls_only_on_an_accepted_primary(self):
        gate = Gate("wake", Settings())
        self.assertEqual(gate.select("别叫小月回来", .98, 0, 1200)[1], "not_awake")
        self.assertEqual(gate.select("小月", .98, 1300, 2100)[1], "awake")
        self.assertEqual(gate.until, 5100)
        self.assertEqual(gate.select("二号回来", .93, 5099, 6200)[0], "二号回来")
        self.assertEqual(gate.select("接下来去哪儿？", .93, 6300, 6900)[0], "接下来去哪儿?")
        for text, score in (("嗯……", .99), ("……", .99), ("小月 /quit", .99), ("再来", .54),
                            ("继续", None), ("啊", .93)):
            gate.select(text, score, 7000, 7400)
            self.assertEqual(gate.until, 9900)
        self.assertEqual(gate.select("回来", .93, 9900, 10500)[1], "not_awake")
        self.assertEqual(gate.select("小月，二号 回来！", .93, 11000, 11800)[0], "二号回来")

    def test_sensevoice_rolling_window_and_explicit_durations(self):
        gate = Gate("wake", Settings(engine="sensevoice"), explicit_sensevoice=True)
        self.assertEqual(gate.select("二号回来", None, 0, 1200)[1], "not_awake")
        self.assertEqual(gate.select("小月", None, 1300, 2100)[1], "awake")
        self.assertEqual(gate.until, 17100)
        self.assertEqual(gate.select("你觉得呢？", None, 17099, 18200)[1], "accepted")
        self.assertEqual(gate.until, 33200)
        self.assertEqual(gate.select("小悦，二号回来", None, 19100, 20000)[1], "unclear_name")
        self.assertEqual(gate.select("继续", None, 33200, 34100)[1], "not_awake")
        for ms in (0, 3000, 60000):
            cfg = Settings(engine="sensevoice", followup_ms=ms)
            gate = Gate("wake", cfg, explicit_sensevoice=True)
            self.assertEqual(gate.select("小月，听得到吗", None, 100, 500)[1], "accepted")
            self.assertEqual(gate.until, 500 + ms)
            self.assertEqual(gate.select("再见", None, gate.until, gate.until + 300)[1], "not_awake")

    def test_free_dialogue_preserves_full_utterance_and_ignores_noise(self):
        gate = Gate("free", Settings(engine="sensevoice"), explicit_sensevoice=True)
        for line in ("今天去哪", "他说二号回来", "先别动", "好", "停"):
            self.assertEqual(gate.select(line, None, 1, 2), (line, "accepted"))
        for line in ("。？！", "嗯……", "啊", "/quit", "小月 /quit", "小月"):
            self.assertIsNone(gate.select(line, None, 1, 2)[0])
        self.assertIsNone(gate.select("回来", .65, 1, 2)[0])
        self.assertEqual(gate.until, 0)

    def test_open_requires_a_direct_address_and_retains_questions(self):
        gate = Gate("open", Settings())
        for text in ("他说二号回来", "如果我说回来", "回来", "请叫小月", "小悦二号回来", "“二号回来”"):
            self.assertIsNone(gate.select(text, .98, 0, 200)[0], text)
        for text in ("二号回来？", "小月，奶我？", "二号不要回来", "小月别回来", "小月？回来"):
            value = gate.select(text, .99, 0, 200)[0]
            self.assertNotIn(_short(value).kind, {"heal", "recall"})
        for text in ("小月，你好", "一、二号回来", "2号奶我", "全队回来", "所有人回来"):
            self.assertTrue(gate.select(text, .92, 1, 230)[0])

    def test_never_execute_a_prefix_or_unscored_unknown(self):
        gate = Gate("ptt", Settings())
        for value, conf in (("", None), ("回来\n", .8), ("回来", .3), ("回来", True),
                            ("回来", float("nan")), ("回来", None), ("/pause", .9),
                            ("回来" + " " * 511, .8), ("小月 /unmute", .9)):
            self.assertIsNone(gate.select(value, conf, 0, 100)[0])
        gate = Gate("ptt", Settings(allow_unscored=True))
        self.assertEqual(gate.select("二号回来", None, 0, 100)[0], "二号回来")

    def test_invalid_settings_do_not_enable_audio(self):
        self.assertEqual(Settings.read(Path("docs/voice/input.json")), Settings(followup_ms=3000, silence_ms=260))
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"input.json"
            for obj in ({"name":"二号"}, {"name":"第一号"}, {"name":"不要"}, {"name":"他说"},
                        {"name":"全部"}, {"key":"f2"}, {"allow_unscored":"yes"}, {"device":True},
                        {"listen":"open"}, {"share_transcript":True}, {"model":"./external"}, {"silence_ms":None},
                        {"silence_ms":121}, {"threshold":0}, {"min_confidence":.1},
                        {"followup_ms":None}, {"followup_ms":60001}, {"followup_ms":True}):
                path.write_text(json.dumps(obj), encoding="utf8")
                with self.assertRaises(ValueError, msg=obj):
                    Settings.read(path)
            path.write_text('{"key":"f2","key":"f5"}', encoding="utf8")
            with self.assertRaises(ValueError):
                Settings.read(path)
            path.write_text('{"followup_ms":60000}', encoding="utf8")
            self.assertEqual(Settings.read(path).followup_ms, 60000)

    def test_wav_never_accepts_truncated_audio(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"sample.wav"
            with wave.open(str(path), "wb") as f:
                f.setparams((1, 2, 16000, 0, "NONE", "NONE"))
                f.writeframes(bytes(6400))
            self.assertEqual(read_wave(path), bytes(6400))
            path.write_bytes(path.read_bytes()[:-8])
            with self.assertRaises(ValueError):
                read_wave(path)


class LocalInput(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.messages, self.events = [], []
        def feed(m):
            self.messages.append(wire.validate(m))
            return True
        self.host = SimpleNamespace(feed=feed, discard_speech=Mock(), epoch=0)
        self.cli = SimpleNamespace(input_turn=0, host=self.host, sid="test", interrupt=Mock(),
                                   quit=asyncio.Event(), args=SimpleNamespace(share_transcript=False),
                                   report=lambda k,d:self.events.append((k,d)))
        self.recognizer = Mock()
        self.recognizer.recognize.return_value = ("二号回来", .99)
        self.voice = Speech(self.cli, Settings(), "open", ("unopened",))
        with patch("voice.asr.load", return_value=self.recognizer):
            await self.voice.load()
        self.addAsyncCleanup(self.voice.close)
        with patch("voice.capture.Capture", side_effect=AssertionError("must not capture")):
            self.voice.start()

    def send(self, gen=0):
        self.voice.capture(gen, "start", b"", wire.now_ms())
        self.voice.capture(gen, "end", bytes(640), wire.now_ms())

    def final(self):
        return [m for m in self.messages if m["kind"]=="final"]

    def pair(self, *, complete=True):
        """A second onset just 140 ms after the first segment's silence cutoff."""
        self.voice.capture(self.voice.generation, "start", b"", 1000)
        self.voice.capture(self.voice.generation, "end", b"first", 1100)
        self.voice.capture(self.voice.generation, "start", b"", 1240)
        if complete:
            self.voice.capture(self.voice.generation, "end", b"second", 1900)

    async def test_wake_continuation_during_decode_preserves_both_onsets(self):
        self.assertTrue(await self.voice.switch("wake"))
        self.recognizer.recognize.side_effect = [("小月", .99), ("接下来去哪", .98)]
        with patch("voice.live.wire.now_ms", return_value=1240) as clock:
            self.pair(complete=False)
            clock.return_value = 1700  # First result arrives while still speaking.
            await self.voice.pending
            clock.return_value = 2100
            self.voice.capture(self.voice.generation, "end", b"second", 2000)
            await self.voice.pending
        self.assertEqual([(m["kind"], m["at_ms"]) for m in self.messages],
                         [("start", 1000), ("abort", 1100), ("start", 1240), ("final", 2000)])
        self.assertEqual([m["text"] for m in self.final()], ["接下来去哪"])

    async def test_free_buffers_one_complete_segment_and_ignores_duplicate_end(self):
        self.cli.args = SimpleNamespace(provider="dsh", listen="free", share_transcript=True)
        self.assertTrue(await self.voice.switch("free"))
        self.recognizer.recognize.side_effect = [("你好", .99), ("今天去哪", .98)]
        with patch("voice.live.wire.now_ms", return_value=1240) as clock:
            self.pair()
            clock.return_value = 2050
            self.voice.capture(self.voice.generation, "end", b"duplicate", 1920)
            self.send(self.voice.generation)  # A third segment cannot replace either.
            await self.voice.pending
        self.assertEqual([m["at_ms"] for m in self.messages], [1000, 1100, 1240, 1900])
        self.assertEqual([m["text"] for m in self.final()], ["你好", "今天去哪"])
        self.assertEqual([c.args[0] for c in self.recognizer.recognize.call_args_list],
                         [b"first", b"second"])

    async def test_echo_cannot_wake_or_extend_through_a_buffered_followup(self):
        self.assertTrue(await self.voice.switch("wake"))
        self.voice.replies = Mock()
        self.cli.barge_in = Mock()
        self.voice.replies.is_echo.side_effect = [True, False, False, True]
        self.recognizer.recognize.side_effect = [("小月", .99), ("回来", .99)] * 2
        for expected in (0, 5100):
            with patch("voice.live.wire.now_ms", return_value=1240) as clock:
                self.pair()
                clock.return_value = 2100
                await self.voice.pending
            self.assertEqual(self.voice.gate.until, expected)
        self.assertFalse(self.final())
        self.assertEqual([c.args[1] for c in self.voice.replies.is_echo.call_args_list],
                         [1000, 1240, 1000, 1240])

    async def test_machine_reset_or_expired_decode_drops_the_buffer(self):
        for action in ("mute", "device", "epoch", "stale", "text"):
            with self.subTest(action=action), patch("voice.live.wire.now_ms", return_value=1240) as clock:
                self.pair()
                clock.return_value = 3000 if action == "stale" else 2000
                if action == "mute":
                    self.voice.mute(True)
                    self.voice.mute(False)
                elif action == "device":
                    self.voice.capture(1, "offline", b"", 2000)
                elif action == "epoch":
                    self.host.epoch += 1
                elif action == "text":
                    self.voice.reset(replacing_with_text=True)
                await self.voice.pending
                self.assertIsNone(self.voice._followup)
                self.assertFalse(self.final())
                self.voice.reset()

    async def test_f3_preempts_decode_and_buffered_sound(self):
        with patch("voice.live.wire.now_ms", return_value=1240) as clock:
            self.pair()
            old = self.voice.pending
            clock.return_value = 2100
            for kind in ("ptt_down", "ptt_start", "end"):
                self.voice.capture(0, kind, b"manual", 2100)
            await self.voice.pending
            self.assertTrue(old.cancelled())
        self.recognizer.recognize.assert_called_once_with(b"manual")
        self.assertEqual([m.get("source", m["kind"]) for m in self.messages],
                         ["open", "abort", "ptt", "final"])

    async def test_abort_discards_only_the_incomplete_followup(self):
        with patch("voice.live.wire.now_ms", return_value=1240):
            self.pair(complete=False)
            self.voice.capture(0, "abort", b"", 1240)
            await self.voice.pending
        self.recognizer.recognize.assert_called_once_with(b"first")
        self.assertEqual([m["kind"] for m in self.messages], ["start", "final"])

    async def test_quick_unmute_does_not_drop_first_fresh_turn(self):
        with patch("voice.live.wire.now_ms", return_value=1240) as clock:
            self.pair()
            clock.return_value = 2100
            self.voice.mute(True)
            self.voice.mute(False)
            self.send()
            await self.voice.pending
        self.recognizer.recognize.assert_called_once_with(bytes(640))
        self.assertEqual([m["kind"] for m in self.messages], ["start", "abort", "start", "final"])

    async def test_zero_window_still_requires_name_on_buffered_speech(self):
        self.assertTrue(await self.voice.switch("wake"))
        self.voice.gate.followup_ms = 0
        self.recognizer.recognize.side_effect = [("小月", .99), ("回来", .99)]
        with patch("voice.live.wire.now_ms", return_value=1240) as clock:
            self.pair()
            clock.return_value = 2100
            await self.voice.pending
        self.assertFalse(self.final())
        self.assertEqual(self.events[-1][1]["state"], "not_awake")

    async def test_background_and_failed_asr_never_become_final(self):
        self.recognizer.recognize.return_value = ("他说二号回来", .99)
        self.send()
        await self.voice.pending
        self.recognizer.recognize.side_effect = OSError("private text")
        self.send()
        await self.voice.pending
        self.assertFalse(self.final())
        self.assertNotIn("private", str(self.events))
        self.cli.interrupt.assert_not_called()

    async def test_turn_identity_and_diagnostics_contain_no_audio_or_text(self):
        self.send()
        await self.voice.pending
        self.assertEqual([m["kind"] for m in self.messages], ["start", "final"])
        self.assertEqual(self.final()[0]["turn"], 1)
        self.assertNotIn("回来", str(self.events))
        # Check the field names exactly. "context" is a public boolean.
        for _, data in self.events:
            self.assertFalse({"text", "pcm", "alternatives", "transcript"} & data.keys())

    async def test_context_single_decode_and_no_hypotheses_in_diagnostics(self):
        records = []
        self.voice.context = True
        self.host.feed = lambda msg,**kw: records.append((msg,kw)) is None
        rows = (("二号别回来",.5),("二号回来",.52))
        self.recognizer.recognize_candidates.return_value = rows
        self.send()
        await self.voice.pending
        self.assertEqual(records[-1][1],dict(alternatives=rows,uncertain=True))
        self.assertEqual(records[-1][0]["text"],"二号别回来")
        self.assertNotIn("回来",str(self.events))
        self.assertNotIn("input",[k for k,_ in self.events])
        diag = next(d for k,d in self.events if k=="audio" and d["state"]=="low_confidence")
        self.assertIsNone(audio_notice(diag))
        self.assertTrue(audio_notice(dict(diag, context=False)))
        self.recognizer.recognize_candidates.return_value = (("二号回来",.98),)
        self.send()
        await self.voice.pending
        self.assertEqual(records[-1][1],{})
        self.assertEqual(self.recognizer.recognize_candidates.call_count,2)
        self.recognizer.recognize.assert_not_called()

    async def test_late_decode_after_mute_epoch_change_and_disconnect(self):
        for change in ("mute", "epoch", "device", "text"):
            done = threading.Event()
            def decode(_):
                done.wait(2)
                return "二号回来", .98
            self.recognizer.recognize.side_effect = decode
            self.send(self.voice.generation)
            await asyncio.sleep(.01)
            if change=="mute":
                self.voice.control("/mute")
                self.voice.control("/unmute")
            elif change=="epoch":
                self.host.epoch += 1
            elif change=="device":
                self.voice.capture(1, "offline", b"", wire.now_ms())
                self.send(0)
            else:
                self.voice.reset()
            done.set()
            await self.voice.pending
            self.assertFalse(self.final(), change)
            self.voice.reset()

    async def test_hotkey_failure_keeps_mic_muted_and_text_usable(self):
        self.voice.key_fault = True
        self.voice.mute(True)
        self.voice.control("/unmute")
        self.send()
        self.assertTrue(self.voice.muted)
        self.assertFalse(self.final())
        self.assertFalse(self.voice.control("/unknown"))
        self.host.discard_speech.assert_called()

    async def test_queued_old_start_cannot_bind_new_epoch(self):
        self.voice._post(0, "start", b"", wire.now_ms())
        self.host.epoch += 1
        self.voice.reset()
        await asyncio.sleep(0)
        self.assertFalse(self.messages)
        self.voice._post(1, "opening", b"", wire.now_ms())
        self.voice._post(1, "recording", b"", wire.now_ms())
        self.voice._post(1, "start", b"", wire.now_ms())
        await asyncio.sleep(0)
        self.assertEqual(len(self.messages), 1)
        self.assertEqual(self.messages[0]["epoch"], 1)
        self.voice.capture(1, "end", bytes(640), wire.now_ms())
        self.voice.mute(True)
        await self.voice.pending
        self.recognizer.recognize.assert_not_called()
