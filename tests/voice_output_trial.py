"""V2 local SAPI timing trial. No microphone, playback device or game.

Feed synthetic speech at 20 ms/frame into each mode's onset detector during
ongoing silent playback. Stop before ASR. Reports monotonic milliseconds
from first loud frame to VAD and from VAD to sink stop, independently.
"""
import asyncio
from array import array
import math
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from echo_voice import Console
from voice.capture import FRAME_BYTES, FRAME_MS, Segmenter
from voice.echo import EchoGuard
from voice.live import Settings, Speech
from voice.presentation import Replies
from voice.render import SapiSynth
from voice_contract import now_ms


def summary(values):
    v = sorted(values)
    return dict(n=len(v), p50=v[math.ceil(len(v)*.5)-1], p95=v[math.ceil(len(v)*.95)-1], worst=v[-1])


def reflected_speech(pcm, other):
    """One reflected path at ~8 ms, four output delays, with/without a second voice."""
    ref, talk = array("h", pcm), array("h", other)
    size = FRAME_BYTES // 2
    ceiling = max(len(talk) + 10400, len(ref) + 4160 + 127) + 16 * size

    def sample(s, i):
        return s[i] if 0 <= i < len(s) else 0

    for delay in (0, 1600, 2560, 4160):
        for overlap in (False, True):
            guard, vad = EchoGuard(), Segmenter("open")
            guard.begin(pcm, "二号回来", 1000)
            edges = []
            for n in range(0, ceiling, size):
                samples = array("h")
                for i in range(n, n+size):
                    y = .56*sample(ref, i-delay) + .30*sample(ref, i-delay-127)
                    if overlap:
                        y += .52*sample(talk, i-10400)
                    samples.append(max(-32768, min(32767, round(y))))
                at = 1000 + n//16 + FRAME_MS
                filtered = guard.filter_frame(samples.tobytes(), at)
                edges.extend(kind for kind, _ in vad.feed(filtered))
            print("delay_ms", delay//16, "overlap", overlap, "edges", edges)
            assert edges == (["start", "end"] if overlap else [])


async def main():
    synth = SapiSynth()
    try:
        pcm = await synth.synthesize("二号回来", voice=None, volume=100, rate=0, mood="neutral")
        other = await synth.synthesize("刚才你做了什么", voice=None, volume=100, rate=0, mood="neutral")
    finally:
        await synth.close()
    reflected_speech(pcm, other)
    frames = [pcm[n:n + FRAME_BYTES].ljust(FRAME_BYTES, b"\0") for n in range(0, len(pcm), FRAME_BYTES)]
    start = next(i for i, frame in enumerate(frames)
                 if sum(x*x for x in memoryview(frame).cast("h")) >= 320 * 400**2)

    for mode in ("ptt", "wake", "open"):
        events, lines = asyncio.Queue(), []
        args = SimpleNamespace(tts="silent", volume=70, output_device=None,
                               rate=0, voice=None, mood="auto", subtitles=None, context="on")
        report = lambda kind, data: events.put_nowait(data) if kind == "playback" else None
        c = SimpleNamespace(args=args, report=report, input_turn=0, quit=asyncio.Event(), sid="timing")
        c.replies = Replies(c.sid, args, lines.append, report)
        c.host = SimpleNamespace(epoch=0, feed=lambda m: m["kind"] in ("start", "abort"),
                                 interrupt_playback=lambda **_: c.replies.interrupt(), discard_speech=lambda: None)
        c.barge_in = lambda at=None: Console.barge_in(c, at)
        speech = Speech(c, Settings(), mode)
        detect, stop, latency = [], [], []

        async def state(name):
            async with asyncio.timeout(10):
                while True:
                    data = await events.get()
                    if data["state"] == name:
                        return data

        try:
            for i in range(31):
                c.replies.say("正在归队。后一句应被取消。", 0)
                play = await state("playing")
                detector = Segmenter(mode)
                begin = now_ms()
                for n, frame in enumerate(frames[start:], 1):
                    due = begin + n*FRAME_MS
                    while (left := due - now_ms()) > 0:
                        await asyncio.sleep(left/1000)
                    at = now_ms()
                    block = c.replies.filter_frame(frame, at)
                    onset = detector.feed(block, pressed=True)
                    if onset:
                        assert onset == [("start", b"")]
                        speech.capture(0, "start", b"", at)
                        break
                stopped = await state("stopped")
                assert play["turn"] == stopped["turn"] == i+1 and stopped["part"] == 1
                if i:
                    detect.append(at-begin)
                    stop.append(stopped["barge_ms"])
                    latency.append(play["elapsed_ms"])
                speech.abort()
            assert lines == ["正在归队。"] * 31
            print(mode, "VAD", summary(detect), "stop", summary(stop), "warm synthesis", summary(latency),
                  flush=True)
        finally:
            await speech.close()
            await c.replies.close()


if __name__ == "__main__":
    asyncio.run(main())
