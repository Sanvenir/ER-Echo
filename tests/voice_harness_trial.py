"""Opt-in real provider verification, no game connection. Uses the installed file manifest."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_voice_integration import TextSession


class Trial(TextSession):
    async def speech_trial(self, directory, argv):
        flags = ["--listen", "ptt", "--share-transcript"]
        for name in ("follow", "recall"):
            path = (directory / (name+".wav")).resolve(strict=True)
            flags.extend(["--replay-wav", str(path)])
        async with self.console(provider="dsh", provider_command=argv, extra=flags):
            self.assertTrue(any(e["kind"]=="audio" and e["data"]["state"]=="replay_ready"
                                for e in self.events))
            await self.line("/replay 1")
            await self.event("audio", 7, lambda d:d["state"]=="accepted")
            d = await self.event("voice_decision", 16)
            self.assertEqual(d["source"],"provider")
            args = await self.command("position","running","following")
            self.assertEqual(args["plan"]["mode"],"follow")
            print("DSH speech",d["elapsed_ms"],args["plan"],flush=True)
            if not any(e["kind"]=="audio" and e["data"]["state"]=="replayed"
                       for e in self.events):
                await self.event("audio", 5, lambda d:d["state"]=="replayed")
            await self.line("/replay 2")
            d = await self.event("voice_decision", 8)
            self.assertEqual(d["source"],"local")
            await self.command("move")
            self.assertEqual(sum(e["kind"]=="thinking" for e in self.events),1)
            self.assertTrue(self.commands.empty())
            print("local speech",d["elapsed_ms"],d["action"],flush=True)

    async def run_trial(self, provider, argv):
        try:
            async with self.console(provider=provider,provider_command=argv):
                await self.line("我要引怪，你在我右后方隔三米跟着")
                d = await self.event("voice_decision", 16)
                self.assertEqual(d["source"],"provider")
                self.assertIn(d["action"],("position","orders"))
                args = await self.command("position","running","following")
                plan = args["plan"]
                self.assertEqual(plan["mode"], "follow")
                self.assertLess(plan["forward_m"],0)
                self.assertGreater(plan["right_m"],0)
                print("plan",plan,flush=True)
                await self.line("我引怪，你绕到我右后方跟着")
                await self.event("thinking", 4)
                await asyncio.sleep(.15)
                await self.line("算了，回来")
                await self.command("move")
                await self.line("刚才你做了什么？")
                d = await self.event("voice_decision",16)
                self.assertEqual(d["action"],"say")
                text = await asyncio.wait_for(self.proc.stdout.readline(), 2)
                print("review",text.decode().strip(),flush=True)
                self.assertTrue(self.commands.empty())
        finally:
            for e in self.events:
                if e["kind"] not in ("input","receipt","submit","stop","simulated_audio"):
                    print(json.dumps(e, ensure_ascii=False),flush=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("provider",choices=["mcode","dsh"])
    p.add_argument("--command",type=Path)
    p.add_argument("--speech",type=Path,help="DSH only. Share transcripts from trusted synthetic WAV fixtures")
    a = p.parse_args()
    argv = json.loads(a.command.read_text("utf-8-sig")) if a.command else None
    if a.speech and a.provider != "dsh":
        p.error("--speech requires dsh")
    asyncio.run(Trial().speech_trial(a.speech,argv) if a.speech else Trial().run_trial(a.provider,argv))
