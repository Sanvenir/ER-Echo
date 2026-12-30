"""Deterministic local recognition tests plus opt-in synthetic WAV comparisons."""
import base64
import json
import math
import os
from pathlib import Path
import struct
import sys
import time
import unittest
import wave

from voice import asr


def fake(code, engine="sapi"):
    program = ("import sys,time,json,base64\n"
               "config=json.loads(input())\n"
               "print('ready')\n"
               "for line in sys.stdin.buffer:\n"
               " data=base64.b64decode(line.strip(),validate=True)\n " + code)
    return asr._Decoder(engine, [sys.executable, "-I", "-S", "-u", "-c", program], [])


FRAME = struct.pack("<320h", *([800] * 320))
QUIET = bytes(len(FRAME))


def reply(text, *, confidence=".94", start=0, duration=20):
    encoded = base64.b64encode(text.encode("utf8")).decode("ascii")
    return f"print('{confidence} {start} {duration} {encoded}')"


class OfflineDecoder(unittest.TestCase):
    def test_limits_before_process_start(self):
        for args in (("cloud",), ("sapi", "unused"), ("sensevoice", None),
                     ("paraformer", "relative"), ("sensevoice", Path.cwd()),
                     ("paraformer", "https://invalid.invalid")):
            with self.assertRaises(ValueError):
                asr.load(*args)
        for names in (("a\nb",), (";ls",), ("",), ("小月",) * 17, "小月"):
            with self.assertRaises(ValueError):
                asr.load("sapi", hotwords=names)

    def test_chinese_numbers_and_punctuation_preserved(self):
        phrase = "小月，一号和２号，不要回来。"
        d = fake(reply(phrase))
        self.addCleanup(d.close)
        for bad in (b"a", None, b"\0" * (asr.MAX_BYTES + 2)):
            with self.assertRaises(ValueError):
                d.recognize(bad)
        self.assertEqual(d.recognize(b""), ("", None))
        for _ in range(2):
            self.assertEqual(d.recognize(FRAME), (phrase, .94))
        d.close()
        self.assertFalse(d.thread.is_alive())
        self.assertIsNotNone(d.child.poll())
        with self.assertRaises(OSError):
            d.recognize(FRAME)

    def test_unscored_text_has_no_invented_confidence(self):
        for engine in ("sensevoice", "paraformer"):
            d = fake("print(json.dumps('小月乃我'))", engine)
            self.addCleanup(d.close)
            self.assertEqual(d.recognize(FRAME), ("小月乃我", None))

    def test_do_not_execute_a_high_scoring_fragment(self):
        # A user holds PTT and pauses before correcting themselves. The decoder
        # returns only the first clause, at high confidence.
        d = fake(reply("二号回来", start=100, duration=80))
        self.addCleanup(d.close)
        prefix = QUIET * 5 + FRAME * 4
        self.assertEqual(d.recognize(prefix + QUIET * 100), ("二号回来", .94))
        for gap in (5, 13, 25, 50, 100):
            self.assertEqual(d.recognize(prefix + QUIET * gap + FRAME * 5), ("", None))
        self.assertEqual(d.recognize(FRAME * 9), ("", None))

    def test_unavailable_does_not_retry_or_reuse(self):
        for body in ("sys.exit(1)", "print('bad')", reply("奶我", confidence="nan"),
                     reply("回来", confidence="1.1"), "print('A'*9000)"):
            d = fake(body)
            self.addCleanup(d.close)
            with self.assertRaises(OSError):
                d.recognize(FRAME)
            self.assertIsNotNone(d.child.poll())
            self.assertFalse(d.thread.is_alive())

    def test_hung_child_is_reaped(self):
        d = fake("time.sleep(60)")
        self.addCleanup(d.close)
        with self.assertRaises(TimeoutError):
            d._request(b"AAAA", .05)
        self.assertIsNotNone(d.child.poll())
        self.assertFalse(d.thread.is_alive())


@unittest.skipUnless(os.environ.get("ECHO_ASR_BENCH"), "opt-in local synthetic speech benchmark")
class SyntheticSpeech(unittest.TestCase):
    def test_synthesized_samples(self):
        root = Path(__file__).resolve().parents[1]
        prompts = json.loads((root / "tests/fixtures/voice/samples.json").read_text("utf8"))
        samples = {}
        for key in prompts:
            with wave.open(str(root / "build/voice-samples" / (key + ".wav")), "rb") as f:
                self.assertEqual((f.getframerate(), f.getnchannels(), f.getsampwidth()),
                                 (asr.RATE, 1, 2))
                samples[key] = f.readframes(f.getnframes())
        engine = os.environ["ECHO_ASR_BENCH"]
        model = os.environ.get("ECHO_ASR_MODEL") if engine != "sapi" else None
        begin = time.perf_counter()
        decoder = asr.load(engine, model, hotwords=("小月",))
        self.addCleanup(decoder.close)
        init = round((time.perf_counter() - begin) * 1000)
        times = []
        matches = []
        for key, pcm in samples.items():
            begin = time.perf_counter()
            text, score = decoder.recognize(pcm)
            elapsed = (time.perf_counter() - begin) * 1000
            times.append(elapsed)
            if text == prompts[key]:
                matches.append(key)
            if engine != "sapi":
                self.assertIsNone(score)
            # Only print labels, scores and timings, never recordings or text.
            print(key, "match" if key in matches else "different", score, round(elapsed))
        times.sort()
        p50, p95 = [round(times[math.ceil(len(times) * p) - 1]) for p in (.5, .95)]
        print(engine, "init_ms", init, "matches", len(matches), len(times),
              "p50_ms", p50, "p95_ms", p95, "max_ms", round(times[-1]))
        self.assertTrue({"recall", "team", "wake"} <= set(matches))
        if engine == "sapi":
            for gap in (100, 260, 450, 700, 1000, 1800):
                combined = samples["recall"] + bytes(gap * 32) + samples["negative"]
                text, score = decoder.recognize(combined)
                self.assertFalse(text in ("二号回来", "2号回来") and (score or 0) >= .75)
        decoder.close()
        self.assertIsNotNone(decoder.child.poll())
