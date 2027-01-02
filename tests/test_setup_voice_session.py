"""Setup console with a real loopback Bridge, test DLL and no audio devices."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from agent.host import Stopped
from agent.stdio import SessionLost
from agent.voice_practice import Practice
from bridge.agent_contract import line
import echo_voice
from test_bridge_traces import DLL, KEY, ROOT
from test_role_installed import installed_env, snapshot
from test_voice_role import VoiceFixture
from tools.voice_session import _record, run_console, voice_args, wait_for_party
from voice import FakeAudio
from voice.live import Settings, Speech


TEXT_ONLY = ("from tools import voice_session as v; "
             "v.voice_args = lambda *a: ['--slots',str(a[5]),'--mode','A','--provider','local','--json'] + (['--name',a[6]] if a[6] else []); "
             "raise SystemExit(v.main())")

# Only replace the process watcher. The Bridge, tool transport and host stay real.
WATCH = """
import asyncio, builtins, os, sys
from pathlib import Path
from tools import voice_game
root = Path(os.environ['ER_ECHO_AGENT_DIR'])
async def track(stamp, game, *, started):
    assert stamp == 1234
    assert game == (None if (root / 'timeout').exists() else str(root / 'eldenring.exe'))
    if game is None:
        raise TimeoutError
    started.set()
    while not (root / 'exited').exists():
        await asyncio.sleep(.05)
def no_pause(*args):
    raise AssertionError("automatic sessions cannot wait for Enter")
sys.stdin.isatty = lambda: True
builtins.input = no_pause
voice_game.wait_game_exit = track
"""

# Stall exactly one owner read while the game keeps sending valid frames.
# The helper doing the slow read must be discarded along with the old FIFO.
SLOW_READ = """
from bridge.agent_state import Bridge
original_call = Bridge.call
async def delayed(self, client, call):
    marker = root / "slow-read"
    if client is self.owner and call["tool"] == "get_battlefield" and marker.exists():
        marker.unlink()
        await asyncio.sleep(3)
    return await original_call(self, client, call)
