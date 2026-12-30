"""Voice 0.1 replay. Only the test owns time. No device or role host involved."""
import json
from pathlib import Path
import unittest

from voice import FakeAudio, RecognitionSink
from voice_contract import event, identity


EXAMPLES = json.loads((Path(__file__).parent / "fixtures/voice/messages.json").read_text("utf8"))


class Replay(unittest.TestCase):
    def setUp(self):
        self.ms = 0
        self.audio = FakeAudio("demo", clock=lambda: self.ms / 1000)

    def play(self, turn=1, part=1, *, epoch=0, stamp=None, sid="demo"):
        return self.audio.receive(event("play", sid, turn, epoch, part=part, text="回来",
                                        at_ms=self.ms if stamp is None else stamp))

    def stop(self, turn=1, *, epoch=0):
        return self.audio.receive(event("stop", "demo", turn, epoch, at_ms=self.ms))

    def played(self, ms, status="done", *, turn=1, part=1, epoch=0):
        return event("played", "demo", turn, epoch, at_ms=ms, part=part, status=status)

    def begin(self, turn=1, *, epoch=0, source="open", **flags):
        start, = self.audio.begin(turn=turn, epoch=epoch, source=source, **flags)
        self.assertEqual(start, event("start", "demo", turn, epoch, source=source, at_ms=self.ms))
        return identity(start)


class Input(Replay):
    def test_shared_stream_and_playback(self):
        self.ms = 10
        token = self.begin()
        sink: RecognitionSink = self.audio
        self.ms = 12
        self.assertEqual(sink.partial(token, "我要引怪"), [EXAMPLES[1]])
        self.ms = 20
        self.assertEqual(sink.final(token, EXAMPLES[2]["text"]), [EXAMPLES[2]])
        self.ms = 190
        self.assertEqual(self.audio.receive(EXAMPLES[5]), [])
        self.ms = 399
        self.assertEqual(self.audio.advance(), [])
        self.ms = 400
        self.assertEqual(self.audio.advance(), [EXAMPLES[6]])
        self.assertEqual(self.audio.advance(), [])

    def test_capture_sources_and_time(self):
        for n, source in enumerate(("text", "ptt", "wake", "open"), 1):
            self.ms = n * 10
            text = "  刚才我喊救命  "
            args = {} if source == "text" else {"source": source}
            self.assertEqual(self.audio.capture(text, turn=n, epoch=0, **args), [
                event("start", "demo", n, 0, at_ms=self.ms, source=source),
                event("final", "demo", n, 0, at_ms=self.ms, text=text)])
            self.assertEqual(self.audio.capture(text, turn=n, epoch=0), [])
        self.assertEqual(self.audio.capture("回来", turn=2, epoch=0), [])

    def test_mic_gates_and_wake_followup(self):
        a = self.audio
        for source, options in (("ptt", {}), ("open", {"speech": False}), ("wake", {})):
            self.assertEqual(a.begin(source=source, turn=1, epoch=0, **options), [])
        token = self.begin(source="ptt", pressed=True)
        self.assertEqual(a.abort(token), [event("abort", "demo", 1, 0, at_ms=0)])
        token = self.begin(2, source="wake", woken=True)
        self.assertEqual(a.final(token, "二号回来")[0]["text"], "二号回来")
        self.ms = 2999
        a.abort(self.begin(3, source="wake"))
        self.ms = 3000
        self.assertEqual(a.begin(source="wake", turn=4, epoch=0), [])
        a.final(self.begin(4, source="wake", woken=True), "为什么")
        a.set_epoch(1)
        self.assertEqual(a.begin(source="wake", turn=5, epoch=1), [])

    def test_only_live_utterance_can_finish(self):
        a = self.audio
        token = self.begin()
        self.assertEqual(a.begin(turn=2, epoch=0, source="open"), [])
        self.assertEqual(a.capture("回来", turn=2, epoch=0), [])
        for other in (("else", 0, 1), ("demo", 0, True), ("demo", 1, 1), ("demo", 0, 2)):
            self.assertEqual(a.partial(other, "回"), [])
            self.assertEqual(a.abort(other), [])
            self.assertEqual(a.final(other, "回来"), [])
        self.assertEqual(a.final(token, "回来"), [event("final", "demo", 1, 0, at_ms=0, text="回来")])
        newer = self.begin(2)
        self.assertEqual(a.final(token, "回来"), [])
        self.assertEqual(a.partial(token, "回"), [])
        self.assertEqual(a.abort(token), [])
        self.assertEqual(a.abort(newer), [event("abort", "demo", 2, 0, at_ms=0)])
        self.assertEqual(a.final(newer, "回来"), [])

    def test_invalid_input_does_not_interrupt_or_truncate(self):
        a = self.audio
        self.play()
        for text in ("", " ", "回来\n", "回" * 513, None):
            with self.assertRaises(ValueError):
                a.capture(text, turn=1, epoch=1)
        with self.assertRaises(ValueError):
            a.begin(source="ptt", pressed="no", turn=1, epoch=0)
        self.ms = 210
        self.assertEqual(a.advance(), [self.played(210)])
        self.assertEqual(a.final(self.begin(), "回" * 513), [event("abort", "demo", 1, 0, at_ms=210)])
        self.assertEqual(a.final(("demo", 0, 1), "回来"), [])
        self.assertEqual(a.partial(self.begin(2), " "), [event("abort", "demo", 2, 0, at_ms=210)])
        self.assertEqual(a.capture("回" * 512, turn=3, epoch=0)[1]["text"], "回" * 512)

    def test_echo_does_not_trigger_but_user_can_repeat_exact_words(self):
        a = self.audio
        token = self.begin()
        events = a.partial(token, "回") + a.final(token, "回来") + a.final(token, "回来")
        self.assertEqual([m["kind"] for m in events], ["partial", "final"])
        self.play()
        self.ms = 80
        for source in ("ptt", "wake", "open"):
            self.assertEqual(a.begin(turn=2, epoch=0, source=source, echo=True,
                                     pressed=True, woken=True), [])
        self.assertEqual(a.advance(), [])
        self.ms = 180
        new = self.begin(2)
        self.assertEqual(a.advance(), [self.played(180, "interrupted")])
        self.assertEqual(a.final(new, "回来")[0]["text"], "回来")
        self.assertEqual(self.play(part=2), [])
        self.ms = 1000
        self.assertEqual(a.advance(), [])

    def test_mic_loss_and_mute_preserve_text(self):
        a = self.audio
        for n, switch, off in ((1, a.set_microphone, False), (4, a.set_muted, True)):
            token = self.begin(n, source="wake", woken=True)
            a.partial(token, "二号")
            self.assertEqual(switch(off), [event("abort", "demo", n, 0, at_ms=0)])
            self.assertEqual(switch(off), [])
            for source in ("ptt", "wake", "open"):
                self.assertEqual(a.capture("回来", turn=n+1, epoch=0, source=source), [])
            self.assertEqual(a.capture("回来", turn=n+1, epoch=0)[1]["text"], "回来")
            self.assertEqual(switch(not off), [])
            self.assertEqual(a.final(token, "二号回来"), [])
            self.assertEqual(a.final(self.begin(n+2), "停")[0]["text"], "停")


