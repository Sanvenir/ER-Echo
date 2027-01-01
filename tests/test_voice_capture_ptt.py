"""PTT diagnostics with synthetic PCM and a scripted microphone only."""
import struct
from threading import Event
import unittest
from unittest.mock import patch

from voice import capture


def frame(level):
    return struct.pack("<h", level) * (capture.FRAME_BYTES // 2)


def press(*levels):
    # A loud unpressed frame must never affect the segment or its meter.
    return [(frame(n), True) for n in levels] + [(frame(30000), False)]


class PttDiagnostics(unittest.TestCase):
    def stream(self, *streams, mode="ptt", diagnostics=True, **kwargs):
        events, disconnected = [], Event()

        def observe(gen, kind, data, at_ms):
            if kind == "offline":
                disconnected.set()
            if kind in ("ptt", "start", "abort", "end", "ptt_down", "ptt_start"):
                events.append((kind, data))

        mic = self.enterContext(patch.object(capture, "Microphone"))
        read = mic.return_value.__enter__.return_value.read
        cap = capture.Capture(mode, observe, diagnostics=diagnostics, **kwargs)
        try:
            for index, frames in enumerate(streams):
                disconnected.clear()
                read.side_effect = [*frames, OSError("disconnected")]
                if index:
                    cap.resume()
                else:
                    cap.start()
                self.assertTrue(disconnected.wait(2))
        finally:
            cap.close()
            self.assertTrue(cap.wait_closed(2))
        return events

    def test_edges_and_100ms_windows_count_only_held_frames(self):
        events = self.stream(press(900, 800, 700, 600, 400, 100, 200, 300, 350, 150, 90))
        self.assertEqual([k for k, _ in events], ["ptt", "start", "ptt", "ptt", "ptt", "end"])
        rows = [data for k, data in events if k == "ptt"]
        self.assertEqual(rows, [
            dict(phase=phase, peak=peak, raw_peak=peak, threshold=400,
                 held_ms=held, active_ms=active, outcome=outcome)
            for phase, peak, held, active, outcome in (
                ("pressed", 900, 20, 20, ""),
                ("held", 900, 100, 100, ""),
                ("held", 350, 200, 100, ""),
                ("released", 90, 220, 100, "submitted"),
            )
        ])
        self.assertEqual(len(events[-1][1]), capture.FRAME_BYTES * 11)

    def test_filter_uses_post_filter_threshold_and_never_measures_unpressed_audio(self):
        # Half the frame at 1000 and half silent has RMS floor 707.
        half = capture.FRAME_BYTES // 2
        mixed = frame(1000)[:half] + frame(0)[:half]
        with patch.object(capture, "_rms", wraps=capture._rms) as rms:
            events = self.stream([(frame(30000), False)] + press(2000, 2100, 1900, 1200),
                                 threshold=708, frame_filter=lambda pcm, at: mixed)
        self.assertEqual(rms.call_count, 8)
        self.assertTrue(all(call.args[0] != frame(30000) for call in rms.call_args_list))
        self.assertEqual(events[-1], ("ptt", dict(phase="released", peak=707, raw_peak=2100,
                                                  threshold=708, held_ms=80, active_ms=0,
                                                  outcome="quiet")))

    def test_short_taps_and_successive_presses_are_independent(self):
        events = self.stream(press(21) + press(400, 400, 400) + press(400, 400, 400, 400))
        samples = [data for k, data in events if k == "ptt"]
        self.assertEqual([r["phase"] for r in samples], ["pressed", "released"] * 3)
        self.assertEqual([(r["outcome"], r["held_ms"], r["active_ms"]) for r in samples[1::2]],
                         [("quiet", 20, 0), ("short", 60, 60), ("submitted", 80, 80)])
        self.assertEqual([k for k, _ in events if k != "ptt"], ["start", "abort", "start", "end"])

    def test_overrun_rejects_tail_once_and_rearms_only_after_release(self):
        events = self.stream(press(*([500] * 28)) + press(700, 700, 700, 700),
                             max_ms=200, silence_ms=100)
        releases = [r for k, r in events if k == "ptt" and r["outcome"]]
        self.assertEqual([(r["outcome"], r["active_ms"]) for r in releases],
                         [("too_long", 560), ("submitted", 80)])
        self.assertEqual([k for k, _ in events if k != "ptt"], ["start", "abort", "start", "end"])
        self.assertEqual(events[-1], ("end", frame(700) * 4))

    def test_reconnect_discards_interrupted_press_and_ignores_held_tail(self):
        events = self.stream(press(1200, 1200, 1200, 1200)[:-1],
                             press(800, 800, 800, 800) + press(31))
        self.assertEqual([(r["phase"], r["peak"], r["outcome"]) for k, r in events if k == "ptt"],
                         [("pressed", 1200, ""), ("pressed", 31, ""), ("released", 31, "quiet")])
        self.assertEqual([k for k, _ in events if k != "ptt"], ["start"])

    def test_mute_during_read_drops_pending_release_and_submission(self):
        events = []
        frames = iter(press(700, 700, 700, 700))

        def read(cancel):
            pcm, held = next(frames)
            if not held:
                cap.set_muted(True)
            return pcm, held

        def observe(gen, kind, data, at_ms):
            events.append(data["phase"] if kind == "ptt" else kind)
            if kind == "muted":
                cap.close()

        mic = self.enterContext(patch.object(capture, "Microphone"))
        mic.return_value.__enter__.return_value.read.side_effect = read
        cap = capture.Capture("ptt", observe, diagnostics=True)
        self.addCleanup(cap.close)
        cap.start()
        self.assertTrue(cap.wait_closed(2))
        self.assertEqual(events, ["opening", "recording", "pressed", "start", "muted", "closed"])

    def test_not_enabled_or_not_ptt_keeps_original_event_stream(self):
        for mode, enabled in (("ptt", False), ("open", True), ("wake", True)):
            with self.subTest(mode=mode):
                events = self.stream(press(900, 900, 900, 900) + [(frame(0), False)] * 13,
                                     mode=mode, diagnostics=enabled)
                self.assertEqual([k for k, _ in events], ["start", "end"])

    def test_hands_free_push_to_talk_isolated_from_prefix_and_tail(self):
        quiet = [(frame(0), False)] * 13
        speech = [(frame(900), False)] * 7
        for mode in ("open", "wake"):
            with self.subTest(mode=mode):
                events = self.stream(quiet + speech + press(700, 700, 700, 700)
                                     + speech + quiet + speech + quiet,
                                     hands_free=True, mode=mode)
                self.assertEqual([(kind, data) for kind, data in events if kind != "ptt"], [
                    ("start", b""), ("ptt_down", b""), ("ptt_start", b""),
                    ("end", frame(700) * 4), ("start", b""),
                    ("end", frame(900) * 7 + frame(0) * 13)])
                self.assertEqual([data["phase"] for kind, data in events if kind == "ptt"],
                                 ["pressed", "released"])

    def test_hands_free_short_noise_and_echo_never_trigger_recognition(self):
        quiet = [(frame(0), False)] * 13
        tap = [(frame(900), False)] * 4
        reflected = [(frame(800), False)] * 9
        events = self.stream(quiet + tap + quiet + reflected + quiet + press(800, 800, 800, 800)
                             + quiet + tap + [(frame(900), False)] + quiet,
                             mode="open", hands_free=True, diagnostics=False,
                             frame_filter=lambda pcm, _: frame(0) if pcm == frame(800) else pcm)
        self.assertEqual([kind for kind, _ in events], ["ptt_down", "start", "abort"])

    def test_hands_free_held_key_across_reconnect_requires_release(self):
        events = self.stream([(frame(0), False)] + press(800, 800, 800, 800)[:-1],
                             press(900, 900, 900, 900) + press(700, 700, 700, 700),
                             mode="wake", hands_free=True, diagnostics=False)
        self.assertEqual([data for kind, data in events if kind == "end"], [frame(700) * 4])
