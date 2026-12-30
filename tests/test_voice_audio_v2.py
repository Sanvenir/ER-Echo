"""Local Voice 0.1 output tests. No test opens a physical audio device."""
import asyncio
import ctypes
import random
import threading
import unittest
from unittest.mock import patch

import voice_contract as wire
from voice.capture import FRAME_BYTES, _Header, _PCM, Segmenter
from voice.echo import EchoGuard
from voice.playback import Playback, SapiSynth, SilentSink, WaveOut, output_devices
from voice.render import MAX_PCM


def play(turn=1, part=1, *, sid="demo", epoch=0, at_ms=None):
    return wire.event("play", sid, turn, epoch, text="回来。", part=part, at_ms=at_ms)


def noise(seed=2, frames=16, peak=8000):
    rng = random.Random(seed)
    return b"".join(_PCM.pack(*(rng.randint(-peak, peak) for _ in range(320)))
                    for _ in range(frames))


class Synth:
    def __init__(self, pcm=noise(frames=2)):
        self.calls, self.closed = [], False
        self.pcm = pcm

    async def synthesize(self, text, **options):
        self.calls.append((text, options))
        return self.pcm

    async def close(self):
        self.closed = True


class ControlledSapi(SapiSynth):
    """Block the first exchange after delivery to a simulated worker."""

    def __init__(self):
        super().__init__()
        self.commands = []
        self.started = asyncio.Event()
        self.resume = asyncio.Event()
        self.cancelled = False

    async def _request(self, *, sent=None, **data):
        async with self._lock:
            value = data.get("text", "prewarm")
            self.commands.append(value)
            if sent is not None:
                sent.set()
            if len(self.commands) == 1:
                self.started.set()
                try:
                    await self.resume.wait()
                except asyncio.CancelledError:
                    self.cancelled = True
                    raise
            return bytes(FRAME_BYTES) if value == "new" else b"old!"

    async def phrase(self, text):
        return await self.synthesize(text, voice=None, rate=0, volume=70, mood="neutral")


class Warmup(unittest.IsolatedAsyncioTestCase):
    async def test_default_starts_before_first_phrase_and_survives_replacement(self):
        synth = ControlledSapi()
        reports = asyncio.Queue()
        with patch("voice.playback.SapiSynth", return_value=synth):
            p = Playback("demo", reports.put_nowait, sink=SilentSink())
        self.addAsyncCleanup(p.close)
        await asyncio.wait_for(synth.started.wait(), 1)
        p.receive(play())
        await asyncio.sleep(.01)
        p.receive(dict(play(2), text="new"))
        self.assertEqual((await asyncio.wait_for(reports.get(), 1))["status"], "interrupted")
        self.assertFalse(synth.cancelled)
        synth.resume.set()
        self.assertEqual((await asyncio.wait_for(reports.get(), 1))["status"], "done")
        self.assertEqual(synth.commands, ["prewarm", "new"])

    async def test_cancelled_reply_drains_but_queued_phrase_is_never_written(self):
        synth = ControlledSapi()
        self.addAsyncCleanup(synth.close)
        first = asyncio.create_task(synth.phrase("first"))
        await asyncio.wait_for(synth.started.wait(), 1)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        queued = asyncio.create_task(synth.phrase("queued"))
        await asyncio.sleep(.01)
        queued.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await queued
        synth.resume.set()
        self.assertEqual(await synth.phrase("new"), bytes(FRAME_BYTES))
        self.assertFalse(synth.cancelled)
        self.assertEqual(synth.commands, ["first", "new"])

    async def test_overdue_reply_does_not_block_next_phrase(self):
        synth = ControlledSapi()
        self.addAsyncCleanup(synth.close)
        old = asyncio.create_task(synth.phrase("old"))
        await asyncio.wait_for(synth.started.wait(), 1)
        old.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await old
        answer = await asyncio.wait_for(synth.phrase("new"), 1)
        self.assertTrue(synth.cancelled)
        self.assertEqual(answer, bytes(FRAME_BYTES))

    async def test_injected_synth_is_not_started_and_close_cancels_pending_warmup(self):
        synth = ControlledSapi()
        p = Playback("demo", lambda m: None, sink=SilentSink(), synth=synth)
        self.assertIsNone(synth._warming)
        synth.prewarm()
        await asyncio.wait_for(synth.started.wait(), 1)
        await p.close()
        self.assertTrue(synth.cancelled)
        self.assertIsNone(synth._warming)


