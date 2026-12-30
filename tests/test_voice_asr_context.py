"""One-pass recognition candidates and an opt-in offline Windows SAPI replay."""
import base64
import json
import math
import os
from pathlib import Path
import sys
import time
import unittest
import wave

from voice import asr
from test_voice_asr import FRAME, QUIET, fake


def encoded(text):
    return base64.b64encode(text.encode("utf8")).decode("ascii")


def sapi(line):
    # Exactly one decoder request per call. An additional round of recognition,
    # even after a low score, will leave this process with no remaining replies.
    peer = ("import base64,sys\n"
            "input()\n"
            "print('ready')\n"
            "line=input()\n"
            "assert line.startswith('?') and base64.b64decode(line[1:],validate=True)\n"
            f"print({line!r})\n")
    return asr._Decoder("sapi", [sys.executable, "-I", "-S", "-u", "-c", peer], {})


class RecognitionCandidates(unittest.TestCase):
    def test_real_order_not_score_order_and_deduplication(self):
        base = "二号别回来"
        extra = ("二好比回来", "二好别回来", "二号比回来")
        body = f".539 0 20 {encoded(base)}|.6 {encoded(base)}"
        body += "".join(f"|{score} {encoded(t)}"
                        for score, t in zip((.50, .541, .49), extra, strict=True))
        d = sapi(body)
        self.addCleanup(d.close)
        self.assertEqual(d.recognize_candidates(FRAME),
                         ((base, .539), (extra[0], .50), (extra[1], .541), (extra[2], .49)))

    def test_no_alternate_rescue_for_silence_or_truncation(self):
        for body in ("-", f".35 0 20 {encoded('停')}|.85 {encoded('挺')}"):
            d = sapi(body)
            self.addCleanup(d.close)
            self.assertEqual(d.recognize_candidates(b""), ())
            self.assertEqual(d.recognize_candidates(FRAME + QUIET * 40 + FRAME), ())

    def test_single_result_and_unscored_backends(self):
        text = "小月乃我"
        d = sapi(f".4 0 20 {encoded(text)}")
        self.addCleanup(d.close)
        self.assertEqual(d.recognize_candidates(FRAME), ((text, .4),))
        for engine in ("sensevoice", "paraformer"):
            d = fake(f"print(json.dumps({text!r}))", engine)
            self.addCleanup(d.close)
            self.assertEqual(d.recognize_candidates(FRAME), (d.recognize(FRAME),))
            self.assertEqual(d.recognize_candidates(FRAME), ((text, None),))

    def test_bound_and_score_validation(self):
        row = encoded("奶我")
        for tail in (f"|nan {row}", f"|-0.3 {row}", f"|1.2 {row}", "|.1 !", f"|.6 {row}" * 5):
            d = sapi(f".41 0 20 {encoded('乃我')}" + tail)
            self.addCleanup(d.close)
            with self.assertRaises(OSError):
                d.recognize_candidates(FRAME)
            self.assertIsNotNone(d.child.poll())
        with self.assertRaises(ValueError):
            asr.load("sapi", context_enabled=1)


@unittest.skipUnless(os.environ.get("ECHO_ASR_CONTEXT") == "1", "local SAPI replay")
class WindowsAlternates(unittest.TestCase):
    def test_context_and_warm_crossover(self):
        root = Path(__file__).resolve().parents[1]
        prompts = {}
        for part in ("samples", "context"):
            prompts.update(json.loads((root / f"tests/fixtures/voice/{part}.json").read_text("utf8")))
        samples = {}
        for key in prompts:
            with wave.open(str(root / "build/voice-context" / (key + ".wav")), "rb") as src:
                self.assertEqual((src.getframerate(), src.getnchannels(), src.getsampwidth()),
                                 (asr.RATE, 1, 2))
                samples[key] = src.readframes(src.getnframes())
        # Reuse the same synthetic microphone input. This tests transcription
        # only. The role/Bridge integration bench measures full action latency.
        engines = []
        for enabled in (False, True):
            d = asr.load("sapi", hotwords=("小月",), context_enabled=enabled)
            self.addCleanup(d.close)
            engines.append(d)
        base, context = engines
        required = ("recall", "team", "wake", "stop_him", "knight", "confirm_lock", "short_lock",
                    "change", "previous", "ignore_wake")
        negative = ("negative", "other", "quoted_stop", "negated_stop", "conditional")
        multiple = 0
        matches = [0, 0]
        for key, pcm in samples.items():
            before, score = base.recognize(pcm)
            rows = context.recognize_candidates(pcm)
            self.assertLessEqual(len(rows), 5)
            self.assertEqual(len(rows), len({text for text, _ in rows}))
            self.assertTrue(all(0 <= c <= 1 for _, c in rows))
            multiple += len(rows) > 1
            matches[0] += before == prompts[key]
            matches[1] += bool(rows and rows[0][0] == prompts[key])
            print(key, "baseline", before == prompts[key], score, "top",
                  bool(rows and rows[0][0] == prompts[key]), [round(c, 3) for _, c in rows])
            if rows and rows[0][1] >= .75:
                self.assertEqual(len(rows), 1)
            if key in required:
                with self.subTest(label=key, sample="full"):
                    self.assertTrue(rows)
                    self.assertEqual(rows[0][0], prompts[key])
                    self.assertGreaterEqual(rows[0][1], .75)
            if key in negative and rows:
                self.assertNotIn(rows[0][0], ("先别管他", "二号回来", "二号停下"))
        self.assertGreater(multiple, 0)
        print("multiple", multiple, "of", len(samples), "matches off/on", matches)
        for gap in (100, 260, 450, 700, 1000, 1800):
            combined = samples["recall"] + bytes(gap * 32) + samples["negative"]
            self.assertEqual(context.recognize_candidates(combined), ())
        methods = [base.recognize, context.recognize_candidates]
        times = [[], []]
        rejected = [0, 0]
        for n in range(30):
            key = ("recall", "team", "wake")[n % 3]
            for i in (n % 2, 1 - n % 2):
                start = time.perf_counter()
                result = methods[i](samples[key])
                times[i].append((time.perf_counter() - start) * 1000)
                top, confidence = (result[0] if result else ("", None)) if i else result
                rejected[i] += top != prompts[key] or confidence is None or confidence < .75
                with self.subTest(label=key, context=bool(i), index=n):
                    self.assertEqual(top, prompts[key])
                    self.assertIsNotNone(confidence)
                    self.assertGreaterEqual(confidence, .75)
        for i, series in enumerate(times):
            series.sort()
            p50, p95 = (series[math.ceil(len(series) * p) - 1] for p in (.5, .95))
            print("context", bool(i), "n", len(series), "misses", rejected[i], "p50_ms", round(p50, 1),
                  "p95_ms", round(p95, 1), "max_ms", round(series[-1], 1))
