"""V3.1. Hardware-free tests, with optional CPU replay from the actual installation."""
import asyncio
import contextlib
import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import echo_voice
from voice.live import Gate, Settings, Speech
import voice_contract as wire


def cli(*args):
    with patch.object(sys, "argv", ["echo_voice", *args]):
        return echo_voice.arguments()


class Options(unittest.TestCase):
    def test_test_mode_has_no_game_or_sharing(self):
        a = cli("--ptt-test")
        self.assertEqual((a.listen, a.asr, a.player_subtitles), ("ptt", "sensevoice", "console"))
        self.assertTrue(a.ptt_diagnostics)
        self.assertIsNone(cli("--ptt-test", "--json").player_subtitles)
        with contextlib.redirect_stderr(io.StringIO()):
            for extra in (("--share-transcript",), ("--provider", "local"), ("--command", "file"),
                          ("--tts", "sapi"), ("--listen", "open"), ("--panel-command", "file"),
                          ("--json", "--player-subtitles", "console")):
                with self.assertRaises(SystemExit):
                    cli("--ptt-test", *extra)

    def test_legacy_ptt_permission_remains_engine_and_mode_specific(self):
        cfg = Settings().select_engine("sensevoice")
        self.assertFalse(cfg.allow_unscored)
        self.assertEqual(Gate("ptt", cfg).select("二号回来", None, 0, 1)[1], "unscored")
        for mode in ("open", "wake", "ptt"):
            gate = Gate(mode, cfg, sensevoice_ptt=True)
            self.assertEqual(gate.select("二号回来", None, 0, 1)[1],
                             "accepted" if mode == "ptt" else "unscored")
            self.assertIsNone(gate.select("/quit", None, 0, 1)[0])
        self.assertIsNone(Gate("ptt", Settings(), sensevoice_ptt=True).select("停", None, 1, 2)[0])

    def test_explicit_sensevoice_continuous_modes_keep_their_address_gates(self):
        for mode, expected in (("ptt", "accepted"), ("free", "accepted"), ("wake", "not_awake"),
                               ("open", "not_addressed")):
            cfg = Settings(engine="sensevoice")
            self.assertEqual(Gate(mode, cfg).select("二号回来", None, 1, 2)[1], "unscored")
            gate = Gate(mode, cfg, explicit_sensevoice=True)
            self.assertEqual(gate.sensevoice_ptt, mode == "ptt")
            self.assertEqual(gate.select("回来", None, 1, 2)[1], expected)
            self.assertEqual(gate.select("小月，二号回来", None, 3, 4), ("二号回来", "accepted"))
            self.assertEqual(gate.select("小月，二号回来", .35, 5, 6)[1], "low_confidence")
            sapi = Gate(mode, Settings(), explicit_sensevoice=True)
            self.assertEqual(sapi.select("小月，二号回来", None, 7, 8)[1], "unscored")