class Queue(unittest.IsolatedAsyncioTestCase):
    def create(self, synth=None, sink=None, **opts):
        self.events = asyncio.Queue()
        self.states = asyncio.Queue()
        self.callbacks = []

        def report(message):
            self.callbacks.append(threading.get_ident())
            self.events.put_nowait(wire.validate(message))

        def state(key, data):
            self.callbacks.append(threading.get_ident())
            self.states.put_nowait((key, data))

        self.synth = synth or Synth()
        self.player = Playback("demo", report, on_state=state, synth=self.synth,
                               sink=sink or SilentSink(), **opts)
        self.addAsyncCleanup(self.player.close)
        return self.player

    async def receipt(self, status, turn=1, part=1, epoch=0):
        msg = await asyncio.wait_for(self.events.get(), 1)
        self.assertEqual(msg, wire.event("played", "demo", turn, epoch, at_ms=msg["at_ms"],
                                        part=part, status=status))

    async def state(self, name):
        state, data = await asyncio.wait_for(self.states.get(), 1)
        self.assertEqual(state, name)
        self.assertNotIn("text", data)
        return data

    async def test_parts_can_arrive_later_and_do_not_repeat(self):
        p = self.create(volume=55, rate=3, voice="Sample")
        msg = play()
        self.assertTrue(p.receive(msg, mood="urgent"))
        msg["text"] = "changed after submission"
        self.assertFalse(p.receive(play()))
        self.assertFalse(p.receive(play(part=3)))
        await self.receipt("done")
        await self.state("synthesizing")
        data = await self.state("playing")
        self.assertEqual(data["duration_ms"], 40)
        self.assertEqual(data["mood"], "urgent")
        await self.state("idle")
        self.assertEqual(self.synth.calls[0], ("回来。", {
            "voice": "Sample", "rate": 3, "volume": 55, "mood": "urgent"}))
        self.assertTrue(p.receive(play(part=2), mood="other"))
        await self.receipt("done", part=2)
        self.assertEqual(self.synth.calls[-1][1]["mood"], "neutral")
        p.interrupt()
        self.assertFalse(p.receive(play(part=3)))
        self.assertTrue(self.events.empty())

    async def test_stop_epoch_reject_stale_and_seal_future_parts(self):
        p = self.create()
        self.assertFalse(p.receive(play(sid="foreign")))
        self.assertFalse(p.receive(play(at_ms=wire.now_ms() + 1000)))
        self.assertFalse(p.receive(play(at_ms=wire.now_ms() - 6000)))
        self.assertTrue(p.receive(play()))
        self.assertTrue(p.receive(play(part=2)))
        self.assertTrue(p.receive(wire.event("stop", "demo", 1, 0)))
        await self.receipt("interrupted")
        await self.receipt("interrupted", part=2)
        self.assertFalse(p.receive(play(part=3)))
        p.receive(wire.event("stop", "demo", 2, 0))
        self.assertFalse(p.receive(play(turn=2)))
        self.assertTrue(p.receive(play(turn=3)))
        p.set_epoch(2)
        await self.receipt("interrupted", turn=3)
        self.assertFalse(p.receive(play(turn=4, epoch=1)))
        self.assertTrue(p.receive(play(turn=4, epoch=2)))
        await self.receipt("done", turn=4, epoch=2)
        self.assertEqual(len(self.synth.calls), 1)

    async def test_close_drains_once_and_cannot_restart(self):
        p = self.create()
        p.receive(play())
        await p.close()
        self.assertTrue(self.synth.closed)
        await self.receipt("interrupted")
        self.assertFalse(p.receive(play(2)))
        self.assertTrue(self.events.empty())

    async def test_invalid_inputs_never_cancel_valid_audio(self):
        p = self.create()
        p.receive(play())
        for options in (dict(rate=True), dict(device=-1), dict(device=0xffffffff),
                        dict(volume=101), dict(rate=-11), dict(voice="\n")):
            with self.assertRaises(ValueError):
                p.configure(**options)
        for message in (dict(play(), debug="no"), wire.event("abort", "demo", 1, 3)):
            with self.assertRaises(ValueError):
                p.receive(message)
        await self.receipt("done")

    async def test_device_switch_interrupts_and_stops_without_echo_on_silent_sink(self):
        pcm = noise(frames=80)
        p = self.create(Synth(pcm))
        p.receive(play())
        p.receive(play(part=2))
        await self.state("synthesizing")
        data = await self.state("playing")
        frame = pcm[:FRAME_BYTES]
        self.assertEqual(p.filter_frame(frame, data["at_ms"]), frame)
        p.configure(device=2, voice="B", volume=0, rate=-10)
        self.assertEqual(p.describe()["device"], 2)
        self.assertFalse(p.receive(play(part=3)))
        await self.receipt("interrupted")
        await self.receipt("interrupted", part=2)
        await self.state("idle")
        stopped = await self.state("stopped")
        self.assertEqual(stopped["at_ms"] - stopped["interrupted_ms"], stopped["stop_ms"])
        self.assertEqual(len(self.synth.calls), 1)
        self.assertTrue(self.events.empty())

    async def test_late_cancelled_synthesis_never_reaches_sink(self):
        begun = asyncio.Event()

        class Late(Synth):
            async def synthesize(self, text, **options):
                begun.set()
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    return self.pcm

        p = self.create(Late())
        p.receive(play())
        await asyncio.wait_for(begun.wait(), 1)
        p.interrupt()
        await p.close()
        await self.receipt("interrupted")
        await self.state("synthesizing")
        await self.state("idle")
        self.assertTrue(self.events.empty() and self.states.empty())

    async def test_expired_in_queue_vs_timeout_in_synthesis(self):
        p = self.create(Synth(noise(frames=8)))
        p.receive(play())
        self.assertTrue(p.receive(play(part=2), ttl_ms=60))
        await self.receipt("done")
        await self.receipt("interrupted", part=2)
        await p.close()

        class TimedOut(Synth):
            async def synthesize(self, text, **options):
                await asyncio.sleep(2)

        p = self.create(TimedOut())
        self.assertTrue(p.receive(play(), ttl_ms=100))
        await self.receipt("failed")
        await self.state("synthesizing")
        await self.state("failed")

    async def test_bad_synthesis_seals_turn_and_next_turn_recovers(self):
        p = self.create()
        for i, pcm in enumerate((b"", b"odd", None, bytes(MAX_PCM + 2)), 1):
            self.synth.pcm = pcm
            p.receive(play(i))
            p.receive(play(i, 2))
            await self.receipt("failed", turn=i)
            await self.receipt("failed", turn=i, part=2)
            self.assertFalse(p.receive(play(i, 3)))
        self.synth.pcm = noise(frames=1)
        p.receive(play(5))
        await self.receipt("done", turn=5)

    async def test_driver_stops_on_worker_and_reports_on_loop(self):
        with patch("voice.render._winmm", return_value=Driver()) as get:
            self.assertEqual(await output_devices(), [])
            driver = get.return_value
            p = self.create(Synth(noise(frames=80)), sink=WaveOut(), device=7)
            p.receive(play())
            await self.state("synthesizing")
            data = await self.state("playing")
            frame = self.synth.pcm[:FRAME_BYTES]
            filtered = await asyncio.to_thread(p.filter_frame, frame, data["at_ms"])
            self.assertEqual(filtered, bytes(FRAME_BYTES))
            p.interrupt()
            await self.receipt("interrupted")
            await self.state("idle")
            stopped = await self.state("stopped")
            released = await self.state("released")
            self.assertGreaterEqual(released["release_ms"], stopped["stop_ms"])
            self.assertEqual(p.describe()["state"], "idle")
            self.assertEqual(set(self.callbacks), {threading.get_ident()})
            self.assertNotEqual(driver.owner, threading.get_ident())
            self.assertEqual(driver.sequence, [7, "prepare", "write", "reset", "unprepare", "close"])

    async def test_output_disconnect_and_recovery_no_replay(self):
        driver = Driver()
        driver.failed, driver.done = True, True
        with patch("voice.render._winmm", return_value=driver):
            p = self.create(sink=WaveOut())
            p.receive(play())
            await self.receipt("failed")
            self.assertEqual(driver.sequence, [0xffffffff, "prepare", "write", "unprepare", "close"])
            driver.failed = False
            p.receive(play(2))
            await self.receipt("done", turn=2)
            self.assertEqual(driver.sequence.count("write"), 2)

    async def test_warm_phrases_reuse_one_device_until_switch_or_shutdown(self):
        driver = Driver()
        driver.done = True
        with patch("voice.render._winmm", return_value=driver):
            p = self.create(sink=WaveOut(), device=3)
            for part in (1, 2):
                p.receive(play(part=part))
                await self.receipt("done", part=part)
            self.assertEqual(driver.sequence.count(3), 1)
            self.assertNotIn("close", driver.sequence)
            p.configure(device=5)
            p.receive(play(2))
            await self.receipt("done", turn=2)
            await p.close()
            self.assertEqual(driver.sequence.count("close"), 2)
            self.assertLess(driver.sequence.index("close"), driver.sequence.index(5))

    async def test_idle_cleanup_retries_busy_device_without_waiting_for_shutdown(self):
        driver = Driver()
        driver.done = True
        driver.busy = True
        with patch("voice.render._winmm", return_value=driver):
            p = self.create(sink=WaveOut())
            p.receive(play())
            await self.receipt("done")
            async with asyncio.timeout(4):
                while driver.sequence.count("close") < 2:
                    await asyncio.sleep(.03)
            self.assertEqual(driver.sequence[-3:], ["close", "reset", "close"])
            await p.close()
            self.assertEqual(driver.sequence.count("close"), 2)

    async def test_synthesis_closed_even_if_output_shutdown_fails(self):
        class Broken(SilentSink):
            async def close(self):
                raise OSError("driver closed")

        p = self.create(sink=Broken())
        with self.assertRaises(OSError):
            await p.close()
        self.assertTrue(self.synth.closed)

    async def test_thirty_consecutive_interruptions_have_one_receipt_each(self):
        p = self.create(Synth(noise(frames=50)))
        for i in range(1, 31):
            self.assertTrue(p.receive(play(i)))
            await self.state("synthesizing")
            await self.state("playing")
            p.interrupt()
            p.interrupt()
            await self.receipt("interrupted", turn=i)
            await self.state("idle")
            stopped = await self.state("stopped")
            self.assertEqual(stopped["turn"], i)
        self.assertTrue(self.events.empty() and self.states.empty())