Bridge.call = delayed
"""


class Recovery(VoiceFixture):
    async def test_companion_continuity_requires_an_unbroken_game_generation(self):
        import voice_contract as wire
        from harness import create_provider
        from test_voice_harness import decide
        from test_voice_harness_acp import PEER

        # The surrogate encodes the ACP session and turn in its answer. It also
        # checks for the one-shot boundary reminder, without receiving a game ID.
        peer = PEER.replace('case=data["text"]', '''case=data["text"]
        assert "dialogue_generation" not in text
        assert ("现场已更新" in text) == (case == "rebound")
        emit(method="session/update",params=dict(sessionId=sid,
             update=dict(sessionUpdate="usage_update",used=(turn+1)*100,size=2000)))''')
        p = create_provider("dsh", argv=[sys.executable, "-B", "-c", peer, "dsh"], model="synthetic")
        self.addAsyncCleanup(p.aclose)
        practice = Practice()
        generation, actor, lease = 77, "A1", 1

        async def call(tool, **args):
            reply = await practice(tool, **args)
            if tool == "get_battlefield":
                field = reply["data"]
                field["context"]["control_seq"] = lease
                if generation:
                    field["dialogue_generation"] = generation
                if actor:
                    field["grants"][0]["actor_id"] = actor
                else:
                    field.update(party=[], grants=[])
            return reply

        argv = ["echo_voice", "--game-bound", "--json", *voice_args(None, False, "dsh", True, "free")]
        with patch.object(sys, "argv", argv), patch.object(echo_voice, "Output"):
            c = echo_voice.Console(echo_voice.arguments(), "role", FakeAudio("role"))
            c.options.notebook = lambda: None
            c._new_host(c.options.role("A", None), call, p)
            self.addAsyncCleanup(c.host.close)
            await c.host.start()
            async def ask(n, text="hello"):
                return (await c.host.decide(decide(n, text, sid="role", epoch=c.epoch)))["intent"]["say"]
            self.assertEqual(await ask(1), "1.1")
            self.assertEqual(p.last_stats["context_size"], 2000)
            self.assertEqual(p.last_stats["context_used"], 100)
            self.assertEqual(p.last_stats["session_no"], 1)
            actor = None
            c.input("你还记得吗")
            await c.host.step()
            self.assertFalse(c.host.ready)
            self.assertIsNone(c.host._input)
            self.assertIsNone(c._prewarm)
            self.assertFalse(c.host.feed(wire.event("start", "role", 4, c.epoch, source="text")))
            actor = "A3"
            await c.host.step()
            self.assertEqual(await ask(2, "rebound"), "1.2")
            self.assertEqual(await ask(3), "1.3")
            lease += 1
            await c.host.step()
            self.assertEqual(await ask(4, "rebound"), "1.4")
            self.assertEqual(p.last_stats["session_no"], 1)
            # Same slot, name, actor and lease, different profile. Old state
            # cannot come back even if the game returns to the earlier value.
            generation += 1
            await c.host.step()
            self.assertEqual(await ask(5), "1.1")
            self.assertEqual(p.last_stats["session_no"], 2)
            generation = None
            await c.host.step()
            generation = 78
            await c.host.step()
            self.assertEqual(await ask(6), "1.1")
            self.assertEqual(p.last_stats["session_no"], 3)
            c.input("/continuity off")
            actor = "A5"
            await c.host.step()
            self.assertEqual(await ask(7), "1.1")
            self.assertEqual(p.last_stats["session_no"], 4)
            c.input("/continuity on")
            self.assertEqual(await ask(8), "1.2")
            # An in-flight turn cannot migrate to a new grant, even if the
            # native generation alone would allow an idle conversation.
            task = asyncio.create_task(ask(9, "wait"))
            async with asyncio.timeout(2):
                while "first_text_ms" not in p.last_stats or not p.active:
                    await asyncio.sleep(.01)
            actor = "A6"
            await c.host.step()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if c._prewarm:
                await c._prewarm
            self.assertEqual(await ask(10), "1.1")
            self.assertGreater(p.last_stats["session_no"], 4)

    @unittest.skipUnless(os.name == "nt", "Windows ACP process creation")
    async def test_respawn_cold_start_does_not_stall_observations_or_cancel_first_reply(self):
        from harness import create_provider, _launch
        from test_voice_harness import decide
        from test_voice_harness_acp import PEER

        p = create_provider("dsh", argv=[sys.executable, "-B", "-c", PEER, "dsh"], model="synthetic")
        self.addAsyncCleanup(p.aclose)
        practice = Practice()
        phase = 0

        async def call(tool, **args):
            reply = await practice(tool, **args)
            data = reply["data"]
            if tool == "wait_events":
                data["world_id"] = args["world_id"]
            elif phase:
                data["context"].update(world_id="W2", control_seq=phase + 1)
                if phase == 1:
                    data.update(control="loading", player=None, party=[], grants=[])
                else:
                    data["grants"][0]["actor_id"] = "A4"
            return reply

        argv = ["echo_voice", "--game-bound", "--json", "--conversation", "B",
                *voice_args(None, False, "dsh", True, "free")]
        with patch.object(sys, "argv", argv), patch.object(echo_voice, "Output"):
            c = echo_voice.Console(echo_voice.arguments(), "role", FakeAudio("role"))
            c.options.notebook = lambda: None
            c._new_host(c.options.role("A", None), call, p)
            self.addAsyncCleanup(c.host.close)
            await c.host.start()
            await c.host.decide(decide(1, sid="role", epoch=c.epoch))
            first = p.child
            turns = []

            def report(kind, data):
                if kind == "provider_time":
                    turns.append(data["status"])

            c.report = report
            c.out.send.reset_mock()
            # The real desktop host takes ~2.5 s in Windows CreateProcess. Put
            # that delay in its launch path and require the same game loop to
            # keep polling through the startup of a completely fresh peer.
            slow = "import time; time.sleep(2.45)\n" + _launch._WINDOWS_ACP
            start = practice.frame
            with patch.object(_launch, "_WINDOWS_ACP", slow):
                async with asyncio.timeout(8):
                    phase = 1
                    await c.host.step()
                    self.assertFalse(c.host.ready)
                    self.assertIsNotNone(c._prewarm)
                    while not c._prewarm.done():
                        await c.host.step()
                    self.assertGreater(practice.frame - start, 20)
                    self.assertFalse(turns)
                    self.assertIsNone(p.scope)
                    warmed = p.child
                    self.assertIsNotNone(warmed)
                    self.assertIsNot(warmed, first)
                    phase = 2
                    await c.host.step()
                    self.assertTrue(c.host.ready)
                    c.sync_epoch()
                    c.input("你还在吗")
                    while not turns or c.host.turn:
                        await c.host.step()
            self.assertEqual(turns, ["returned"])
            c.out.send.assert_called_once_with("1.1")
            self.assertIs(p.child, warmed)
            self.assertEqual(p.last_stats.get("model_reset"), "binding")
            self.assertEqual(c.host.targets[0]["actor_id"], "A4")
            # A delayed launch callback cannot replace the new conversation.
            for stale in (("role", c.epoch), ("role", c.epoch-1), ("other", c.epoch+1)):
                await p.prepare_reconnect(rebind=stale)
                self.assertIs(p.child, warmed)
            self.assertEqual((await p(decide(3, sid="role", epoch=c.epoch)))["intent"]["say"], "1.2")

    @unittest.skipUnless(os.name == "nt", "Windows ACP job ownership")
    async def test_acp_cleanup_includes_the_provider_behind_the_launcher(self):
        from harness._launch import Child

        peer = "import time; print('connected', flush=True); time.sleep(15)"
        child = Child()
        try:
            await child.start("dsh", [sys.executable, "-B", "-S", "-c", peer], 4096)
            line = await asyncio.wait_for(child.proc.stdout.readline(), 4)
            self.assertEqual(line.strip(), b"connected")
        finally:
            # The peer has inherited stdout. Waiting for EOF would take 15s
            # if only the Python launcher were included in the cleanup job.
            await asyncio.wait_for(child.close(), 3)
        self.assertIsNotNone(child.proc.returncode)
        self.assertFalse(child.cwd.exists())

    async def test_idle_acp_context_survives_only_verified_same_binding(self):
        from harness import create_provider
        from test_voice_harness import decide
        from test_voice_harness_acp import PEER

        p = create_provider("dsh", argv=[sys.executable, "-B", "-c", PEER, "dsh"], model="synthetic")
        self.addAsyncCleanup(p.aclose)
        practice = Practice()
        lease = 1

        async def call(tool, **args):
            if tool == "wait_events":
                return dict(ok=False, code="unavailable")
            result = await practice(tool, **args)
            result["data"]["context"]["control_seq"] = lease
            return result

        argv = ["echo_voice", "--game-bound", "--json", *voice_args(None, False, "dsh", True)]
        with patch.object(sys, "argv", argv), patch.object(echo_voice, "Output"):
            c = echo_voice.Console(echo_voice.arguments(), "role", FakeAudio("role"))
            c.options.notebook = lambda: None
            c._new_host(c.options.role("A", None), call, p)
            self.addAsyncCleanup(c.host.close)
            await c.host.start()
            c.sync_epoch()

            async def ask(turn):
                return (await c.host.decide(decide(turn, sid="role", epoch=c.epoch)))["intent"]["say"]

            self.assertEqual(await ask(1), "1.1")
            child = p.child
            await c.host.step()
            self.assertGreater(c.epoch, 0)
            self.assertEqual(await ask(2), "1.2")
            self.assertIs(p.child, child)
            lease += 1
            await c.host.step()
            self.assertEqual(await ask(3), "1.1")
            self.assertIsNot(p.child, child)
            for key in ("session_id", "world_id", "controller_id", "control_seq", "actor_id", "perception"):
                with self.subTest(changed=key):
                    c._remember_context()
                    self.assertIsNotNone(c._saved_context)
                    view = c.host.field
                    stamp = view["context"]["snapshot_seq"]
                    obj = (view["grants"][0] if key == "actor_id" else
                           view if key == "perception" else view["context"])
                    with patch.dict(obj, {key: "other"}), patch.dict(view["context"], snapshot_seq=stamp + 1), \
                            patch.object(p, "resume_scope", side_effect=AssertionError):
                        self.assertEqual(c._resume_context(), "reset")

    async def test_tool_pipe_restart_keeps_only_the_idle_model_and_unique_choice_ids(self):
        for lease_change in (False, True):
            with self.subTest(lease_change=lease_change):
                await self.check_tool_restart(lease_change)

    async def check_tool_restart(self, lease_change):
        from harness import create_provider
        from test_voice_harness import decide
        from test_voice_harness_acp import PEER

        p = create_provider("dsh", argv=[sys.executable, "-B", "-c", PEER, "dsh"], model="synthetic")
        self.addAsyncCleanup(p.aclose)
        practice = Practice()
        ready, fail, restored = asyncio.Event(), asyncio.Event(), asyncio.Event()

        @asynccontextmanager
        async def session():
            first = not fail.is_set()

            async def call(tool, **args):
                if tool == "wait_events" and first:
                    await fail.wait()
                    raise SessionLost("disconnected", stage="tool_eof", tool=tool)
                result = await practice(tool, **args)
                if tool == "get_battlefield" and not first and lease_change:
                    result["data"]["context"]["control_seq"] += 2
                return result
            yield call

        def report(kind, data):
            if kind == "ready":
                ready.set()
            if kind == "reconnect" and data["state"] == "restored":
                restored.set()

        argv = ["echo_voice", "--game-bound", "--json", *voice_args(None, False, "dsh")]
        with patch.object(sys, "argv", argv), patch.object(echo_voice, "Output"), \
                patch.object(echo_voice, "read_input"), patch.object(echo_voice, "Session", session):
            c = echo_voice.Console(echo_voice.arguments(), "role", FakeAudio("role"))
            c.options.notebook = lambda: None
            c.report = report
            task = asyncio.create_task(c.run(c.options.role("A", None), None, p))
            try:
                await asyncio.wait_for(ready.wait(), 4)
                initial = c.host
                initial._decision_id = 9
                reply = await initial.decide(decide(9, sid="role", epoch=c.epoch))
                self.assertEqual(reply["intent"]["say"], "1.1")
                child = p.child
                fail.set()
                await asyncio.wait_for(restored.wait(), 5)
                self.assertIsNot(c.host, initial)
                self.assertEqual(c.host._decision_id, 9)
                self.assertFalse(c.host.pending)
                reply = await c.host.decide(decide(10, sid="role", epoch=c.epoch))
                self.assertEqual(reply["intent"]["say"], "1.1" if lease_change else "1.2")
                self.assertEqual(p.child is child, not lease_change)
            finally:
                c.input("/quit")
                await asyncio.wait_for(task, 3)

    async def test_link_lost_during_first_handshake_still_starts_capture_once(self):
        ready, first_lost = asyncio.Event(), asyncio.Event()
        practice = Practice()

        @asynccontextmanager
        async def session():
            async def call(tool, **args):
                if tool == "wait_events" and not first_lost.is_set():
                    raise SessionLost("disconnected")
                return await practice(tool, **args)
            yield call

        argv = ["echo_voice", "--game-bound", "--json", *voice_args(None, False, "dsh", True, "free")]
        with patch.object(sys, "argv", argv), patch.object(echo_voice, "Output"), \
                patch.object(echo_voice, "read_input"), patch.object(echo_voice, "Session", session):
            console = echo_voice.Console(echo_voice.arguments(), "role", FakeAudio("role"))
            console.options.notebook = lambda: None
            speech = console.speech = Mock(mode="free", muted=False)
            steps = console.steps

            async def serve():
                try:
                    await steps()
                finally:
                    first_lost.set()

            async def slow_panel():
                console.options.started = True
                await first_lost.wait()

            console.steps = serve
            console.options.start = AsyncMock(side_effect=slow_panel)
            console.report = lambda kind, data: ready.set() if kind == "ready" else None
            task = asyncio.create_task(console.run(console.options.role("A", None), None, AsyncMock()))
            try:
                await asyncio.wait_for(ready.wait(), 4)
                self.assertTrue(first_lost.is_set())
                speech.start.assert_called_once()
                console.options.start.assert_awaited_once()
            finally:
                console.input("/quit")
                await asyncio.wait_for(task, 3)

    async def test_reconnect_keeps_selected_input_and_respects_mute_before_or_during_failure(self):
        for mute in ("before", "during", "never"):
            with self.subTest(mute=mute):
                await self.check_reconnected_audio(mute)

    async def check_reconnected_audio(self, mute):
        practice = Practice()
        fail, restore = asyncio.Event(), asyncio.Event()
        ready, waiting, restored = asyncio.Event(), asyncio.Event(), asyncio.Event()
        adapter = AsyncMock()

        @asynccontextmanager
        async def session():
            first = not fail.is_set()

            async def call(tool, **args):
                if first and fail.is_set():
                    raise SessionLost("disconnected")
                if not first:
                    await restore.wait()
                return await practice(tool, **args)

            call.last_fault = None
            yield call

        def report(kind, data):
            if kind == "ready":
                ready.set()
            elif kind == "reconnect" and data["state"] == "waiting":
                waiting.set()
            elif kind == "reconnect" and data["state"] == "restored":
                restored.set()

        argv = ["echo_voice", "--game-bound", "--json", *voice_args(None, False, "dsh", True, "free")]
        with patch.object(sys, "argv", argv), patch.object(echo_voice, "Output"), \
                patch.object(echo_voice, "read_input") as reader, patch.object(echo_voice, "Session", session):
            console = echo_voice.Console(echo_voice.arguments(), "role", FakeAudio("role"))
            console.report = report
            console.options.notebook = lambda: None
            # The real input gate and mode switch work offline. Never load
            # the decoder, read a WAV, start a microphone or invoke a model.
            speech = console.speech = Speech(console, Settings(engine="sensevoice"), "free", waves=(Path("unused"),))
            speech.loop, speech.backend = asyncio.get_running_loop(), Mock()
            task = asyncio.create_task(console.run(console.options.role("A", None), None, adapter))
            try:
                await asyncio.wait_for(ready.wait(), 2)
                old_host = console.host
                if mute == "before":
                    console.input("/listen ptt")
                    self.assertTrue(await console.options.switching)
                    speech.mute(True)
                else:
                    speech.capture(speech.generation, "start", None, echo_voice.wire.now_ms())
                    self.assertIsNotNone(speech.turn)
                fail.set()
                await asyncio.wait_for(waiting.wait(), 3)
                self.assertTrue(speech.suspended)
                self.assertIsNone(speech.turn)
                if mute == "during":
                    console.input("/mute")
                restore.set()
                await asyncio.wait_for(restored.wait(), 5)
                self.assertIsNot(console.host, old_host)
                self.assertFalse(speech.suspended)
                self.assertIs(console.speech, speech)
                self.assertEqual(speech.mode, "ptt" if mute == "before" else "free")
                self.assertIs(speech.muted, mute != "never")
                self.assertEqual(speech.status, "replay_ready" if mute == "never" else "muted")
                self.assertIsNone(speech.turn)
                reader.assert_called_once()
                adapter.assert_not_awaited()
            finally:
                restore.set()
                console.input("/quit")
                try:
                    await asyncio.wait_for(task, 3)
                finally:
                    await speech.close()

    async def test_reject_changed_scope_and_stop_waiting_at_deadline(self):
        for fault in ("timeout", "session_id", "controller_id", "actor", "paused", "disconnected"):
            with self.subTest(fault=fault):
                await self.begin()
                self.host.game_bound = True
                self.say("二号回来")
                calls = []

                async def freeze(tool, **args):
                    calls.append(tool)
                    if tool == "wait_events":
                        return dict(ok=False, code="unavailable")
                    self.assertEqual(tool, "get_battlefield")
                    self.advance(5)
                    field = self.tools.field
                    if fault == "timeout":
                        field["control"] = "inactive"
                    elif fault == "disconnected":
                        return dict(ok=False, code=fault)
                    elif fault == "paused":
                        field["control"] = fault
                    elif fault == "actor":
                        field["party"][1]["target"] = field["grants"][1] = dict(slot=2, actor_id="A4")
                    else:
                        field["context"][fault] = "other"
                    return dict(ok=True, data=field)

                self.host.call = freeze
                with self.assertRaises(Stopped):
                    await self.tick()
                self.assertEqual(len(calls), 3 if fault == "timeout" else 2)
                self.assertFalse(self.tools.writes or self.inputs)

    async def test_hold_and_mute_survive_in_place_without_starting_another_worker(self):
        with patch.object(sys, "argv", ["echo_voice", "--game-bound", "--json",
                                        *voice_args(None, False, "dsh", True)]), \
                patch.object(echo_voice, "Output"), patch.object(echo_voice, "read_input"):
            console = echo_voice.Console(echo_voice.arguments(), "role", FakeAudio("role"))
            console.options.notebook = lambda: None
            speech = console.speech = Mock(mode="ptt", muted=True)
            adapter = AsyncMock()
            waiting, restore, done = asyncio.Event(), asyncio.Event(), asyncio.Event()
            practice = Practice()

            async def call(tool, **args):
                if tool == "wait_events" and not waiting.is_set():
                    waiting.set()
                    return dict(ok=False, code="unavailable")
                if tool == "get_battlefield" and waiting.is_set():
                    await restore.wait()
                return await practice(tool, **args)

            def report(kind, data):
                if kind == "voice_reset" and data["reason"] == "game frame restored":
                    done.set()

            console.report = report
            task = asyncio.create_task(console.run(console.options.role("A", None), call, adapter))
            try:
                await asyncio.wait_for(waiting.wait(), 2)
                host = console.host
                console.input("/hold")
                restore.set()
                await asyncio.wait_for(done.wait(), 2)
                self.assertIs(console.host, host)
                self.assertTrue(console.host.paused and speech.muted)
                speech.start.assert_called_once()
                speech.control.assert_not_called()
                adapter.assert_not_awaited()
            finally:
                console.input("/pause")
                await asyncio.wait_for(task, 2)
            speech.stop.assert_called_once()


class SetupVoiceSession(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="语音配置 ")
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        (self.folder / "game.key").write_text(KEY.hex(), "ascii")
        (self.folder / "endpoint.json").write_bytes(b"untouched")

    def tearDown(self):
        self.assertEqual((self.folder / "endpoint.json").read_bytes(), b"untouched")
        self.assertFalse(list(self.folder.glob("voice-*/")))

    def assert_status(self, state, reason, code):
        item = json.loads((self.folder / "voice-status.json").read_text("utf-8"))
        self.assertEqual(set(item), {"state", "reason", "exit_code", "updated_at"})
        self.assertEqual((item["state"], item["reason"], item["exit_code"]), (state, reason, code))
        self.assertIsInstance(item["updated_at"], int)

    def recovery(self, state):
        raw = (self.folder / "voice-recovery.json").read_text("utf-8")
        self.assertNotIn(KEY.hex(), raw)
        self.assertNotIn("二号回来", raw)
        item = json.loads(raw)
        self.assertEqual(item["state"], state)
        return item

    def test_status_write_is_optional(self):
        with patch.object(Path, "replace", side_effect=PermissionError):
            _record(self.folder, "running")
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["endpoint.json", "game.key"])

    async def test_automatic_waits_for_confirmed_game_even_if_slot_is_visible(self):
        game = asyncio.get_running_loop().create_future()
        started = asyncio.Event()
        bridge = AsyncMock()
        bridge.call.return_value = dict(ok=True, data=snapshot("fake")["frame"])
        task = asyncio.create_task(wait_for_party(bridge, game, started))
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        game.set_result(None)
        self.assertFalse(await task)
        with patch.object(asyncio, "create_subprocess_exec") as spawn:
            self.assertEqual(await run_console(None, "", [], game), 0)
            spawn.assert_not_called()

    def test_presets_parse_and_limit_sharing(self):
        for role in (None, "scout", "guard"):
            for tts in (True, False):
                with patch.object(sys, "argv", ["echo_voice", *voice_args(role, tts)]):
                    args = echo_voice.arguments()
                self.assertEqual((args.slots, args.mode), ((1,), "A"))
                self.assertEqual((args.listen, args.asr), ("ptt", "sensevoice"))
                self.assertEqual(args.tts, "sapi" if tts else "off")
                self.assertEqual(args.provider, "console" if role else "local")
                self.assertEqual(args.role, role)
                self.assertEqual(args.share_transcript, bool(role))
                self.assertIsNone(args.command)

    def test_provider_presets_use_real_parser_without_starting_models(self):
        for provider, share, ptt, role in (("dsh", False, False, None),
                                            ("dsh", True, True, None),
                                            ("mcode", False, False, None),
                                            ("local", False, True, None),
                                            ("console", False, True, "scout")):
            with self.subTest(provider=provider, share=share):
                argv = voice_args(None, False, provider, share)
                with patch.object(sys, "argv", ["echo_voice", *argv]):
                    args = echo_voice.arguments()
                self.assertEqual((args.provider, args.role, args.mode, args.slots),
                                 (provider, role, "A", (1,)))
                self.assertEqual((args.listen, args.asr), ("ptt", "sensevoice") if ptt else (None, None))
                self.assertEqual(args.tts, "off")
                self.assertEqual(args.share_transcript, share or provider == "console")
                self.assertEqual(args.ptt_diagnostics, ptt)
                self.assertEqual(args.player_subtitles, "overlay" if ptt else None)
                self.assertFalse(any((args.command, args.panel_command, args.model, args.roles)))
                if provider in ("dsh", "mcode"):
                    options = echo_voice.SessionOptions(SimpleNamespace(args=args))
                    with patch("harness.create_provider") as factory:
                        options.connect(echo_voice.command)
                        factory.assert_called_once_with(provider, argv=None, model=None)

    def test_disallow_invalid_provider_sharing_and_roles(self):
        for provider, role, share in (("stdio", None, False), ("mcode", None, True),
                                       ("dsh", "guard", False), ("dsh", None, "false"),
                                       ("local", None, True), ("local", "scout", False)):
            with self.subTest(provider=provider, role=role, share=share), self.assertRaises(ValueError):
                voice_args(role, False, provider, share)

    def test_chosen_dsh_name_applies_to_the_model_and_wake_word_only_for_selected_slot(self):
        from voice.live import Gate
        argv = voice_args(None, True, "dsh", True, "wake", slot=1, name="月白")
        with patch.object(sys, "argv", ["echo_voice", *argv]):
            args = echo_voice.arguments()
        options = echo_voice.SessionOptions(SimpleNamespace(args=args))
        settings = options.audio_settings(Settings(engine="sensevoice"))
        role = options.role(args.mode, args.goal)
        self.assertEqual((args.slots, settings.name, role.slots, role.tactical), ((1,), "月白", (1,), True))
        self.assertIn("你的名字是「月白」", role.persona)
        self.assertNotIn("小月", role.persona)
        gate = Gate("wake", settings)
        self.assertEqual(gate.select("小月，回来", .9, 0, 1), (None, "not_awake"))
        self.assertEqual(gate.select("月白，回来", .9, 0, 1), ("回来", "accepted"))
        self.assertEqual(gate.select("月白，二号回来", .9, 2, 3), ("二号回来", "accepted"))

    def test_voice_preset_rejects_reserved_words_and_bad_slots(self):
        for slot, name in ((False, None), (0, None), (11, None), (1, "二号"), (1, "回来"),
                           (1, "小鹿\n"), (1, "--mode")):
            with self.subTest(slot=slot, name=name), self.assertRaises(ValueError):
                voice_args(None, False, slot=slot, name=name)

    def test_local_notebooks_follow_slot_and_nickname_without_overwriting_old_slot_two(self):
        from voice_store import directory

        def folder(slot, nickname=None):
            argv = voice_args(None, False, "dsh", slot=slot, name=nickname)
            with patch.object(sys, "argv", ["echo_voice", *argv]):
                args = echo_voice.arguments()
            return echo_voice.SessionOptions(SimpleNamespace(args=args)).notebook().saved.path.parent

        previous = directory("dsh", "default", False)
        self.assertEqual(folder(2), previous)
        self.assertEqual(len({previous, folder(1), folder(1, "月白"), folder(1, "青鸾"),
                              folder(2, "月白"), folder(8)}), 6)
        self.assertNotIn("月白", str(folder(1, "月白")))

    async def launch(self, port, *entry, plugin=ROOT):
        python = sys.executable if plugin == ROOT else plugin / "voice_runtime/python/python.exe"
        return await asyncio.create_subprocess_exec(
            python, "-E", "-B", "-S", "-X", "utf8", *entry, "--port", str(port),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, cwd=plugin,
            env=dict(installed_env(self.folder), LOCALAPPDATA=str(self.folder)))

    async def test_reject_occupied_port_without_using_other_endpoint(self):
        with socket.socket() as owner:
            owner.bind(("127.0.0.1", 0))
            owner.listen()
            proc = await self.launch(owner.getsockname()[1], "-m", "tools.voice_session")
            out, err = await asyncio.wait_for(proc.communicate(), 6)
            self.assertEqual(proc.returncode, 1, err)
            self.assertIn("无法监听", out.decode())
            self.assertNotIn(KEY.hex(), (out + err).decode())

    async def test_wait_for_slot_then_attach_and_release(self):
        # Keep the actual console and CLI. Replace only the interactive audio
        # switches so this test can never open the microphone or draw overlays.
        await self.exercise(ROOT, "一号回来", TEXT_ONLY, selected=1)

    async def test_named_tenth_companion_waits_for_exact_slot_then_targets_only_that_actor(self):
        await self.exercise(ROOT, "小鹿，回来", TEXT_ONLY, "--name", "小鹿", selected=10)

    async def test_external_text_preset_in_game_following_session(self):
        # Stop before any vendor process or hardware can start. After checking
        # the final argv, exercise the same local command path and game watcher.
        code = """
