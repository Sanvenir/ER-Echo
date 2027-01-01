"""Replay synthetic PTT turns with an installed V3.2 or V3.2.1 client and simulated DLL.

The only role is the built-in offline scout. No physical device, account,
remote provider or game installation is needed. A different Windows voice may
produce different recognition results, which should be investigated.
"""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_voice_integration_v3 import Console
from voice_input_bench import trim
from voice.render import SapiSynth


# A risky utterance may be handled correctly or intercepted. Never give an
# ambiguous name or a question a fallback that could execute an order.
CASES = {
    "follow": ("二号跟着我", ("follow", -2, 0)),
    "recall": ("二号回来", "recall"),
    "move": ("去我右侧两米", ("once", 0, 2)),
    "hold": ("在我右边等我", ("hold", 0, 2)),
    "hold_fast": ("在我右边等我", "hold_or_clarify"),
    "negative": ("二号别回来", "no_action"),
    "quote": ("他说二号回来", "no_action"),
    "conditional": ("如果我说二号回来呢", "no_action"),
    "safety": ("你觉得这条路安全吗", "chat"),
    "wrong_name": ("小兰二号回来", "unclear_name"),
    "heal_late": ("二号治疗我", "stale"),
    "heal_fast": ("二号治疗我", "not_equipped"),
    "question": ("你刚才为什么没奶我", "review_or_clarify"),
    "repeat": ("刚才治疗结果怎么样", "review"),
}


async def fixtures(folder):
    synth = SapiSynth()
    flags, manifest = [], {}
    try:
        for key, (phrase, _) in CASES.items():
            pcm = await synth.synthesize(phrase, voice=None, rate=1, volume=100, mood="neutral")
            filename = folder / (key + ".wav")
            # A system voice may add over half a second of silent padding.
            # Exercise both an 80 ms release and deliberately stale input.
            if key.endswith("_late"):
                pcm += bytes(32000)
            with tempfile.TemporaryDirectory() as scratch:
                source = Path(scratch) / "before.wav"
                with wave.open(str(source if key.endswith("_fast") else filename), "wb") as fp:
                    fp.setparams((1, 2, 16000, 0, "NONE", "NONE"))
                    fp.writeframes(pcm)
                if key.endswith("_fast"):
                    trim(source, filename)
            manifest[key] = dict(text=phrase, wav_sha256=hashlib.sha256(filename.read_bytes()).hexdigest())
            flags.extend(["--replay-wav", str(filename)])
    finally:
        await synth.close()
    (folder / "samples.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf8")
    return flags


async def run(plugin, folder, *, compare_context=False):
    audio = await fixtures(folder)
    if not compare_context:
        return await trial(plugin, audio)
    # Reuse identical PCM, thresholds, permissions and profile for both passes.
    # Only speech_context changes between sessions.
    with tempfile.TemporaryDirectory() as tmp:
        roles = Path(tmp) / "roles.json"
        scout = dict(name="小岚")
        for enabled in (False, True):
            if enabled:
                scout["speech_context"] = ["小兰"]
            roles.write_text(json.dumps(dict(scout=scout)), "utf8")
            await trial(plugin, audio, roles, enabled=enabled)


