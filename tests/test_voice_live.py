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

    def test_wake_timeout_not_extended_by_a_followup(self):
        gate = Gate("wake", Settings())
        self.assertEqual(gate.select("别叫小月回来", .98, 0, 1200)[1], "not_awake")
        self.assertEqual(gate.select("小月", .98, 1300, 2100)[1], "awake")
        self.assertEqual(gate.select("二号回来", .93, 5099, 6200)[0], "二号回来")
        self.assertEqual(gate.select("回来", .93, 6300, 6900)[1], "not_awake")
        self.assertEqual(gate.select("小月，二号 回来！", .93, 7100, 7900)[0], "二号回来")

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
        self.assertEqual(Settings.read(Path("docs/voice/input.json")), Settings())
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"input.json"
            for obj in ({"name":"二号"}, {"name":"第一号"}, {"name":"不要"}, {"name":"他说"},
                        {"name":"全部"}, {"key":"f2"}, {"allow_unscored":"yes"}, {"device":True},
                        {"listen":"open"}, {"share_transcript":True}, {"model":"./external"},
                        {"silence_ms":121}, {"threshold":0}, {"min_confidence":.1}):
                path.write_text(json.dumps(obj), encoding="utf8")
                with self.assertRaises(ValueError, msg=obj):
                    Settings.read(path)
            path.write_text('{"key":"f2","key":"f5"}', encoding="utf8")
            with self.assertRaises(ValueError):
                Settings.read(path)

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
