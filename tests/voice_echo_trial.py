"""Optional local acoustic check. No ASR, game, provider, recording file or network.

Run explicitly with --local-devices. Use the same default microphone, speaker
and frame filter as the game console. Only aggregate diagnostics leave memory.
NumPy is used only by this test for the offline correlation measurement.
"""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import threading
from time import perf_counter_ns

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voice.capture import Microphone, Segmenter, RATE, FRAME_MS
from voice.playback import Playback
from voice.render import SapiSynth
from voice_contract import event, now_ms


def levels(x):
    return (x.reshape((-1, 320)) ** 2).mean(axis=1) ** .5


def correlate(np, reference, samples, onset, floor=0, *, full_clip=True):
    """Locate the same source in several windows. Report no speech features."""
    ref = np.frombuffer(reference, dtype="<i2").astype(float)
    count = min(len(ref), len(samples) - onset - RATE//2)
    if count < RATE//4 or onset < 0:
        return {}
    ref = ref[:count]
    # Subtract DC, then search +/- one frame of device scheduling jitter
    # through half a second of combined playback, room and capture delay.
    pad = min(onset, 320)
    segment = samples[onset-pad:onset+len(ref)+RATE//2]
    ref = ref-ref.mean()
    segment = segment-segment.mean()
    n = 1 << (len(segment)+len(ref)).bit_length()
    score = np.fft.irfft(np.fft.rfft(segment, n)*np.fft.rfft(ref, n).conj(), n)
    score = score[:len(segment)-len(ref)+1]
    energy = np.r_[0., (segment**2).cumsum()]
    sq = energy[len(ref):] - energy[:-len(ref)]
    scores = np.abs(score)/np.sqrt(np.maximum(1., sq * np.dot(ref,ref)))
    best = int(scores.argmax())
    signal = segment[best:best+len(ref)]
    length = len(ref)//320 * 320
    a, b = levels(ref[:length]), levels(signal[:length])
    envelope = float(np.corrcoef(a,b)[0,1]) if min(a.std(), b.std()) > 0 else 0.
    lag = round((best-pad)/16, 1)
    # Count 20 ms windows after the last significant reference frame, aligned
    # to the estimated delay. This is an energy tail, not a room RT60.
    tail = None
    detected = bool(floor > 0 and scores[best] >= .12 and envelope >= .55 and b.max() >= 3*floor)
    if full_clip and detected:
        end = int(np.flatnonzero(a > a.max()*.08)[-1]) + 1
        left = onset - pad + best + end*320
        observed = samples[left:left + 16*320]
        if len(observed) == 16*320:
            above = np.flatnonzero(levels(observed) > max(2*floor, b.max()*.08))
            tail = int(above[-1]+1)*FRAME_MS if len(above) else 0
    return dict(correlation=round(float(scores[best]), 4), tail_ms=tail, echo_detected=detected,
                envelope=round(envelope, 3), lag_ms=lag,
                peak_rms=round(float(max(b)), 1), ref_peak_rms=round(float(max(a)), 1))


class Monitor:
    """One bounded microphone owner, separate from all decoder inputs."""

    def __init__(self, seconds, guard):
        self.guard = guard
        self.seconds = seconds
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.stamps = []
        self.raw, self.clean = bytearray(), bytearray()
        self.elapsed = 0
        self.edges = []
        self.cost = []
        self.trigger = None

    def run(self):
        begin = now_ms()
        detector = Segmenter("open")
        # The device can block in read() for up to a second if no buffers
        # arrive. Signal its cancellation path even when the loop is idle.
        timeout = threading.Timer(self.seconds, self.stop.set)
        timeout.daemon = True
        timeout.start()
        try:
            with Microphone() as mic:
                self.ready.set()
                while not self.stop.is_set() and now_ms()-begin < self.seconds*1000:
                    pcm, _ = mic.read(self.stop)
                    at = now_ms()
                    t0 = perf_counter_ns()
                    cleaned = self.guard.filter_frame(pcm, at)
                    self.cost.append((perf_counter_ns()-t0)*1e-6)
                    self.stamps.append(at)
                    self.raw.extend(pcm)
                    self.clean.extend(cleaned)
                    for kind, _ in detector.feed(cleaned):
                        if kind == "start":
                            detected = now_ms()
                            self.edges.append(detected)
                            callback = self.trigger
                            if callback is not None:
                                callback(detected)
        except InterruptedError:
            if not self.stop.is_set():
                raise
        finally:
            timeout.cancel()
            self.elapsed = now_ms()-begin
            self.ready.set()

    def summarize(self, np, clips):
        times = np.asarray(self.stamps)
        raw = np.frombuffer(self.raw, dtype="<i2").astype(float)
        clean = np.frombuffer(self.clean, dtype="<i2").astype(float)
        a, b = levels(raw), levels(clean)
        stats = dict(elapsed_ms=self.elapsed, frames=len(times),
                     starts=len(self.edges), raw_over=int((a>=400).sum()), clean_over=int((b>=400).sum()))
        stats.update(clip_count=len(clips), covered_clips=0, correlated_clips=0)
        if not clips or not len(times):
            return stats
        if self.cost:
            stats["filter_p95_ms"] = round(float(np.percentile(self.cost, 95)), 2)
            stats["filter_max_ms"] = round(float(max(self.cost)), 2)
        base = a[times<clips[0][0]]
        if len(base):
            stats["floor_rms"] = round(float(np.median(base)),1)
        stats["clips"] = []
        for start, pcm, stop in clips:
            onset = int(np.searchsorted(times, start+FRAME_MS))*320
            played = pcm[:max(0, (stop-start)*32)]
            # Require both the playback interval and the full lag search
            # window. A partial correlation is useful but proves no coverage.
            covered = bool(len(played) and times[0] <= start
                           and times[-1] >= start + len(played)/32 + 500 - FRAME_MS
                           and onset + len(played)//2 + RATE//2 <= len(raw))
            c = correlate(np, played, raw, onset, stats.get("floor_rms", 0),
                          full_clip=len(played) == len(pcm))
            residual = correlate(np, played, clean, onset)
            c["filtered_correlation"] = residual.get("correlation")
            c["covered"] = covered
            c["echo_detected"] = covered and c.get("echo_detected", False)
            if not c["echo_detected"]:
                c["tail_ms"] = None
            stats["covered_clips"] += int(covered)
            stats["correlated_clips"] += int(c["echo_detected"])
            heard = (times >= start) & (times <= stop+320)
            if any(heard):
                c["filtered_peak_rms"] = round(float(b[heard].max()),1)
                c["clean_over"] = int((b[heard]>=400).sum())
            c["starts"] = sum(start <= t <= stop+320 for t in self.edges)
            stats["clips"].append(c)
        return stats

    def dispose(self):
        self.raw[:] = bytes(len(self.raw))
        self.clean[:] = bytes(len(self.clean))


async def trial(volume, overlap):
    import numpy as np
    loop = asyncio.get_running_loop()
    synth = SapiSynth()
    clips, replies, marks = [], asyncio.Queue(), {}
    reset_seen = asyncio.Event()
    lines = ("一号、二号已归队。" if overlap else "二号回来。", "一号、二号已归队。")

    class Prepared:
        async def synthesize(self, text, **_):
            return data[text]

    def onset(at):
        if "onset" not in marks:
            marks["onset"] = at
            output.interrupt()

    def state(kind, info):
        if kind == "playing":
            idx = info["turn"] - 1
            clips.append([info["at_ms"], data[lines[idx]], 0])
            if overlap and idx == 1:
                monitor.trigger = lambda at: loop.call_soon_threadsafe(onset, at)
        if kind == "stopped":
            clips[info["turn"]-1][2] = info["at_ms"]
            marks["reset"] = info["at_ms"]
            reset_seen.set()

    output = Playback("acoustic", replies.put_nowait, on_state=state, synth=Prepared(), volume=volume)
    monitor = Monitor(11 if overlap else 9, output)
    task = None
    try:
        data = {x: await synth.synthesize(x, voice=None, volume=volume, rate=1, mood="neutral")
                for x in dict.fromkeys(lines)}
        if any(not pcm or len(pcm)>RATE*6 for pcm in data.values()):
            raise ValueError("check voice length")
        task = asyncio.create_task(asyncio.to_thread(monitor.run))
        await asyncio.to_thread(monitor.ready.wait, 4)
        if not monitor.ready.is_set() or task.done():
            monitor.stop.set()
            await task
            raise TimeoutError("microphone")
        await asyncio.sleep(.65)
        for turn, text in enumerate(lines, 1):
            if task.done():
                break
            output.receive(event("play", "acoustic", turn, 0, text=text, part=1))
            reply = await asyncio.wait_for(replies.get(), 6)
            monitor.trigger = None
            if reply["status"] == "failed":
                raise RuntimeError("speaker unavailable")
            if reply["status"] == "interrupted":
                # The logical played/interrupted receipt precedes waveOutReset.
                # Do not overwrite the driver's timestamp or substitute an
                # unverified logical stop for a measured playback interval.
                try:
                    await asyncio.wait_for(reset_seen.wait(), 2)
                except TimeoutError:
                    marks["missing_reset"] = True
            else:
                clips[-1][2] = reply["at_ms"]
            await asyncio.sleep(.95 if overlap else .55)
        monitor.stop.set()
        await task
        stats = monitor.summarize(np, clips)
        stats.update(volume=volume, expected_clips=len(lines))
        if overlap:
            stats["vad_during_playback"] = "onset" in marks
            stats["reset_observed"] = "reset" in marks
            stats["reset_wait_timeout"] = marks.get("missing_reset", False)
        if "reset" in marks and "onset" in marks:
            stats.update(barge_ms=marks["reset"]-marks["onset"],
                         onset_ms=marks["onset"]-clips[-1][0])
        print(json.dumps(stats, allow_nan=False))
    finally:
        monitor.stop.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        monitor.dispose()
        await output.close()
        await synth.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-devices", action="store_true", required=True)
    parser.add_argument("--overlap", action="store_true",
                        help="say something during the second phrase to test interruption")
    parser.add_argument("--volume", type=int, default=55)
    config = parser.parse_args()
    if not 1 <= config.volume <= 100:
        parser.error("volume must be 1..100")
    asyncio.run(trial(config.volume, config.overlap))
