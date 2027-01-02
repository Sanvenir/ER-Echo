"""Bound console diagnostics. No game, microphone or external model."""
import asyncio
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import echo_voice
from test_voice_harness import decide
from test_role_magic import MagicTools
from test_voice_tactical_host import quiet_field
from tools.voice_session import voice_args
from voice import action_log
import voice_contract as wire


class Actions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def console(self, watch="1"):
        argv = ["echo_voice", "--game-bound", "--json", "--conversation", "B",
                *voice_args(None, False, "dsh", True, "free")]
        with patch.object(sys, "argv", argv), patch.object(echo_voice, "Output"), \
                patch.dict(os.environ, ER_ECHO_VOICE_WATCH=watch,
                           ER_ECHO_AGENT_DIR=str(self.folder / "voice-private-key")):
            return echo_voice.Console(echo_voice.arguments(), "private-session", None)

    def test_only_watched_sessions_write(self):
        self.assertIsNone(self.console("0").journal)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_scout_diagnostics_keep_the_relative_result_without_raw_paths(self):
        log = action_log.ActionLog(self.folder)
        try:
            log("submit", dict(request_id="private-id", tool="position", plan=dict(mode="scout"),
                               targets=[dict(slot=1)]))
            log("scout", dict(stage="ended", reason="arrived", lead_m=11.258, distance_m=13.9,
                              request_id="private-id", pos="private-path", travel_heading_deg=140))
            log("scout", dict(stage="private-text", reason="private-speech", lead_m="private"))
        finally:
            log.close()
        path, = self.folder.glob("voice-actions-*.jsonl")
        raw = path.read_text("ascii")
        self.assertNotIn("private", raw)
        self.assertNotIn("heading", raw)
        start, submit, end, bad = map(json.loads, raw.splitlines())
        self.assertEqual((end["order"], end["reason"], end["lead_m"]), (submit["order"], "arrived", 11.3))
        self.assertEqual((bad["stage"], bad["reason"]), ("other", "other"))

    async def test_live_host_correlates_free_input_and_queued_move(self):
        c = self.console()
        async def choose(request):
            return wire.respond(request, {"action": "recall"} if request["source"] == "free" else {})
        try:
            c.options.notebook = lambda: None
            c._new_host(c.options.role("C", None), MagicTools(quiet_field()), choose)
            await c.host.start()
            self.assertTrue(c.host.feed(wire.event("start", c.sid, 13, c.host.epoch, source="free")))
            self.assertTrue(c.host.feed(wire.event("final", c.sid, 13, c.host.epoch, text="一号回来")))
            for _ in range(5):
                await c.host.step()
                await asyncio.sleep(0)
        finally:
            if c.host:
                await c.host.close()
            c.journal.close()
        file, = self.folder.glob("voice-actions-*.jsonl")
        rows = [json.loads(line) for line in file.read_text().splitlines()]
        events = {r["event"]: r for r in rows}
        self.assertEqual(events["voice_input"]["origin"], "free")
        self.assertEqual(events["voice_route"]["turn"], events["selected"]["turn"])
        self.assertEqual(events["submit"]["input_turn"], 13)
        self.assertEqual(events["submit"]["slots"], [1])
        self.assertEqual(events["receipt"]["order"], events["submit"]["order"])
        self.assertEqual(events["receipt"]["outcomes"][0]["code"], "queued")

    async def test_offer_choice_submission_receipt_and_privacy(self):
        c = self.console()
        c.host = SimpleNamespace(field=None)
        async def choose(request):
            return wire.respond(request, {"action": "recall", "say": "private-dialogue"})
        try:
            c.emit("voice_input", dict(input_turn=7, epoch=0, origin="free", kind="chat"))
            c.emit("voice_route", dict(input_turn=7, turn=8, epoch=0, origin="free", kind="interpret"))
            run = echo_voice.Decisions(choose, c.emit, c.journal)
            choose.last_stats = dict(context_used=3123, context_size=8000, session_no=2,
                                     sessionId="private-session")
            await run(decide(8, "private-transcript", sid="private-session"))
            c.emit("context", dict(epoch=2, state="preserved", key="private-id"))
            c.emit("speech_drop", dict(epoch=2, turn=9, listening=True, interrupted=True,
                                      danger=False, expired=False, text="private-dialogue"))
            actor = dict(slot=2, actor_id="private-actor", world_id="private-world")
            key = "private-request"
            c.emit("submit", dict(request_id=key, tool="cast", targets=[actor],
                                  spell=dict(spell_id=6421, aim="player", enemy_id="private-enemy")))
            c.emit("receipt", dict(request_id=key, revision=2,
                                   outcomes=[dict(target=actor, state="completed", code="effect_observed")]))
            c.emit("discard", "private-error")
            c.report("audio", dict(turn=7, state="echo", device="private-mic"))
            c.journal("selected", dict(intent=dict(action="private-injected", say="private-response")))
            c.journal("selected", dict(intent={}))
            c.journal("discard", "stale")
            c.journal("private-kind", {"private-key": "private-command"})
        finally:
            c.journal.close()
        file, = self.folder.glob("voice-actions-*.jsonl")
        text = file.read_text("ascii")
        self.assertNotIn("private", text)
        rows = [json.loads(line) for line in text.splitlines()]
        first = {row["event"]: row for row in reversed(rows)}
        self.assertEqual(first["voice_input"]["input_turn"], 7)
        self.assertEqual(first["provider_time"]["session_no"], 2)
        self.assertEqual(first["provider_time"]["context_used"], 3123)
        self.assertEqual(first["provider_time"]["context_size"], 8000)
        self.assertEqual(first["context"]["state"], "preserved")
        self.assertTrue(first["speech_drop"]["listening"])
        self.assertFalse(first["speech_drop"]["danger"])
        self.assertEqual(first["voice_route"]["command"], "interpret")
        self.assertEqual(first["offered"]["actions"], ["position:follow", "recall"])
        self.assertEqual(first["offered"]["actors"][0]["distance_m"], 6)
        self.assertEqual(first["selected"]["actions"][0]["action"], "recall")
        self.assertTrue(first["selected"]["speech"])
        self.assertEqual(first["submit"]["action"], "cast:player")
        self.assertEqual(first["submit"]["slots"], [2])
        self.assertEqual(first["submit"]["order"], first["receipt"]["order"])
        self.assertEqual(first["receipt"]["outcomes"][0]["code"], "effect_observed")
        self.assertEqual(first["audio"]["state"], "echo")
        self.assertEqual(rows[-2]["actions"], [])
        self.assertEqual(rows[-1]["reason"], "stale")

    def test_expiry_rotation_and_unwritable_directory(self):
        old = self.folder / "voice-actions-1000000000000.jsonl"
        old.touch()
        os.utime(old, (1, 1))
        unrelated = self.folder / "voice-actions-other.jsonl"
        unrelated.write_text("unchanged")
        with patch.object(action_log, "MAX_BYTES", 400):
            log = action_log.ActionLog(self.folder)
            for i in range(30):
                log("voice_input", dict(input_turn=i, epoch=1, origin="text", kind="heal"))
            log.close()
        self.assertFalse(old.exists())
        self.assertEqual(unrelated.read_text(), "unchanged")
        files = sorted(self.folder.glob("voice-actions-[0-9]*.jsonl"))
        self.assertEqual(len(files), 3)
        self.assertTrue(all(p.stat().st_size <= 400 for p in files))
        self.assertEqual(json.loads(files[-1].read_text().splitlines()[-1])["input_turn"], 29)
        with patch.object(Path, "open", side_effect=PermissionError("private-error")):
            log = action_log.ActionLog(self.folder)
            log("discard", "pending")
            log.close()
        self.assertFalse(log._thread.is_alive())