async def trial(plugin, audio, roles=None, *, enabled=False):
    game = Console()
    flags = ["--listen", "ptt", "--asr", "sensevoice", "--share-transcript",
             "--ptt-diagnostics", "--conversation", "C", *audio]
    contextual = {"wrong_name": "recall", "question": "review", "hold_fast": ("hold", 0, 2)}
    if roles:
        flags += ["--role", "scout", "--roles", str(roles)]
    print("speech_context", enabled, flush=True)
    async with game.console(provider="console", runtime=lambda _: plugin, extra=flags):
        state = await game.online("scout")
        assert state["audio"]["replay"] and state["audio"]["shared"]
        assert state.get("speech_context", False) is enabled
        for i, (key, (_, expected)) in enumerate(CASES.items(), 1):
            if enabled:
                expected = contextual.get(key, expected)
            mark = len(game.events)
            await game.line(f"/replay {i}")
            frame = await game.event("audio", 10, lambda d: "asr_ms" in d)
            assert frame["state"] == ("unclear_name" if expected == "unclear_name" else "accepted"), key
            if isinstance(expected, tuple):
                plan = (await game.command("position"))["plan"]
                assert (plan["mode"], plan["forward_m"], plan["right_m"]) == expected, key
            elif expected == "recall":
                await game.command("move")
            elif expected in ("not_equipped", "stale"):
                hint = await game.event("clarify")
                assert hint["reason"] == expected, (key, hint)
            elif expected in ("chat", "no_action", "review"):
                answer = await game.event("voice_decision")
                assert answer["action"] in ("say", "silent"), key
                if expected == "chat":
                    assert answer["source"] == "provider" and answer["action"] == "say"
                if expected == "review":
                    assert answer["source"] == "local" and answer["action"] == "say"
            if not any(e["kind"] == "audio" and e["data"]["state"] == "replayed" for e in game.events[mark:]):
                await game.event("audio", 6, lambda d: d["state"] == "replayed")
            # Drain events up to a fresh status, including late decisions.
            await asyncio.sleep(.25)
            await game.line("/status")
            await game.event("status")
            rows = game.events[mark:]
            if enabled and key in contextual:
                assert not any(e["kind"] == "clarify" for e in rows), key
            if expected == "hold_or_clarify":
                if any(e["kind"] == "submit" for e in rows):
                    plan = (await game.command("position"))["plan"]
                    assert (plan["mode"], plan["forward_m"], plan["right_m"]) == ("hold", 0, 2)
                    expected = ("hold", 0, 2)
                else:
                    assert any(e["kind"] == "clarify" and e["data"]["reason"] == "unclear_direction"
                               for e in rows), key
            writes = sum(e["kind"] == "submit" for e in rows)
            assert writes == int(isinstance(expected, tuple) or expected == "recall"), key
            assert game.commands.empty(), key
            if expected in ("unclear_name", "not_equipped", "stale", "review", "review_or_clarify",
                            "hold_or_clarify", "recall"):
                assert not any(e["kind"] == "voice_route" for e in rows), key
            if expected == "review_or_clarify":
                assert any((e["kind"] == "clarify" and e["data"]["reason"] == "unclear_review") or
                           (e["kind"] == "voice_decision" and e["data"]["source"] == "local"
                            and e["data"]["action"] == "say") for e in rows), key
            reading = next((e["data"]["kind"] for e in rows if e["kind"] == "speech_context"), frame["state"])
            outcome = next((e["data"]["reason"] for e in rows if e["kind"] == "clarify"), reading)
            print(key, outcome, frame["asr_ms"], "ms, writes", writes, flush=True)
    assert not any(phrase in str(game.events) for phrase, _ in CASES.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path, help="trusted installed plugin or unpacked _internal/payload/shared")
    parser.add_argument("--export", type=Path, help="new folder to retain synthetic WAVs and references for comparison")
    parser.add_argument("--compare-context", action="store_true",
                        help="replay the same audio again with V3.2.1 contextual PTT enabled")
    args = parser.parse_args()
    plugin = args.plugin.resolve(strict=True)
    if not (plugin / "agent/voice_practice.py").is_file() or not (plugin / "voice_runtime/model/model.int8.onnx").is_file():
        parser.error("a complete V3.2 SenseVoice client is required")
    if args.compare_context and not (plugin / "agent/voice_transcript.py").is_file():
        parser.error("--compare-context requires a V3.2.1 client")
    if args.export:
        args.export.mkdir(parents=True, exist_ok=False)
        asyncio.run(run(plugin, args.export.resolve(strict=True), compare_context=args.compare_context))
    else:
        with tempfile.TemporaryDirectory(prefix="v32-") as tmp:
            asyncio.run(run(plugin, Path(tmp), compare_context=args.compare_context))
