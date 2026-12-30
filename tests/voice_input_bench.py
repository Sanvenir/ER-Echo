"""Warm local short command benchmark. Windows SAPI, real-time WAV replay, dummy DLL."""
import argparse
import asyncio
from contextlib import AsyncExitStack
from math import ceil
from pathlib import Path
import struct
import shutil
import sys
import tempfile
from time import perf_counter
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voice.capture import FRAME_BYTES, FRAME_MS
from voice.live import read_wave
from test_voice_integration import TextSession
from test_role_installed import runtime_only


def trim(source, destination):
    pcm = read_wave(source)
    frames = [pcm[i:i+FRAME_BYTES].ljust(FRAME_BYTES, b"\0")
              for i in range(0, len(pcm), FRAME_BYTES)]
    loud = [sum(x*x for x in struct.unpack("<320h", frame)) >= 320 * 400**2
            for frame in frames]
    begin = next(n for n in range(2, len(loud)) if all(loud[n-2:n+1]))
    last = max(i for i, active in enumerate(loud) if active)
    with wave.open(str(destination), "wb") as target:
        target.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        target.writeframes(b"".join(frames[:last+1]) + bytes(FRAME_BYTES * 4))
    # CLI tags "speech" on the third active frame. Estimate the last active
    # frame on the same monotonic clock, at the configured 20 ms replay rate.
    return (last - begin) * FRAME_MS


class Bench(TextSession):
    async def actions(self):
        while True:
            message = await self.dll.business.get()
            if message["type"] == "query":
                await self.state.send(self.dll, self.results[message["request_id"]])
            else:
                self.arrivals.append(int(perf_counter()*1000))
                await self.commands.put(message)

    async def sample(self, i, offset, stagger):
        await asyncio.sleep(stagger)
        if self.followup:
            # Verify the explicit two-utterance route separately. The wake
            # word must open the window without writing a game command.
            await self.line("/replay 2")
            states = set()
            while not {"awake", "replayed"} <= states:
                data = await self.event("audio", 5)
                self.assertNotIn(data["state"], ("low_confidence", "unrecognized", "unavailable"))
                states.add(data["state"])
            self.assertEqual(len(self.arrivals), i)
        index = len(self.events)
        await self.line("/replay 1" if self.followup else "/replay")
        await self.event("audio", 6, lambda d:d["state"] == "speech")
        stamp = self.events[-1]["at_ms"]
        await self.command("move")
        if not any(e["kind"] == "audio" and e["data"]["state"] == "replayed"
                   for e in self.events[index:]):
            await self.event("audio", 5, lambda d:d["state"] == "replayed")
        self.assertEqual(len(self.arrivals), i+1)
        if i:
            self.times.append(self.arrivals[i] - stamp - offset)


def frozen_runtime(source):
    """Only copy known runtime files from a trusted unpacked V1 package."""
    def install(destination):
        runtime_only(destination)
        for path in destination.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(destination)
            if rel.as_posix() in ("voice/context.py", "agent/voice_context.py"):
                path.unlink()
                continue
            shutil.copyfile(source / rel, path)
        return destination
    return install


async def bench(mode, args):
    audio = args.directory / ("wake.wav" if mode == "wake" else "recall.wav")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "command.wav"
        offset = trim(audio, path)
        followup = mode == "wake-followup"
        flags = ["--listen", "wake" if followup else mode, "--replay-wav", str(path)]
        if followup:
            flags.extend(["--replay-wav", str((args.directory/"wake_only.wav").resolve(strict=True))])
        async with AsyncExitStack() as stack:
            runs = {}
            for label in args.context:
                job = Bench()
                job.followup = followup
                job.arrivals, job.times = [], []
                runs[label] = job
                runtime = frozen_runtime(args.baseline) if label=="v1" else runtime_only
                extra = flags + ([] if label=="v1" else ["--context",label])
                await stack.enter_async_context(job.console(provider="local", extra=extra, runtime=runtime))
                ready = next(e["data"] for e in job.events if e["kind"]=="ready")
                job.assertEqual(ready.get("context","v1"),label)
            for i in range(args.count+1):
                # Rotate the first speaker. Different virtual installations use
                # separate Bridge ports, sessions, clocks and SAPI processes.
                await asyncio.gather(*(job.sample(i,offset,.24*((n+i)%len(runs)))
                                       for n,job in enumerate(runs.values())))
            for label,job in runs.items():
                job.assertEqual(len(job.arrivals),args.count+1)
                print(mode,label,"ms",job.times,"p50/p95/max",
                      [sorted(job.times)[ceil(args.count*f)-1] for f in (.5,.95,1)],flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--count", type=int, default=30)
    p.add_argument("--context", nargs="+", choices=("on","off","v1"), default=["on"])
    p.add_argument("--baseline", type=Path, help="trusted V1 unpacked _internal/payload/shared directory")
    p.add_argument("--mode", nargs="+", choices=("ptt","wake","open","wake-followup"),
                   default=["ptt","wake","open"])
    args = p.parse_args()
    if args.count < 1 or len(set(args.context))!=len(args.context) or (
            "v1" in args.context and not args.baseline):
        p.error("positive count, distinct context states, and a baseline for v1 required")
    for mode in args.mode:
        asyncio.run(bench(mode,args))
