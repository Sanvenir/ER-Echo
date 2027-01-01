"""All 27 settings on the installed V3 console. SAPI input is entirely synthetic."""
import asyncio
import itertools
from pathlib import Path
import sys
import tempfile
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_voice_integration_v3 import Console
from voice.render import SapiSynth


async def samples(root):
    synth = SapiSynth()
    paths = []
    try:
        for text in ("二号回来", "小岚全体回来"):
            pcm = await synth.synthesize(text, voice=None, rate=0, volume=100, mood="neutral")
            path = root / f"input{len(paths)}.wav"
            with wave.open(str(path), "wb") as fp:
                fp.setparams((1, 2, 16000, 0, "NONE", "NONE"))
                fp.writeframes(pcm)
            paths.extend(("--replay-wav", str(path)))
    finally:
        await synth.close()
    return paths


async def run(root):
    t = Console()
    args = ["--listen", "ptt", *await samples(root)]
    async with t.console(provider="console", extra=args):
        for mode, talk, listen in itertools.product("ABC", "ABC", ("ptt", "wake", "open")):
            for switch in ("/mode " + mode, "/conversation " + talk, "/listen " + listen):
                await t.line(switch)
                await t.event("session")
            await t.event("listening", match=lambda d:d == listen)
            state = await t.online("scout")
            assert (state["mode"], state["conversation"], state["listen"]) == (mode, talk, listen)
            assert state["audio"]["replay"] and not state["audio"]["shared"]
            start = len(t.events)
            await t.line("/replay 2" if listen == "wake" else "/replay 1")
            data = await t.event("audio", timeout=8, match=lambda d:d["state"] in
                                 ("accepted", "low_confidence", "unrecognized", "not_awake", "unavailable"))
            assert data["state"] == "accepted", (mode, talk, listen, data)
            await t.command("move")
            await t.heard("二号已归队")
            await asyncio.sleep(.48)
            assert t.commands.empty()
            rows = t.events[start:]
            assert sum(r["kind"] == "submit" for r in rows) == 1
            assert not any(r["kind"] == "thinking" and r["data"]["source"] == "player" for r in rows)
            print(mode, talk, listen, data["asr_ms"], "slot 2, one move", flush=True)
        await t.line("/listen text")
        await t.event("listening", match=lambda d: d == "text")
        await t.line("/replay 1")
        await t.event("rejected")
        assert t.commands.empty()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(run(Path(folder)))
