"""20 ms generated signals only. No microphone, model or game."""
from math import pi, sin
from random import Random
from threading import Event
import unittest
from unittest.mock import patch

from voice import capture


QUIET = bytes(capture.FRAME_BYTES)
TAIL = [QUIET] * 40


def signal(levels, *, hz=200, harmonic=.35, hiss=0):
    rng = Random(17)
    for i, level in enumerate(levels):
        phase = (2 * pi * hz * n / capture.RATE for n in range(i * 320, (i + 1) * 320))
        yield capture._PCM.pack(*(round(level * (sin(x) + harmonic * sin(2 * x)
                                                   + rng.uniform(-hiss, hiss))) for x in phase))


def gate(**options):
    return capture.Segmenter("open", hands_free=True, free=True,
                             **{"silence_ms": 800, **options})


def feed(seg, frames):
    return [event for frame in frames for event in seg.feed(frame)]


class FreeCapture(unittest.TestCase):
    def test_only_automatic_free_segments_use_the_new_gate(self):
        for mode, auto, free in (("ptt", False, True), ("wake", True, True),
                                 ("open", False, True), ("open", True, 1)):
            with self.assertRaises(ValueError):
                capture.Segmenter(mode, hands_free=auto, free=free)
        for mode in ("open", "wake"):
            frames = list(signal([1200] * 8, harmonic=0))
            legacy = capture.Segmenter(mode, hands_free=True)
            self.assertEqual([k for k, _ in feed(legacy, frames + TAIL)], ["start", "end"])

    def test_quiet_single_syllable_keeps_original_onset_and_pcm(self):
        low = list(signal([225, 295, 340, 320, 225, 150]))
        self.assertTrue(all(capture._rms(f) < 400 for f in low))
        seg = gate()
        self.assertEqual(feed(seg, low[:4]), [])
        self.assertEqual(seg.feed(low[4]), [("start", b"")])
        self.assertEqual(feed(seg, low[5:] + TAIL[:-1]), [])
        quality, end = seg.feed(QUIET)
        self.assertEqual(quality[0], "quality")
        self.assertEqual(quality[1]["active_ms"], 120)
        self.assertEqual(quality[1]["periodic_ms"], 120)
        self.assertEqual(quality[1]["peak_rms"], max(map(capture._rms, low)))
        self.assertEqual(end, ("end", b"".join(low + TAIL)))

    def test_taps_and_short_segments_cannot_be_promoted(self):
        tap = list(signal([900, 2000, 1300, 850]))
        self.assertEqual(feed(gate(), (tap + TAIL) * 2), [])
        self.assertEqual(feed(gate(), tap + tap[:1] + TAIL), [("start", b""), ("abort", b"")])

    def test_stationary_hum_and_broadband_noise_do_not_reach_asr(self):
        rng = Random(3321)
        noise = [capture._PCM.pack(*(rng.randrange(-2100, 2100) for _ in range(320)))
                 for _ in range(70)]
        for frames in (noise, list(signal([900] * 70, hz=115, harmonic=0)),
                       list(signal([290] * 70, hz=240, hiss=.04)),
                       list(signal([900] * 70, hz=115, hiss=.04))):
            events = feed(gate(), frames + TAIL)
            self.assertEqual([k for k, _ in events], ["start", "noise"])
            metrics = events[1][1]
            self.assertEqual(set(metrics), {"active_ms", "periodic_ms", "floor_rms",
                                            "peak_rms", "threshold"})
            self.assertTrue(all(type(v) is int and v >= 0 for v in metrics.values()))

    def test_high_floor_recovers_and_keeps_an_unconfirmed_prefix(self):
        # A 60 ms weak prefix can't meet the 100 ms onset on its own. The
        # following gap is above the fixed energy gate, below the room gate.
        room = list(signal([900] * 500, hz=115, hiss=.04))
        prefix = list(signal([810, 915, 1100]))
        pause = room[:33]
        word = list(signal([1520, 2100, 2500, 2400, 1750, 1250, 1180]))
        pair = prefix + pause + word
        events = feed(gate(), room + pair + room[:90])
        self.assertEqual([k for k, _ in events], ["start", "noise", "start", "quality", "end"])
        self.assertGreater(events[-2][1]["floor_rms"], 400)
        self.assertIn(b"".join(pair), events[-1][1])

    def test_overrun_reconnect_and_return_to_quiet_do_not_send_old_audio(self):
        seg = gate(silence_ms=160, max_ms=600)
        voice = list(signal([1000, 2100, 1700, 1200] * 14))
        self.assertEqual(feed(seg, voice), [("start", b""), ("abort", b"")])
        self.assertEqual(feed(seg, TAIL), [])
        partial = voice[:9]
        self.assertEqual(feed(seg, partial), [("start", b"")])
        self.assertEqual(seg.reset(), [("abort", b"")])
        self.assertEqual(feed(seg, partial + TAIL), [])
        fresh = list(signal([250, 360, 415, 370, 325, 190]))
        events = feed(seg, fresh + TAIL)
        self.assertEqual([k for k, _ in events], ["start", "quality", "end"])
        self.assertNotIn(b"".join(partial), events[-1][1])
        self.assertIn(b"".join(fresh), events[-1][1])

    def test_manual_override_uses_unmodified_held_frames_only(self):
        rows = []
        cap = capture.Capture("open", lambda _, k, d, __: rows.append((k, d)),
                              free=True, hands_free=True, silence_ms=800)
        automatic = list(signal([1400, 1800, 1750, 1200, 950, 2000]))
        held = list(signal([930] * 4, harmonic=0))
        with patch.object(capture, "Microphone") as mic:
            mic.return_value.__enter__.return_value.read.side_effect = [
                *((f, False) for f in TAIL + automatic),
                *((f, True) for f in held),
                *((f, False) for f in automatic + TAIL),
                OSError("end of script")]
            with self.assertRaisesRegex(OSError, "end of script"):
                cap._stream(cap.generation, None, Event())
        self.assertEqual([k for k, _ in rows], ["recording", "start", "ptt_down", "ptt_start", "end"])
        self.assertEqual(rows[-1][1], b"".join(held))