from tools import voice_session as v
original = v.run_console
async def check(server, folder, args, game):
    assert args == ['--mode', 'A', '--slots', '2', '--provider', 'dsh', '--subtitles', 'console']
    return await original(server, folder,
                          ['--mode', 'A', '--slots', '2', '--provider', 'local', '--json'], game)
v.run_console = check
raise SystemExit(v.main())
"""
        await self.exercise(ROOT, "二号回来", code, "--provider", "dsh", automatic=True)

    async def test_automatic_timeout_no_prompt(self):
        (self.folder / "timeout").touch()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        proc = await self.launch(port, "-c", WATCH + TEXT_ONLY, "--game-since-ns", "1234")
        out, err = await asyncio.wait_for(proc.communicate(), 6)
        self.assertEqual(proc.returncode, 3, err)
        self.assert_status("failed", "game_timeout", 3)
        self.assertIn("等待游戏启动超时", out.decode())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))

    async def test_automatic_exit_before_slot(self):
        await self.exercise(ROOT, None, TEXT_ONLY, automatic=True)

    async def test_automatic_exit_before_game_connects(self):
        (self.folder / "exited").touch()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        proc = await self.launch(port, "-c", WATCH + TEXT_ONLY, "--game-since-ns", "1234",
                                 "--game-exe", str(self.folder / "eldenring.exe"))
        out, err = await asyncio.wait_for(proc.communicate(), 6)
        self.assertEqual(proc.returncode, 0, err)
        self.assert_status("stopped", "game_exited", 0)
        self.assertIn("本次游戏已退出", out.decode())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))

    @unittest.skipUnless(os.name == "nt", "Windows job object")
    async def test_automatic_stop_reaps_stalled_console_and_worker(self):
        # An unresponsive audio worker holds stdout open even if only its
        # parent is killed. Both test processes have independent time limits.
        worker = "import time; print('ready', flush=True); time.sleep(15)"
        console = ("import subprocess, sys, time; "
                   f"subprocess.Popen([sys.executable, '-S', '-B', '-c', {worker!r}]); "
                   "time.sleep(15)")
        spawn = asyncio.create_subprocess_exec
        loop = asyncio.get_running_loop()
        started, exited = loop.create_future(), loop.create_future()

        async def stalled(*args, **kwargs):
            child = await spawn(sys.executable, "-S", "-B", "-c", console,
                                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE)
            started.set_result(child)
            return child

        with patch.object(asyncio, "create_subprocess_exec", stalled):
            server = AsyncMock()
            task = asyncio.create_task(run_console(server, str(self.folder), [], exited))
            try:
                child = await asyncio.wait_for(started, 4)
                self.assertEqual((await asyncio.wait_for(child.stdout.readline(), 4)).strip(), b"ready")
                exited.set_result(None)
                self.assertEqual(await asyncio.wait_for(task, 4), 0)
                self.assertEqual(await asyncio.wait_for(child.stdout.read(), 2), b"")
                server.close.assert_awaited_once()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_automatic_exit_after_title_and_return(self):
        await self.exercise(ROOT, "二号回来", TEXT_ONLY, automatic=True)

    async def test_automatic_user_quit(self):
        await self.exercise(ROOT, "二号回来", TEXT_ONLY, automatic=True, quit_early=True)
        self.assert_status("stopped", "user_stopped", 0)

    async def test_resume_same_slot_after_inactive_lease_without_replaying_input(self):
        await self.exercise(ROOT, "二号回来", TEXT_ONLY, automatic=True, freeze="recover")
        self.assert_status("stopped", "game_exited", 0)

    async def test_no_restart_if_user_quits_during_stall(self):
        await self.exercise(ROOT, "二号回来", TEXT_ONLY, automatic=True, freeze="quit")
        self.assert_status("stopped", "user_stopped", 0)

    async def test_change_world_during_stall_rebuilds_host_before_new_input(self):
        await self.exercise(ROOT, "二号回来", TEXT_ONLY, automatic=True, freeze="world_changed")
        self.assert_status("stopped", "game_exited", 0)

    async def test_game_stops_sending_frames_before_slow_process_exit(self):
        await self.exercise(ROOT, "二号回来", TEXT_ONLY, automatic=True, slow_exit=True)
        self.assert_status("stopped", "game_exited", 0)

    async def test_game_resumes_after_exceeding_the_frame_wait_deadline(self):
        await self.exercise(ROOT, "二号回来", TEXT_ONLY, automatic=True, freeze="long")
        self.assert_status("stopped", "game_exited", 0)

    async def test_missing_write_receipt_then_new_dll_never_replays_the_old_order(self):
        await self.exercise(ROOT, "二号回来", TEXT_ONLY, automatic=True, outage="lost_reply", quit_early=True)
        self.assert_status("stopped", "user_stopped", 0)
        self.assertIn(self.recovery("restored")["stage"], ("game_eof", "game_io"))

    async def test_control_timeout_drops_old_fifo_and_retains_hold(self):
        await self.exercise(ROOT, "二号回来", SLOW_READ + TEXT_ONLY, automatic=True, outage="slow_read")
        self.assert_status("stopped", "game_exited", 0)
        record = self.recovery("restored")
        self.assertEqual((record["stage"], record["tool"]), ("tool_timeout", "get_battlefield"))
        self.assertGreaterEqual(record["elapsed_ms"], 1900)

    async def test_slow_but_complete_read_recovers_on_same_owner(self):
        code = SLOW_READ.replace("await asyncio.sleep(3)", "await asyncio.sleep(2.25)") + TEXT_ONLY
        await self.exercise(ROOT, "二号回来", code, automatic=True, outage="grace")
        self.assert_status("stopped", "game_exited", 0)
        self.assertFalse((self.folder / "voice-recovery.json").exists())
        rows = json.loads((self.folder / "voice-recovery-history.json").read_bytes())
        self.assertEqual([(r["stage"], r["state"], r["tool"]) for r in rows],
                         [("tool_slow", s, "get_battlefield") for s in ("waiting", "restored")])
        self.assertGreaterEqual(rows[0]["elapsed_ms"], 2000)

    async def test_can_quit_during_reconnect_without_game_returning(self):
        await self.exercise(ROOT, "二号回来", TEXT_ONLY, automatic=True, outage="quit")
        self.assert_status("stopped", "user_stopped", 0)

    async def test_without_a_game_watcher_no_automatic_reconnection(self):
        await self.exercise(ROOT, "二号回来", TEXT_ONLY, outage="manual")
        self.assertFalse((self.folder / "voice-recovery.json").exists())

    @unittest.skipUnless(os.environ.get("ECHO_PTT_PLUGIN"), "installed Setup and synthetic PTT sample")
    async def test_installed_embedded_python_and_ptt(self):
        plugin = Path(os.environ["ECHO_PTT_PLUGIN"]).resolve(strict=True)
        sample = ROOT / "build/voice-samples/recall.wav"
        self.assertTrue(sample.is_file())
        code = ("from tools import voice_session as v; original = v.voice_args; "
                "v.voice_args = lambda *a: [s for s in original(*a) "
                "if s not in ('--player-subtitles','--subtitles','overlay')] "
                f"+ ['--json','--replay-wav',{str(sample)!r}]; "
                "raise SystemExit(v.main())")
        await self.exercise(plugin, "/replay 1", code, "--role", "scout", automatic=True)

    async def exercise(self, plugin, text, code, *entry, automatic=False, quit_early=False, slow_exit=False,
                       freeze=None, outage=None, selected=2):
        label = "一二三四五六七八九十"[selected - 1] + "号"
        if selected != 1:
            entry = (*entry, "--slot", str(selected))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if automatic:
            code = WATCH + code
            entry = (*entry, "--game-since-ns", "1234", "--game-exe", str(self.folder / "eldenring.exe"))
        proc = await self.launch(port, "-c", code, *entry, plugin=plugin)
        dll = DLL()

        async def message(text):
            received = (await proc.stdout.readline()).decode()
            self.assertIn(text, received)
            if "dsh" in entry and "--share-transcript" not in entry:
                self.assertNotIn("F3", received)
                if text == "发现" + label:
                    self.assertIn("仅文字", received)

        def send(seq, active=False, slot=True):
            msg = snapshot(dll.session, seq=seq, control="ready" if active else "inactive")
            frame = msg["frame"]
            frame["context"]["control_seq"] = 5 if active else 4
            if not active or not granted:
                frame["grants"] = []
            for target in frame["grants"] + [actor["target"] for actor in frame["party"]]:
                if target["slot"] == selected:
                    target["actor_id"] = actor_id
            if not slot:
                frame["party"] = [a for a in frame["party"] if a["target"]["slot"] != selected]
            if world != "W1":
                frame["context"].update(world_id=world, control_seq=6 if title else 7)
                if title:
                    frame.update(player=None, party=[], grants=[], control="loading")
            if restoring:
                frame["context"].update(control_seq=7 if active else 6)
            dll.writer.write(line(msg))

        async def event(kind):
            while raw := await proc.stderr.readline():
                message = json.loads(raw)
                if kind != "ready":
                    self.assertNotEqual(message["kind"], "ready", "the console must start only once")
                if message["kind"] == kind:
                    return message["data"]
            self.fail(f"no {kind} event")

        async def reconnect(state):
            while True:
                data = await event("reconnect")
                if data["state"] == state:
                    return data
                self.assertNotEqual(data["state"], "restored")

        seq = 12
        async def pump():
            nonlocal seq
            while True:
                send(seq, active=active)
                seq += 1
                await asyncio.sleep(.1)

        active = title = restoring = False
        actor_id = f"A{selected}"
        previous_id = None
        granted = True
        world = "W1"
        sender = None
        try:
            async with asyncio.timeout(30):
                await message("Bridge 已启动")
                await message("等待本次启动" if automatic else "等待游戏连接")
                lease = await dll.connect(port, contract="1.2")
                self.assertFalse(lease["active"])
                send(10, slot=False)
                await message(label + "队友出战")
                self.assertFalse(list(self.folder.glob("voice-*/")))
                if text is None:
                    (self.folder / "exited").touch()
                    await asyncio.wait_for(proc.wait(), 4)
                    self.assertEqual(proc.returncode, 0, await proc.stderr.read())
                    await dll.pump
                    return
                send(11)
                await message("发现" + label)
                sender = asyncio.create_task(pump())
                while not (await dll.next_lease())["active"]:
                    if proc.returncode is not None:
                        self.fail((await proc.stderr.read()).decode())
                active = True
                self.assertEqual((await event("ready"))["slots"], [selected])
                if outage == "grace":
                    (self.folder / "slow-read").touch()
                    self.assertEqual((await event("voice_reset"))["reason"], "waiting for game frame")
                    self.assertEqual((await event("voice_reset"))["reason"], "game frame restored")
                    self.assertTrue(dll.business.empty())
                    while not dll.leases.empty():
                        self.assertTrue((await dll.next_lease())["active"])
                elif outage:
                    endpoint, = self.folder.glob("voice-*/")
                    if outage == "slow_read":
                        proc.stdin.write(b"/hold\n")
                        self.assertTrue((await event("session"))["paused"])
                        (self.folder / "slow-read").touch()
                    else:
                        if outage == "lost_reply":
                            proc.stdin.write((text + "\n").encode())
                            first = await dll.business.get()
                            self.assertEqual(first["call"]["tool"], "move")
                            previous_id = first["call"]["arguments"]["request_id"]
                        sender.cancel()
                        await asyncio.gather(sender, return_exceptions=True)
                        await dll.close()  # No receipt for the outstanding write.
                    if outage == "manual":
                        self.assertEqual(await asyncio.wait_for(proc.wait(), 5), 1)
                        return
                    waiting = await reconnect("waiting")
                    self.assertIn(waiting["reason"], ("disconnected", "unknown_result"))
                    self.assertTrue(endpoint.is_dir())
                    if outage == "quit":
                        self.assert_status("reconnecting", waiting["reason"], None)
                        self.recovery("waiting")
                        proc.stdin.write(b"/quit\n")
                        self.assertEqual(await asyncio.wait_for(proc.wait(), 4), 0)
                        return
                    if outage == "lost_reply":
                        proc.stdin.write((text + "\n").encode())
                        self.assertEqual(await event("rejected"), "reconnecting")
                        # A new game session on the same port does not imply a
                        # new grant. Swap the actor too, so a stale target fails.
                        dll = DLL()
                        actor_id = "A22"
                        world = "W2"
                        granted = False
                        lease = await dll.connect(port, contract="1.2", session="b" * 32)
                        active = lease["active"]
                        sender = asyncio.create_task(pump())
                        while not active:
                            active = (await dll.next_lease())["active"]
                        await asyncio.sleep(.3)
                        proc.stdin.write((text + "\n").encode())
                        self.assertEqual(await event("rejected"), "reconnecting")
                        granted = True
                    await reconnect("restored")
                    self.assertTrue(endpoint.is_dir())
                    if outage == "slow_read":
                        self.assertFalse((self.folder / "slow-read").exists())
                        proc.stdin.write((text + "\n").encode())
                        self.assertEqual(await event("rejected"), "paused")
                        proc.stdin.write(b"/resume\n")
                        self.assertFalse((await event("session"))["paused"])
                    await asyncio.sleep(.3)
                    self.assertTrue(dll.business.empty())
                elif freeze:
                    endpoint, = self.folder.glob("voice-*/")
                    self.assert_status("running", "running", None)
                    sender.cancel()
                    await asyncio.gather(sender, return_exceptions=True)
                    self.assertEqual((await event("voice_reset"))["reason"], "waiting for game frame")
                    await dll.expect_lease(False)
                    if freeze == "quit":
                        proc.stdin.write(b"/quit\n")
                        self.assertEqual(await asyncio.wait_for(proc.wait(), 4), 0)
                        return
                    proc.stdin.write((text + "\n").encode())
                    self.assertEqual((await event("rejected"))["kind"], "start")
                    if freeze == "long":
                        await reconnect("waiting")
                    # A real DLL first reports inactive after the stale lease.
                    # Only after a fresh snapshot can the next heartbeat enable it.
                    active, restoring = False, True
                    sender = asyncio.create_task(pump())
                    await dll.expect_lease(True)
                    await asyncio.sleep(.15)
                    if freeze == "world_changed":
                        world = "W2"
                    active = True
                    if freeze == "world_changed":
                        self.assertEqual((await reconnect("waiting"))["reason"], "world_changed")
                    if freeze in ("world_changed", "long"):
                        await reconnect("restored")
                    else:
                        self.assertEqual((await event("voice_reset"))["reason"], "game frame restored")
                    self.assertTrue(endpoint.is_dir())
                    self.assertTrue(dll.business.empty())
                elif automatic and not quit_early:
                    # A title/loading frame invalidates old bindings, not this
                    # launch. The original session must handle the new world.
                    endpoint, = self.folder.glob("voice-*/")
                    title, world = True, "W2"
                    await event("voice_reset")
                    title = False
                    await event("voice_reset")
                    self.assertTrue(endpoint.is_dir())
                proc.stdin.write((text + "\n").encode())
                command = await dll.business.get()
                self.assertEqual(command["call"]["tool"], "move")
                args = command["call"]["arguments"]
                self.assertEqual(args["targets"], [{"slot": selected, "actor_id": actor_id}])
                self.assertEqual(args["context"]["session_id"], dll.session)
                self.assertEqual(args["context"]["world_id"], world)
                self.assertNotEqual(args["request_id"], previous_id)
                if outage or freeze in ("long", "world_changed"):
                    receipt = dict(request_id=args["request_id"], revision=1, outcomes=[
                        dict(target=args["targets"][0], state="completed", code="arrived")])
                    dll.writer.write(line(dict(v=2, type="result", session_id=dll.session, receipt=receipt)))
                    self.assertEqual(await event("receipt"), receipt)
                if slow_exit:
                    sender.cancel()
                    await reconnect("waiting")
                    self.assertTrue(endpoint.is_dir())
                    self.assertIsNone(proc.returncode)
                # Stop the fake game's periodic writes before signalling game
                # exit. Concurrent frames during loopback shutdown can reset a
                # healthy session on Windows, even after the final receipt.
                if not sender.done():
                    sender.cancel()
                    await asyncio.gather(sender, return_exceptions=True)
                    await dll.writer.drain()
                if automatic and not quit_early:
                    (self.folder / "exited").touch()
                else:
                    proc.stdin.write(b"/quit\n")
                await asyncio.wait_for(proc.wait(), 5)
                self.assertEqual(proc.returncode, 0, await proc.stderr.read())
                await dll.pump
                with self.assertRaises(OSError):
                    await asyncio.open_connection("127.0.0.1", port)
        except TimeoutError:
            if proc.returncode is not None:
                self.fail((await proc.stderr.read()).decode())
            raise
        finally:
            if sender:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            if hasattr(dll, "pump"):
                await dll.close()