class Playback(Replay):
    def test_barge_timestamp_is_detection_time_even_with_late_poll(self):
        for i in range(90):
            turn = i + 1
            source = ("ptt", "wake", "open")[i % 3]
            self.ms = i * 1000
            self.assertEqual(self.play(turn), [])
            self.assertEqual(self.play(turn, part=2), [])
            self.ms += 125
            token = self.begin(turn, source=source, pressed=True, woken=True)
            self.audio.final(token, "算了，回来")
            expected = [self.played(self.ms, "interrupted", turn=turn, part=p) for p in (1, 2)]
            self.ms += 500
            self.assertEqual(self.audio.advance(), expected)
            self.assertEqual(self.audio.advance(), [])

    def test_all_parts_fifo_once_despite_delayed_poll(self):
        self.assertEqual(self.play(part=2), [])
        for part in range(1, 17):
            self.assertEqual(self.play(part=part), [])
            self.assertEqual(self.play(part=part), [])
        self.ms = 4000
        self.assertEqual(self.audio.advance(), [self.played(210*i, part=i) for i in range(1, 17)])
        self.assertEqual(self.play(part=16), [])
        self.ms = 5000
        self.assertEqual(self.audio.advance(), [])

    def test_done_then_barge_then_late_audio(self):
        self.play()
        self.ms = 210
        self.assertEqual(self.audio.advance(), [self.played(210)])
        self.ms = 350
        self.assertEqual(self.play(part=2), [])
        self.ms = 360
        inputs = self.audio.capture("算了，回来", turn=1, epoch=0)
        self.assertEqual([m["kind"] for m in inputs], ["start", "final"])
        self.assertEqual(self.stop(), [self.played(360, "interrupted", part=2)])
        self.assertEqual(self.stop(), [])
        self.assertEqual(self.play(part=2), [])
        self.assertEqual(self.play(part=3), [])
        self.ms = 1000
        self.assertEqual(self.audio.advance(), [])

    def test_barge_between_parts_and_before_first_delivery(self):
        self.play()
        self.ms = 250
        self.audio.capture("停", turn=10, epoch=0)
        self.assertEqual(self.audio.advance(), [self.played(210)])
        self.assertEqual(self.play(part=2), [])
        self.assertEqual(self.play(2, stamp=249), [])
        self.ms = 500
        self.assertEqual(self.audio.advance(), [])
        self.assertEqual(self.play(3), [])
        self.ms = 710
        self.assertEqual(self.audio.advance(), [self.played(710, turn=3)])

    def test_stop_on_deadline_finishes_only_due_parts(self):
        for part in (1, 2, 3):
            self.play(part=part)
        self.ms = 210
        self.assertEqual(self.stop(), [self.played(210),
                                       self.played(210, "interrupted", part=2),
                                       self.played(210, "interrupted", part=3)])
        self.assertEqual(self.play(part=4), [])
        self.ms = 1000
        self.assertEqual(self.audio.advance(), [])

    def test_stop_before_play_and_late_stop_are_scoped(self):
        self.assertEqual(self.stop(1), [])
        self.assertEqual(self.play(1), [])
        self.ms = 300
        self.assertEqual(self.play(2), [])
        self.ms = 350
        self.assertEqual(self.play(3), [self.played(350, "interrupted", turn=2)])
        self.assertEqual(self.stop(2), [])
        self.assertEqual(self.play(2, part=2), [])
        self.assertEqual(self.stop(4), [])
        self.assertEqual(self.play(4), [])
        self.ms = 600
        self.assertEqual(self.audio.advance(), [self.played(560, turn=3)])

    def test_reject_wrong_identity_shape_order_and_time(self):
        self.ms = 100
        self.play()
        for change in (dict(kind="cancel"), dict(part=17), dict(text="x" * 161),
                       dict(extra=True), dict(turn=True)):
            with self.assertRaises(ValueError):
                self.audio.receive(EXAMPLES[5] | change)
        with self.assertRaises(ValueError):
            self.audio.receive(EXAMPLES[6])
        self.assertEqual(self.play(2, epoch=4, sid="other"), [])
        self.assertEqual(self.play(2, epoch=4, stamp=101), [])
        self.assertEqual(self.play(2, part=2), [])
        self.assertEqual(self.play(part=2, stamp=99), [])
        self.ms = 700
        self.assertEqual(self.audio.advance(), [self.played(310)])
        self.ms = 699
        with self.assertRaises(ValueError):
            self.audio.advance()

    def test_epoch_invalidates_live_input_output_and_late_callbacks(self):
        a = self.audio
        token = self.begin()
        self.play()
        self.ms = 75
        self.assertEqual(a.set_epoch(1), [self.played(75, "interrupted")])
        self.assertEqual(a.set_epoch(0), [])
        self.assertEqual(a.final(token, "打这个"), [])
        self.assertEqual(a.capture("回来", turn=2, epoch=0), [])
        self.assertEqual(self.play(99), [])
        self.assertEqual(self.play(2, epoch=1), [])
        self.assertEqual(self.stop(2, epoch=0), [])
        self.ms = 100
        self.assertEqual(a.capture("回来", turn=2, epoch=2)[0]["epoch"], 2)
        self.assertEqual(a.advance(), [self.played(100, "interrupted", turn=2, epoch=1)])
        token = self.begin(3, epoch=2)
        self.assertEqual(self.play(3, epoch=3), [])
        self.assertEqual(a.final(token, "停"), [])
        self.ms = 500
        self.assertEqual(a.advance(), [self.played(310, turn=3, epoch=3)])

    def test_tts_outage_recovery_and_text_fallback(self):
        a = self.audio
        self.play()
        self.play(part=2)
        self.ms = 230
        self.assertEqual(a.set_speaker(False), [self.played(210), self.played(230, "failed", part=2)])
        self.assertEqual(a.set_speaker(False), [])
        self.assertEqual(self.play(2), [self.played(230, "failed", turn=2)])
        self.assertEqual(self.play(2), [])
        a.set_microphone(False)
        self.assertEqual(a.capture("回来", turn=1, epoch=0)[1]["text"], "回来")
        self.ms = 350
        self.assertEqual(a.set_speaker(True), [])
        self.assertEqual(self.play(2, part=2), [])
        self.assertEqual(self.play(3, stamp=300), [])
        self.ms = 600
        self.assertEqual(self.play(4), [])
        self.ms = 900
        self.assertEqual(a.advance(), [self.played(810, turn=4)])

    def test_close_is_terminal_reconnect_uses_new_sid(self):
        a = self.audio
        token = self.begin()
        self.play()
        self.ms = 50
        self.assertEqual(a.close(), [self.played(50, "interrupted")])
        self.assertEqual(a.close(), [])
        self.assertEqual(self.play(2, epoch=1), [])
        self.assertEqual(a.capture("回来", turn=2, epoch=1), [])
        self.assertEqual(a.final(token, "停"), [])
        b = FakeAudio("other", clock=lambda: 1)
        start, = b.begin(turn=1, epoch=0, source="open")
        self.assertEqual(b.final(token, "回来"), [])
        self.assertEqual(b.receive(EXAMPLES[5]), [])
        self.assertEqual(b.final(identity(start), "新的话")[0]["sid"], "other")
        self.assertEqual(b.close(), [])