class Capture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.display = Mock()
        self.backend = Mock()
        self.backend.recognize_candidates.return_value = (("小月，二号 回来。", None),)
        self.c = SimpleNamespace(player=self.display, sid="capture", input_turn=0, quit=asyncio.Event(),
            host=Mock(epoch=0), interrupt=Mock(), report=Mock(), args=cli("--ptt-test"))
        self.c.host.feed.return_value = True
        self.s = Speech(self.c, Settings(engine="sensevoice"), "ptt", ("fake.wav",))
        self.s.loop = asyncio.get_running_loop()
        self.s.backend = self.backend
        self.addAsyncCleanup(self.s.close)
        self.s.start()

    def utter(self):
        self.s.capture(0, "start", b"", wire.now_ms())
        self.s.capture(0, "end", bytes(3200), wire.now_ms())
        return self.s.pending

    async def test_subtitle_keeps_original_without_leaking_it(self):
        await self.utter()
        self.display.transcript.assert_called_once_with("小月，二号 回来。", "accepted", 1)
        self.assertEqual(self.c.host.feed.call_args.args[0]["text"], "二号回来")
        self.assertNotIn("回来", str(self.c.report.call_args_list))
        self.assertIsNone(self.c.report.call_args.args[1]["confidence"])

    async def test_dsh_wake_filters_before_local_subtitles_and_sharing(self):
        self.c.args = cli("--listen", "wake", "--provider", "dsh", "--mode", "A", "--slots", "2",
                          "--asr", "sensevoice", "--share-transcript")
        speech = Speech(self.c, Settings(engine="sensevoice"), "wake", ("fake.wav",))
        speech.loop = asyncio.get_running_loop()
        speech.backend = self.backend
        self.addAsyncCleanup(speech.close)
        speech.start()
        for index, raw in enumerate(("周围的对话", "小月", "我想去前面看看"), 1):
            self.backend.recognize_candidates.return_value = ((raw, None),)
            speech.capture(0, "start", b"", wire.now_ms())
            speech.capture(0, "end", bytes(6400), wire.now_ms())
            await speech.pending
            self.assertNotIn(raw, str(self.c.report.call_args_list))
            if index == 1:
                self.display.transcript.assert_not_called()
        finals = [call.args[0]["text"] for call in self.c.host.feed.call_args_list
                  if call.args[0]["kind"] == "final"]
        self.assertEqual(finals, ["我想去前面看看"])
        self.assertTrue(speech.describe()["awake"])
        self.display.transcript.assert_called_with("我想去前面看看", "accepted", 3)
        speech.mute(True)
        self.assertFalse(speech.describe()["awake"])

    async def test_low_score_caption_cannot_become_a_command(self):
        self.backend.recognize_candidates.return_value = (("二号别回来", .5), ("二号回来", .49))
        await self.utter()
        self.display.transcript.assert_called_once_with("二号别回来", "low_confidence", 1)
        self.assertTrue(self.c.host.feed.call_args.kwargs["uncertain"])
        self.c.interrupt.assert_called_once()  # PTT start only
        self.assertNotIn("回来", str(self.c.report.call_args_list))

    async def test_revoked_turn_cannot_show_or_forward_text(self):
        pending = self.utter()
        self.s.mute(True)
        await pending
        self.display.transcript.assert_not_called()
        self.assertEqual(self.c.host.feed.call_args.args[0]["kind"], "abort")
        self.c.report.reset_mock()
        self.s.capture(0, "ptt", dict(phase="held"), wire.now_ms())
        self.c.report.assert_not_called()

    async def test_worker_recovery_drops_failed_audio_and_does_not_retry_forever(self):
        self.backend.recognize_candidates.side_effect = OSError("secret")
        replacement = Mock()
        replacement.recognize_candidates.side_effect = OSError("secret")
        with (patch("voice.sensevoice.find_model", return_value="test"),
              patch("voice.asr.load", return_value=replacement) as loader):
            await self.utter()
            await asyncio.gather(*self.s._switches)
            self.backend.close.assert_called_once()
            replacement.recognize_candidates.assert_not_called()
            await self.utter()
            self.assertEqual(loader.call_count, 1)
        self.display.transcript.assert_not_called()
        self.assertNotIn("secret", str(self.c.report.call_args_list))


@unittest.skipUnless(os.environ.get("ECHO_PTT_PLUGIN"), "installed SenseVoice replay")
class Installed(unittest.IsolatedAsyncioTestCase):
    async def test_offline_meter_and_bridge(self):
        from test_voice_integration import TextSession
        plugin = Path(os.environ["ECHO_PTT_PLUGIN"]).resolve(strict=True)
        samples = Path(__file__).resolve().parents[1] / "build/voice-samples"
        flags = ["--asr", "sensevoice", "--ptt-diagnostics"]
        for name in ("recall", "negative", "other", "game"):
            flags += ["--replay-wav", str(samples / (name + ".wav"))]
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-E", "-S", "-B", "-m", "echo_voice", "--ptt-test", "--json", *flags,
            cwd=plugin, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        try:
            proc.stdin.write(b"/replay 1\n")
            events = []
            async with asyncio.timeout(24):
                while line := await proc.stderr.readline():
                    event = json.loads(line)
                    events.append(event)
                    if event["kind"] == "audio" and event["data"]["state"] == "accepted":
                        break
            self.assertEqual(events[-1]["data"]["state"], "accepted", events[-3:])
            self.assertEqual({e["data"]["phase"] for e in events if e["kind"] == "ptt"},
                             {"pressed", "held", "released"})
            self.assertFalse(any(e["kind"] in ("submit", "receipt", "thinking") for e in events))
            self.assertNotIn("回来", str(events))
            proc.stdin.write(b"/quit\n")
            out, _ = await asyncio.wait_for(proc.communicate(), 6)
            self.assertEqual((proc.returncode, out), (0, b""))
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        game = TextSession()
        async with game.console(provider="local", runtime=lambda _: plugin,
                                extra=["--listen", "ptt", "--player-subtitles", "overlay", *flags]):
            await game.line("/replay 1")
            await game.event("voice_decision", 8, lambda data: data["source"] == "local")
            await game.command("move")
            if not any(e["kind"] == "audio" and e["data"]["state"] == "replayed" for e in game.events):
                await game.event("audio", 5, lambda data: data["state"] == "replayed")
            for n in (2, 3, 4):
                await game.line(f"/replay {n}")
                await game.event("audio", 10, lambda data: data["state"] == "replayed")
                await asyncio.sleep(.4)
                self.assertTrue(game.commands.empty(), n)
        self.assertEqual(sum(e["kind"] == "submit" for e in game.events), 1)
        self.assertNotIn("回来", str(game.events))
        self.assertEqual(sum(e["kind"] == "audio" and "asr_ms" in e["data"] for e in game.events), 4)
