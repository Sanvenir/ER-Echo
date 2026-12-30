"""Explicit offline WAV -> installed CLI -> Bridge -> simulated game. No microphone."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_voice_integration import TextSession


class Trial(TextSession):
    async def run_trial(self, mode, directory):
        names = ["wake" if mode == "wake" else "recall", "negative", "game", "other"]
        paths = [(directory / (s + ".wav")).resolve(strict=True) for s in names]
        flags = ["--listen", mode]
        for path in paths:
            flags.extend(["--replay-wav", str(path)])
        async with self.console(provider="local", extra=flags):
            self.assertTrue(any(e["kind"] == "audio" and e["data"]["state"] == "replay_ready"
                                for e in self.events))
            for n, name in enumerate(names, 1):
                await self.line("/replay " + str(n))
                if n == 1:
                    await self.event("voice_decision", 8, lambda d:d["source"] == "local")
                    await self.command("move")
                    if not any(e["kind"]=="audio" and e["data"]["state"]=="replayed" for e in self.events):
                        await self.event("audio", 5, lambda d:d["state"]=="replayed")
                else:
                    await self.event("audio", 9, lambda d:d["state"] == "replayed")
                    await asyncio.sleep(.4)
                    self.assertTrue(self.commands.empty(), name)
            await self.line("/mute")
            await self.event("audio", match=lambda d:d["state"]=="muted")
            await self.line("/replay")
            await self.event("audio", match=lambda d:d["state"]=="unavailable")
            self.assertTrue(self.commands.empty())
        self.assertFalse(any(e["kind"] == "audio" and e["data"]["state"] in
                             ("recording", "recognizer_error", "bad_wave") for e in self.events))
        self.assertEqual(sum(e["kind"]=="submit" for e in self.events), 1)
        print(mode, [e["data"] for e in self.events if e["kind"] == "audio"
                     and "asr_ms" in e["data"]], flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--mode", choices=["ptt", "wake", "open"])
    args = p.parse_args()
    for source in ([args.mode] if args.mode else ["ptt", "wake", "open"]):
        asyncio.run(Trial().run_trial(source, args.directory))
