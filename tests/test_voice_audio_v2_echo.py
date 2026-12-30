"""Deterministic room tests. Optional --sapi uses only in-memory synthesis."""
from array import array
import asyncio
import math
import random
import sys
import time
import unittest
from unittest.mock import patch

from voice.capture import FRAME_BYTES, FRAME_MS, RATE, Segmenter, _PCM
from voice.echo import EchoGuard


SIZE = FRAME_BYTES // 2
REFLECTIONS = ((0, .58), (127, .30), (296, -.19), (513, .125))
STANDARD = {
    "linear": {},
    "three reflections": dict(paths=REFLECTIONS),
    "hard clipping": dict(shape="hard"),
    "soft saturation": dict(shape="soft"),
    "+300 ppm": dict(ppm=300),
    "-500 ppm": dict(ppm=-500),
}
SPEAKERS = {
    "quiet overlap": dict(mix=.14),
    "overlap": dict(mix=.8),
    "strong overlap + reflections": dict(mix=1.4, paths=REFLECTIONS),
}
STRESS = {
    "reflections + soft + drift": dict(shape="soft", paths=REFLECTIONS, ppm=300),
    "reflections + hard + drift": dict(shape="hard", paths=REFLECTIONS, ppm=300),
    "reflections + noise + drift": dict(noise=200, paths=REFLECTIONS, ppm=-100),
}


