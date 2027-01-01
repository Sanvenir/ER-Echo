"""Opt-in DSH account trial with installed SenseVoice and a simulated DLL.

Run with ECHO_PTT_PLUGIN pointing to an isolated, installed plugin and
python -B -X utf8 tests/voice_free_trial.py --live-dsh. Uses model quota.
No microphone, speakers, existing game credentials or live game required.
"""
import argparse
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_bridge_m2_state import snapshot
from test_voice_integration import TextSession
from voice.render import SapiSynth


CASES = (
    ("free", "你看得见我瞄着的那个家伙吗？", "say"),
    ("free", "那他离我有多远？", "say"),
    ("free", "哎，我在自言自语，不用回答我。", "silent"),
    ("free", "刚才他对别人说，回来。", "silent"),
    ("free", "帮我收拾一下我锁定的那个家伙。", "focus"),
    ("free", "过来跟我集合一下。", "recall"),
    ("free", "交代你的那件事办妥了没？", "say"),
    ("wake", "小月，你还在吗？", "say"),
    ("wake", "咱们接下来应该往哪走？", "say"),
    ("ptt", "二号回来。", "recall"),
)


class Scene(TextSession):
    def frame(self):
        message = super().frame()
        field = message["frame"]
        field["player"]["enemy_id"] = "T71"
        field["candidates"] = [snapshot()["frame"]["candidates"][1]]
        return message

    async def complete(self, action):
        args = await self.command("focus" if action == "focus" else "move", "accepted", "queued")
        self.assertNotIn("say", args)
        if action == "focus":
            self.assertEqual(args["policy"]["enemy_id"], "T71")
        await asyncio.sleep(.28)
        result = self.results[args["request_id"]]
        receipt = result["receipt"]
        receipt["revision"] = 2
        code = "target_down" if action == "focus" else "arrived"
        receipt["outcomes"][0].update(state="completed", code=code)
        await self.state.send(self.dll, result)
        await self.event("receipt", 8, lambda r: r["revision"] == 2 and r["request_id"] == args["request_id"])

    async def play(self):
        lines = []

        async def captions():
            while line := await self.proc.stdout.readline():
                lines.append(line.decode("utf8").strip())

        reader = asyncio.create_task(captions())
        current = CASES[0][0]
        try:
            for n, (mode, text, expected) in enumerate(CASES, 1):
                if mode != current:
                    await self.line("/listen " + mode)
                    await self.event("audio", 12, lambda d: d["state"] == "switching")
                    await self.event("audio", 12, lambda d: d["state"] == "replay_ready")
                    current = mode
                baseline = len(lines)
                await self.line(f"/replay {n}")
                accepted = await self.event("input", 12)
                self.assertEqual(accepted["source"], mode)
                result = await self.event("voice_decision", 16, lambda d: d["input_turn"] == accepted["turn"])
                action = result["action"]
                if action in ("focus", "recall"):
                    await self.complete(action)
                await asyncio.sleep(.6 if action == "silent" else 2.7)
                speech = lines[baseline:]
                print(n, mode, text, result["source"], action, result["elapsed_ms"], speech, flush=True)
                self.assertEqual(result["source"], "local" if mode == "ptt" else "provider")
                self.assertEqual(action, expected)
                self.assertEqual(bool(speech), action != "silent")
                self.assertTrue(self.commands.empty())
                if action == "recall" or n == 7:
                    self.assertIn("已归队", speech[-1])
                if action == "focus":
                    self.assertIn("目标已倒下", speech[-1])
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


async def trial(plugin):
    scene = Scene()
    args = ["--tts", "silent", "--rate", "5", "--subtitles", "console", "--player-subtitles", "off",
            "--asr", "sensevoice", "--listen", "free", "--share-transcript"]
    with tempfile.TemporaryDirectory(prefix="Echo 自由对话 ") as folder:
        synth = SapiSynth()
        try:
            for n, (_, text, _) in enumerate(CASES, 1):
                pcm = await synth.synthesize(text, voice=None, rate=3, volume=100, mood="neutral")
                path = Path(folder) / f"{n}.wav"
                with wave.open(str(path), "wb") as wav:
                    wav.setparams((1, 2, 16000, 0, "NONE", "uncompressed"))
                    wav.writeframes(pcm)
                args.extend(["--replay-wav", str(path)])
        finally:
            await synth.close()
        async with scene.console(provider="dsh", runtime=lambda tmp: plugin, extra=args):
            await scene.play()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-dsh", action="store_true", required=True)
    parser.parse_args()
    asyncio.run(trial(Path(os.environ["ECHO_PTT_PLUGIN"]).resolve(strict=True)))
