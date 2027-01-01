"""Installed Voice console, local Bridge, fake DLL and offline external peers.

Default: text in and captions out. ECHO_HARNESS_SAPI=1 also uses a synthetic
WAV and real local synthesis into SilentSink. Never capture or play on devices.
"""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import test_voice_integration as integration
from test_voice_harness_v2 import PEER


class OutputBoundary(unittest.IsolatedAsyncioTestCase):
    async def trial(self, provider, folder):
        sapi = os.environ.get("ECHO_HARNESS_SAPI") == "1"
        flags = ["--subtitles", "console"]
        if sapi:
            wav = Path(__file__).resolve().parents[1] / "build/voice-samples/recall.wav"
            flags += ["--tts", "silent", "--rate", "5", "--listen", "ptt",
                      "--replay-wav", str(wav.resolve(strict=True))]

        script = folder / "peer.py"
        script.write_text(PEER, encoding="utf8")
        argv = [sys.executable, "-I", "-B", "-S", "-u", str(script), provider, str(folder)]
        c = integration.TextSession()
        expected_parts, writes = [], []
        sent = {}

        async def caption(line):
            raw = await asyncio.wait_for(c.proc.stdout.readline(), 10)
            self.assertEqual(raw.decode("utf8").rstrip("\r\n"), line)

        async def output(*lines):
            if not sapi:
                await caption("".join(lines))
                return
            for part, line in enumerate(lines, 1):
                status = await c.event("played", 10)
                self.assertEqual((status["status"], status["part"]), ("done", part))
                expected_parts.append((part, "done"))
                await caption(line)

        async def recall(*, replay=False):
            self.assertTrue(c.commands.empty())
            start = time.perf_counter_ns()
            await c.line("/replay 1" if replay else "二号回来")
            if replay:
                await c.event("input", 8, lambda d: d.get("source") == "ptt")
            args = await c.command("move")
            self.assertEqual(args["mode"], "recall")
            writes.append(args["request_id"])
            elapsed = (sent[writes[-1]] - start) / 1e6
            if not replay:
                self.assertGreaterEqual(elapsed, 0)
                self.assertLess(elapsed, 500)
            await output("我回来了。" if provider in ("dsh", "mcode") else "二号已归队。")
            return elapsed

        # TextSession chooses a fixture script for stdio. ACP uses argv directly.
        with patch.object(integration, "ROLE", script):
            async with c.console(provider=provider, provider_command=argv, extra=flags):
                c.state.timing = sent.__setitem__
                await c.line("welcome")
                first = await c.event("voice_decision")
                self.assertEqual((first["source"], first["action"]), ("provider", "say"))
                await output("二号回来。", "小心脚下！")
                self.assertFalse(sent)

                # The peer emits hidden thoughts, diagnostics and a tool update.
                # No output may appear between the greeting and the local receipt.
                await c.line("unsafe")
                await c.event("voice_decision", match=lambda d: d["action"] == "silent")
                await c.line("tool")
                if provider == "stdio":
                    await c.event("voice_decision", match=lambda d: d["action"] == "silent")
                else:
                    await c.event("discard", match=lambda reason: reason == "model_error")

                await c.line("wait")
                await c.event("thinking")
                async with asyncio.timeout(5):
                    while not (folder / "waiting").exists():
                        await asyncio.sleep(.01)
                slow_ms = await recall()
                await c.line("after")
                await output("我在这儿。")
                self.assertTrue((folder / "cancel").exists())
                self.assertTrue((folder / "late").exists())

                await c.line("drop")
                await c.event("discard", match=lambda reason: reason == "model_error")
                offline_ms = await recall()
                await c.line("recover")
                await output("信号恢复了。")

                c.world = "W2"
                await c.event("discard", match=lambda why: why == "control or binding changed")
                await c.line("刚才你做了什么")
                await output("这次我不太确定。" if provider in ("dsh", "mcode") else "我还没有可核实的执行记录。")
                await c.line("newworld")
                fresh = await c.event("voice_decision", match=lambda d: d["source"] == "provider")
                self.assertGreater(fresh["epoch"], first["epoch"])
                await output("我在这儿。")

                if sapi:
                    await c.line("long")
                    await c.event("playback", 10, lambda d: d["state"] == "playing")
                    await caption("让我把这段漫长的冒险故事从头到尾仔细讲给你听。")
                    expected_parts.append((1, "interrupted"))
                    await recall(replay=True)

                await c.line("/pause")
                await c.event("stop")
                await c.dll.expect_lease(False)
                c.paused = True
                self.assertEqual(await asyncio.wait_for(c.proc.stdout.read(), 5), b"")

        self.assertTrue(c.commands.empty())
        self.assertEqual(list(sent), writes)
        self.assertEqual(len(writes), 3 if sapi else 2)
        self.assertNotIn("private", json.dumps(c.events))
        self.assertNotIn("二号回来", json.dumps(c.events, ensure_ascii=False))

        def events(kind):
            return [e["data"] for e in c.events if e["kind"] == kind]

        self.assertEqual(len(events("submit")), len(writes))
        local = [d for d in events("voice_decision") if d["source"] == "local"]
        self.assertEqual(sum(d["action"] == "say" for d in local), 1)  # review
        self.assertEqual(len(local), len(writes) + 1)
        stats = events("provider_time")
        tool_status = "returned" if provider == "stdio" else "failed"
        self.assertEqual([r["status"] for r in stats],
                         ["returned", "returned", tool_status, "cancelled", "returned",
                          "failed", "returned", "returned"] + (["returned"] if sapi else []))
        self.assertEqual(stats[1]["speech_filtered"], 1)
        self.assertEqual(stats[2]["speech_filtered" if provider == "stdio" else "tool_calls"], 1)
        self.assertEqual([(p["part"], p["status"]) for p in events("played")], expected_parts)
        started = [p for p in events("playback") if p["state"] == "playing"]
        self.assertEqual(len(started), len(expected_parts))
        self.assertTrue(all(p["duration_ms"] > 0 for p in started))

        calls = [json.loads(row) for row in (folder / "trace").read_text("utf8").splitlines()]
        self.assertEqual([row[0] for row in calls],
                         ["welcome", "unsafe", "tool", "wait", "after", "drop", "recover", "newworld"]
                         + (["long"] if sapi else []))
        sessions = {case: (process, sid) for case, process, sid in calls}
        self.assertEqual(sessions["welcome"], sessions["unsafe"])
        if provider == "stdio":
            self.assertNotEqual(sessions["wait"][0], sessions["after"][0])
        else:
            self.assertEqual(sessions["wait"][0], sessions["after"][0])
            self.assertNotEqual(sessions["wait"][1], sessions["after"][1])
        self.assertNotEqual(sessions["drop"][0], sessions["recover"][0])
        self.assertNotEqual(sessions["recover"][0], sessions["newworld"][0])
        if sapi:
            print(provider, "typed recall ms, slow/offline", round(slow_ms, 1),
                  round(offline_ms, 1), "SAPI parts", len(started), flush=True)

    async def test_external_dialogue_stays_separate_from_local_commands(self):
        for provider in ("dsh", "mcode", "stdio"):
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as tmp:
                await self.trial(provider, Path(tmp))