def room(source, other, *, paths=((0, 1),), shape="linear", ppm=0, noise=0, mix=0):
    """83.56 ms direct delay, linear sample-clock error, independent talk at 400 ms."""
    guard, vad = EchoGuard(), Segmenter("open")
    guard.begin(source.tobytes(), "二号回来。", 1000)
    delay = 1337
    rng = random.Random(2026)
    elapsed, edges = [], []

    def reference(k):
        i = math.floor(k)
        if not 0 <= i < len(source) - 1:
            return 0
        return source[i] + (k - i) * (source[i+1] - source[i])

    end = max(len(source) + delay, 6400 + len(other) if mix else 0)
    for offset in range(0, end + RATE // 2, SIZE):
        samples = []
        for i in range(offset, offset + SIZE):
            k = (i - delay) * (1 - ppm / 1_000_000)
            y = sum(g * reference(k - d) for d, g in paths)
            if shape == "hard":
                y = max(-1700, min(1700, y))
            elif shape == "soft":
                y = 2400 * math.tanh(y / 2200)
            y += rng.randint(-noise, noise)
            if 0 <= i - 6400 < len(other):
                y += mix * other[i - 6400]
            samples.append(max(-32768, min(32767, round(y))))

        raw = _PCM.pack(*samples)
        at_ms = 1000 + FRAME_MS + offset * 1000 // RATE
        before = time.perf_counter()
        clean = guard.filter_frame(raw, at_ms)
        elapsed.append((time.perf_counter() - before) * 1000)
        edges.extend((at_ms, kind) for kind, _ in vad.feed(clean))

    start = next((t for t, kind in edges if kind == "start"), 1480)
    verdicts = {text: guard.is_echo(text, start)
                for text in ("二号回来", "回来", "二号保护我", "二号回来，改成保护我")}
    return edges, verdicts, elapsed


def broadband():
    rng = random.Random(100)

    def signal(n):
        return array("h", (rng.randint(-6000, 6000) for _ in range(n * SIZE)))

    return signal(60), signal(18)


class Room(unittest.TestCase):
    def test_second_gate_uses_acoustic_evidence_even_when_vad_has_started(self):
        # Both recordings contain independently generated diffuse energy and
        # trigger VAD. Only the room response follows the playback envelope.
        for reflected in (True, False):
            with self.subTest(room=reflected):
                rng = random.Random(403)
                source, captured = [], []
                envelope = (.12, .22, .31, .49, .88, 1, .72, .54, .31, .23, .14, .18)
                for i, gain in enumerate(envelope):
                    samples = [int(rng.randint(-7000, 7000) * gain) for _ in range(SIZE)]
                    source.append(_PCM.pack(*samples))
                    extra = gain if reflected else int(4 <= i <= 9)
                    captured.append(_PCM.pack(*(int(x * .55 + rng.randint(-1700, 1700) * extra)
                                                for x in samples)))
                guard, vad = EchoGuard(), Segmenter("open")
                guard.begin(b"".join(source), "二号回来。", 1000)
                starts = []
                for i, frame in enumerate(captured):
                    at_ms = 1120 + i * FRAME_MS
                    filtered = guard.filter_frame(frame, at_ms)
                    starts.extend(at_ms for kind, _ in vad.feed(filtered) if kind == "start")
                self.assertEqual(len(starts), 1)
                self.assertEqual(guard.is_echo("二号回来", starts[0]), reflected)
                self.assertFalse(guard.is_echo("回来", starts[0]))
                self.assertFalse(guard.is_echo("二号回来，改成保护我", starts[0]))

    def test_single_impairments_do_not_create_utterances(self):
        source, other = broadband()
        for name, options in STANDARD.items():
            with self.subTest(name=name):
                edges, verdicts, _ = room(source, other, **options)
                self.assertEqual(edges, [])
                self.assertTrue(verdicts["二号回来"])
                self.assertFalse(verdicts["二号保护我"])
                self.assertFalse(verdicts["二号回来，改成保护我"])

    def test_same_or_partially_matching_words_do_not_veto_overlapping_speech(self):
        source, other = broadband()
        for name, options in SPEAKERS.items():
            with self.subTest(name=name):
                edges, verdicts, _ = room(source, other, **options)
                self.assertEqual([k for _, k in edges], ["start", "end"])
                self.assertEqual(edges[0][0], 1460)
                self.assertFalse(any(verdicts.values()))

    def test_combined_distortion_with_and_without_another_speaker(self):
        source, other = broadband()
        # Make the numerical regression independent of unrelated machine
        # load. The standalone --sapi trial also exercises real deadlines.
        with patch("voice.echo.perf_counter", return_value=0.):
            for name, options in STRESS.items():
                with self.subTest(name=name):
                    edges, verdicts, _ = room(source, other, **options)
                    self.assertEqual(edges, [])
                    self.assertTrue(verdicts["二号回来"])
                    edges, verdicts, _ = room(source, other, mix=.8, **options)
                    self.assertEqual([k for _, k in edges], ["start", "end"])
                    self.assertFalse(any(verdicts.values()))

    def test_budget_expiry_passes_player_audio_without_searching_old_references(self):
        guard = EchoGuard()
        source, other = broadband()
        for at in (0, 10, 20):
            guard.begin(source.tobytes(), "二号回来", at)
        independent = other.tobytes()[:FRAME_BYTES]
        with patch("voice.echo.perf_counter", side_effect=(0., .015)):
            self.assertEqual(guard.filter_frame(independent, 500), independent)
        self.assertFalse(guard.is_echo("回来", 500))


async def report():
    from voice.render import SapiSynth

    synth = SapiSynth()

    async def line(text):
        pcm = await synth.synthesize(text, voice=None, volume=100, rate=0, mood="neutral")
        if not pcm:
            raise RuntimeError("Chinese synthesis unavailable")
        return array("h", pcm)

    try:
        reference = await line("二号回来")
        overlap = await line("二号保护我")
    finally:
        await synth.close()

    failures = []
    overlap_stress = {f"{name} + overlap": dict(options, mix=.8)
                      for name, options in STRESS.items()}
    for tag, pair in (("broadband", broadband()), ("sapi", (reference, overlap))):
        for name, options in (STANDARD | SPEAKERS | STRESS | overlap_stress).items():
            edges, verdicts, times = room(*pair, **options)
            p95 = sorted(times)[math.ceil(.95 * len(times)) - 1]
            print(tag, name, "edges", edges, "echo", verdicts["二号回来"],
                  "ms P95 / max", round(p95, 2), round(max(times), 2))
            if options.get("mix"):
                ok = [kind for _, kind in edges] == ["start", "end"] and not any(verdicts.values())
            else:
                ok = not edges and verdicts["二号回来"]
            if not ok:
                failures.append((tag, name))
    if failures:
        raise AssertionError(failures)


async def overlap_asr():
    """Local SAPI to SAPI. Never open a capture or playback device."""
    from voice import asr
    from voice.live import Gate, Settings
    from voice.render import SapiSynth

    line = "二号已归队。"
    synth = SapiSynth()
    try:
        pcm = await synth.synthesize(line, voice=None, volume=60, rate=0, mood="neutral")
        talk = {text: array("h", await synth.synthesize(
            text, voice=None, volume=100, rate=0, mood="neutral"))
            for text in ("全体回来", "二号回来", "刚才你做了什么")}
    finally:
        await synth.close()
    ref = array("h", pcm)
    gate = Gate("ptt", Settings())
    decoder = asr.load("sapi", hotwords=(gate.config.name,), context_enabled=True, feedback=True)

    def trial(expected, samples, delay):
        guard, vad = EchoGuard(), Segmenter("ptt")
        guard.begin(pcm, line, 1000)
        end = len(ref)
        onset = None
        results = []
        begin = 24 * SIZE

        def echo(k):
            return ref[k] if 0 <= k < end else 0

        # Player presses the key 480 ms into playback. The two reflected
        # paths continue to reach the microphone after the driver stops.
        for n in range(0, begin + len(samples) + 2*SIZE, SIZE):
            frame = array("h")
            for i in range(n, n + SIZE):
                j = i - delay * RATE // 1000
                y = .4*echo(j) + .15*echo(j-127) - .1*echo(j-295)
                if 0 <= i-begin < len(samples):
                    y += .7*samples[i-begin]
                frame.append(max(-32768, min(32767, round(y))))
            at = 1000 + n*1000//RATE + FRAME_MS
            pressed = begin <= n < begin + len(samples)
            filtered = guard.filter_frame(frame.tobytes(), at)
            for kind, data in vad.feed(filtered, pressed=pressed):
                if kind == "start":
                    assert onset is None
                    onset = at
                    end = min(end, n + SIZE + RATE//100)  # 10 ms driver reset
                    guard.end(at + 10)
                else:
                    assert kind == "end" and onset is not None
                    rows = decoder.recognize_candidates(data)
                    assert rows and not guard.is_echo(rows[0][0], onset)
                    text, reason, _ = gate.hypotheses(rows, onset, at)
                    print(expected, delay, reason, rows[0][1], text == expected)
                    results.append((text, reason))
        assert results == [(expected, "accepted")], (expected, delay, results)

    try:
        for expected, samples in talk.items():
            for delay in (80, 110, 160):
                trial(expected, samples, delay)
    finally:
        decoder.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--sapi"]:
        asyncio.run(report())
    elif sys.argv[1:] == ["--sapi-asr"]:
        asyncio.run(overlap_asr())
    else:
        unittest.main()