class Driver:
    """Fake waveOut, including header ownership, completion and device errors."""

    def __init__(self):
        self.sequence = []
        self.failed = self.done = self.busy = False

    def waveOutGetNumDevs(self):
        return 0

    def waveOutOpen(self, handle, device, *args):
        self.owner = threading.get_ident()
        self.sequence.append(device)
        return 0

    def waveOutPrepareHeader(self, *args):
        self.sequence.append("prepare")
        return 0

    def waveOutWrite(self, handle, ptr, size):
        self.sequence.append("write")
        if self.done:
            ctypes.cast(ptr, ctypes.POINTER(_Header)).contents.flags |= 1
        return int(self.failed)

    def waveOutReset(self, *args):
        self.sequence.append("reset")
        return 0

    def waveOutUnprepareHeader(self, *args):
        self.sequence.append("unprepare")
        return 0

    def waveOutClose(self, *args):
        self.sequence.append("close")
        if self.busy:
            self.busy = False
            return 33
        return 0


class Echo(unittest.TestCase):
    def test_early_reflection_and_same_words_from_a_second_speaker(self):
        rng = random.Random(100)
        signal = [rng.randint(-6000, 6000) for _ in range(35 * 320)]
        pcm = b"".join(_PCM.pack(*signal[i:i+320]) for i in range(0, len(signal), 320))
        reflection = [int(x + .55 * (signal[i - 127] if i >= 127 else 0))
                      for i, x in enumerate(signal)]
        for overlap in (False, True):
            with self.subTest(overlap=overlap):
                y = reflection + [0] * (16 * 320)
                if overlap:
                    for i in range(9 * 320, 22 * 320):
                        y[i] += rng.randint(-2500, 2500)
                guard, vad = EchoGuard(), Segmenter("open")
                guard.begin(pcm, "二号回来。", 1000)
                events = []
                for i in range(0, len(y), 320):
                    t = 1000 + i // 16
                    frame = guard.filter_frame(_PCM.pack(*y[i:i+320]), t)
                    events.extend((t, k) for k, _ in vad.feed(frame))
                self.assertTrue(guard.is_echo("二号回来", 1060))
                if overlap:
                    self.assertEqual([k for _, k in events], ["start", "end"])
                    self.assertFalse(guard.is_echo("二号回来", events[0][0]))
                else:
                    self.assertFalse(events)

    def test_off_frame_delay_and_noise_do_not_trigger_vad(self):
        pcm = noise(frames=26)
        rng = random.Random(300)
        for delay in (960, 1375, 2098):
            with self.subTest(delay=delay):
                recorded = bytes(delay * 2) + pcm + bytes(20 * FRAME_BYTES)
                guard, vad = EchoGuard(), Segmenter("open")
                guard.begin(pcm, "回来", 0)
                events = []
                for i in range(0, len(recorded) - FRAME_BYTES + 1, FRAME_BYTES):
                    samples = _PCM.unpack(recorded[i:i + FRAME_BYTES])
                    frame = _PCM.pack(*(x // 3 + rng.randint(-120, 120) for x in samples))
                    events.extend(vad.feed(guard.filter_frame(frame, i // 32)))
                self.assertFalse(events)

    def test_attenuation_and_inverted_phase_rejected_but_simultaneous_player_heard(self):
        pcm = noise(frames=20)
        guard = EchoGuard()
        guard.begin(pcm, "二号，回来。", 0)
        self.assertFalse(guard.is_echo("回来", 80))
        vad = Segmenter("open")
        mixed = noise(8, 20, peak=1800)
        starts = []
        for n in range(20):
            frame = slice(n * FRAME_BYTES, (n + 1) * FRAME_BYTES)
            source = _PCM.unpack(pcm[frame])
            human = _PCM.unpack(mixed[frame]) if 10 <= n < 17 else (0,) * len(source)
            recorded = _PCM.pack(*(x // -2 + y for x, y in zip(source, human)))
            t = 80 + n * 20
            filtered = guard.filter_frame(recorded, t)
            starts.extend(t for e, _ in vad.feed(filtered) if e == "start")
        self.assertEqual(starts, [320])
        self.assertTrue(guard.is_echo("回来！", 140))
        self.assertFalse(guard.is_echo("保护我", 140))
        self.assertFalse(guard.is_echo("回来", 320))
        self.assertFalse(guard.is_echo("回来", 1200))
        guard.clear()
        self.assertFalse(guard.is_echo("回来", 140))

    def test_past_and_unplayed_samples_never_match_future_user(self):
        pcm = noise()
        guard = EchoGuard()
        guard.begin(pcm, "回来", 100)
        guard.end(180)
        first, last = pcm[:FRAME_BYTES], pcm[-FRAME_BYTES:]
        self.assertEqual(guard.filter_frame(first, 200), bytes(FRAME_BYTES))
        self.assertEqual(guard.filter_frame(last, 400), last)
        self.assertEqual(guard.filter_frame(first, 510), first)
        with self.assertRaises(ValueError):
            guard.filter_frame(b"odd", 1200)
