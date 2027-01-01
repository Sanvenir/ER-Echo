"""V3 installed console, two isolated local role processes, real Bridge, simulated DLL."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import wave

import test_voice_integration as base
from echo_session import profiles


class ReplayTiming(unittest.TestCase):
    def test_same_onset_and_quiet_tail_with_or_without_key_release(self):
        from voice_input_bench import trim
        from voice.live import read_wave
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "original.wav"
            dst = Path(folder) / "timed.wav"
            # Five active frames, followed by low-level sound, then silence.
            pcm = b"\x00\x04"*1600 + b"\x24\x00"*1600 + bytes(6400)
            with wave.open(str(src), "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", "NONE"))
                out.writeframes(pcm)
            self.assertEqual(trim(src, dst, push_to_talk=False), 40)
            self.assertEqual(read_wave(dst), pcm)
            self.assertEqual(trim(src, dst, push_to_talk=True), 40)
            self.assertEqual(read_wave(dst), pcm[:640*9])


class Profiles(unittest.TestCase):
    def test_no_privileges_or_commands_in_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "roles.json"
            args = SimpleNamespace(roles=src, role="guest", provider="console", command="local.json")
            for key, value in (("command", ["foo"]), ("slots", "all"), ("listen", "open"),
                               ("pause_ms", True), ("name", "/quit"), ("rate", 12)):
                src.write_text(json.dumps({"guest": {key: value}}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    profiles(args)
            src.write_text('{"guest":{}, "guest":{}}', encoding="utf-8")
            with self.assertRaises(ValueError):
                profiles(args)
            src.write_text('{"guest":{"name":"小树","pause_ms":125}}', encoding="utf-8")
            self.assertEqual(profiles(args)["guest"]["name"], "小树")


class Console(unittest.IsolatedAsyncioTestCase):
    for method in ("console", "frame", "line", "event", "command", "pump", "actions"):
        locals()[method] = getattr(base.TextSession, method)

    async def online(self, role):
        for _ in range(60):
            await self.line("/status")
            state = await self.event("status")
            ch = state["channels"].get("console", {})
            if ch.get("state") == "online" and ch["role"] == role and ch["epoch"] == state["activity"]["epoch"]:
                return state
            await asyncio.sleep(.08)
        self.fail(str(state))

    async def heard(self, expected):
        async with asyncio.timeout(5):
            line = (await self.proc.stdout.readline()).decode("utf8").strip()
            self.assertIn(expected, line)

    async def test_role_lifetime_and_controls(self):
        async with self.console(provider="console"):
            state = await self.online("scout")
            self.assertEqual(state["conversation"], "C")
            await self.line("记得我吗")
            await self.heard("头一回")
            await self.line("记得我吗")
            await self.heard("当然记得")
            await self.line("/role guard")
            s = await self.online("guard")
            self.assertGreater(s["activity"]["epoch"], state["activity"]["epoch"])
            await self.line("记得我吗")
            await self.heard("首次交谈")
            await self.line("/hold")
            self.assertTrue((await self.event("session", match=lambda d: d["paused"]))["paused"])
            await self.line("二号回来")
            await self.event("rejected", match=lambda d:d=="paused")
            self.assertTrue(self.commands.empty())
            await self.line("/resume")
            await self.online("guard")
            await self.line("/listen open")
            await self.event("rejected", match=lambda d:d=="session")
            await self.line("/role missing")
            await self.event("rejected")
            await self.line("二号回来")
            await self.command("move")
            await self.heard("二号已归队")
            await self.line("/conversation A")
            await self.online("guard")
            await self.line("你是谁")
            await self.line("我只是随口说说")
            await asyncio.sleep(.45)
            await self.line("二号回来")
            await self.command("move")
            await self.heard("二号已归队")
            self.assertTrue(self.commands.empty())

    async def test_unavailable_console_does_not_block_local_orders(self):
        async with self.console(mode="C", provider="console", provider_command=["not-a-real-echo-test.exe"]):
            await self.line("二号回来")
            await self.command("move")
            await self.heard("二号已归队")
            self.assertTrue(self.commands.empty())

    async def test_frozen_game_frames_clear_inputs_before_recovery(self):
        send = asyncio.Event()
        send.set()

        async def pump():
            while True:
                await asyncio.sleep(.08)
                await send.wait()
                self.seq += 1
                await self.state.send(self.dll, self.frame())

        self.pump = pump
        async with self.console(mode="C", provider="console"):
            state = await self.online("scout")
            await self.line("记得我吗")
            await self.heard("头一回")
            send.clear()
            await self.event("voice_reset", match=lambda d:d["reason"] == "waiting for game frame")
            await self.line("二号回来")
            await self.event("rejected")
            self.assertTrue(self.commands.empty())
            send.set()
            await self.event("voice_reset", match=lambda d:d["reason"] == "game frame restored")
            current = await self.online("scout")
            self.assertGreater(current["activity"]["epoch"], state["activity"]["epoch"])
            await self.line("记得我吗")
            await self.heard("头一回")
            self.assertTrue(self.commands.empty())
            await self.line("二号回来")
            await self.command("move")
            await self.heard("二号已归队")
            self.assertTrue(self.commands.empty())
