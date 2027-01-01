"""Voice Assistant integration boundaries without user credentials or audio hardware."""
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import er_echo_setup as setup
import setup_voice as voice


class VoiceAssistant(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.root / "local")))
        self.running = self.enterContext(patch.object(setup, "game_running", return_value=False))
        self.target = setup.Target(setup.KIND_ME2, self.root / "原版 Game")
        self.plugin = self.target.plugin_dir
        self.plugin.mkdir(parents=True)
        self.ini = self.target.ini_path
        self.original = ("\ufeff[ipc]\r\ntoken=custom\r\n[agent]\r\nenabled=false\r\n; keep\r\n"
                         "[clone]\r\nprofiles=旧档案.json\r\n[i18n]\r\nlanguage=ja\r\n").encode()
        self.ini.write_bytes(self.original)
        self.payload = self.root / "payload"
        (self.payload / "shared").mkdir(parents=True)
        for folder in (self.payload / "shared", self.plugin):
            (folder / "er_echo.dll").write_bytes(b"current")
        self.enterContext(patch.object(setup, "payload_dir", return_value=self.payload))
        self.install = self.enterContext(patch.object(setup, "install", return_value=dict(plugin=self.plugin)))
        self.check = self.enterContext(patch.object(voice, "check_environment", return_value={"model": "ok"}))
        self.port = self.enterContext(patch.object(voice, "_check_port"))
        self.run = self.enterContext(patch.object(voice, "_start", side_effect=self.init))

    def init(self, module, *args, directory=None, **kwargs):
        if module == "bridge.agent_server":
            self.assertEqual(args, ("init",))
            directory.mkdir(parents=True)
            (directory / "game.key").write_bytes(b"f" * 64)

    def configure(self):
        return voice.configure(self.target, log=lambda _: None)

    def test_credential_scoping_reconfiguration_and_disable(self):
        self.configure()
        grant = voice.access(self.target)
        self.assertTrue(grant.enabled)
        self.assertTrue(self.install.call_args.kwargs["keep_profiles"])
        self.assertNotEqual(grant.directory, voice.access(setup.Target(
            setup.KIND_ME3, self.root / "ConvergenceER")).directory)
        self.assertFalse(grant.directory.is_relative_to(self.plugin))
        self.assertFalse(list(self.plugin.rglob("game.key")))
        updated = self.ini.read_bytes()
        self.assertIn(b"slots=1\r\nperception=open\r\nport=7811", updated)
        self.configure()
        self.run.assert_called_once()
        self.assertEqual(self.ini.read_bytes(), updated)
        voice.disable(self.target)
        self.assertEqual(self.ini.read_bytes(), self.original)
        self.assertTrue((grant.directory / "game.key").is_file())
        with self.assertRaises(ValueError):
            voice.start("game", self.target)

    def test_existing_manual_agent_is_preserved_without_widening(self):
        self.ini.write_bytes(b"[agent]\nenabled=true\nslots=1,2\nperception=party\n")
        old = self.ini.read_bytes()
        with self.assertRaises(ValueError):
            self.configure()
        self.assertEqual(self.ini.read_bytes(), old)
        self.install.assert_not_called()
        self.run.assert_not_called()
        private = self.root / "manual"
        self.init("bridge.agent_server", "init", directory=private)
        old = f"[agent]\nenabled=true\nslots=2\nport=30221\ndirectory={private}\n".encode()
        self.ini.write_bytes(old)
        self.configure()
        self.assertEqual(self.ini.read_bytes(), old)
        voice.start("game", self.target, role="guard", tts=True)
        self.run.assert_called_once_with("tools.voice_session", "--port", "30221", "--role",
                                         "guard", "--tts", "--perception", "open", "--slot", "2",
                                         directory=private, console=True)

    def test_choose_slot_and_name_without_touching_the_roster_or_changing_credentials(self):
        self.launch_fixture()
        voice.configure(self.target, slot=2, name="小月", log=lambda _: None)
        original = voice.access(self.target)
        self.assertEqual((original.slot, original.name), (2, "小月"))
        before = self.ini.read_bytes()
        self.configure()
        self.assertEqual(self.ini.read_bytes(), before)
        self.run.reset_mock()
        voice.launch_game(self.target, slot=1, name="夏洛", provider="dsh", log=lambda _: None)
        changed = voice.access(self.target)
        self.assertEqual((changed.slots, changed.name), ((1,), "夏洛"))
        self.assertEqual(changed.directory, original.directory)
        self.assertEqual(self.ini.read_bytes(), before.replace(b"slots=2", b"slots=1").replace(
            "name=小月".encode(), "name=夏洛".encode()))
        args = self.run.call_args.args
        self.assertEqual(args[args.index("--slot") + 1], "1")
        self.assertEqual(args[args.index("--name") + 1], "夏洛")
        voice.configure(self.target, agent_only=True, slot=10)
        self.assertEqual(voice.access(self.target).name, "夏洛")
        voice.configure(self.target, agent_only=True, name="")
        self.assertNotIn(b"name=", self.ini.read_bytes())
        self.assertEqual(voice.access(self.target).slot, 10)
        self.assertEqual((original.directory / "game.key").read_bytes(), b"f"*64)

    def test_name_and_slot_validation_precedes_side_effects(self):
        dispatch = self.launch_fixture()
        for kwargs in [dict(slot=0), dict(slot=True), dict(slot=11),
                       *(dict(name=bad) for bad in ["a", "名字\nslots=1", "一号", "回来", "a"*17])]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                voice.launch_game(self.target, **kwargs)
            with self.assertRaises(ValueError):
                voice.configure(self.target, **kwargs)
        self.assertEqual(self.original, self.ini.read_bytes())
        self.install.assert_not_called()
        self.run.assert_not_called()
        dispatch.assert_not_called()

    def test_role_preview_uses_the_selected_slot_and_name_with_tts(self):
        voice.start("role", tts=True, slot=3, name="露娜")
        args = self.run.call_args.args
        self.assertEqual(args[args.index("--tts") + 1], "sapi")
        self.assertEqual(args[args.index("--slots") + 1], "3")
        self.assertEqual(args[args.index("--name") + 1], "露娜")

    def test_group_authorization_is_explicit_and_never_narrowed_by_voice(self):
        self.launch_fixture()
        self.configure()
        voice.configure(self.target, agent_only=True, slots=[1, 3, 10])
        grant = voice.access(self.target, multi=True)
        self.assertEqual(grant.slots, (1, 3, 10))
        self.assertIsNone(grant.slot)
        before = self.ini.read_bytes()
        with self.assertRaises(ValueError):
            voice.launch_game(self.target, slot=1)
        with self.assertRaises(ValueError):
            voice.configure(self.target, slot=3)
        with self.assertRaises(ValueError):
            voice.configure(self.target, agent_only=True, slots=[1, 1])
        self.assertEqual(self.ini.read_bytes(), before)
        voice.disable(self.target)
        self.assertEqual(self.ini.read_bytes(), self.original)

    def test_agent_only_initializes_in_process_and_reuses_private_key(self):
        from bridge.agent_local import initialize

        with patch("bridge.agent_local.initialize", wraps=initialize) as init:
            result, report = voice.configure(self.target, agent_only=True)
            self.assertEqual(result["plugin"], self.plugin)
            self.assertIsNone(report)
            grant = voice.access(self.target)
            self.assertTrue(grant.enabled)
            self.assertIn(b"slots=1\r\nperception=open", self.ini.read_bytes())
            self.assertEqual((grant.directory / "game.key").stat().st_size, 64)
            self.assertFalse((grant.directory / "endpoint.json").exists())
            _, again = voice.configure(self.target, agent_only=True, authorize_only=True)
            self.assertIsNone(again)
            init.assert_called_once_with(grant.directory)
        self.install.assert_called_once()
        self.run.assert_not_called()
        self.check.assert_not_called()

    def test_agent_only_still_rejects_custom_grant_and_damaged_key(self):
        self.ini.write_bytes(b"[agent]\nenabled=true\nslots=1,2\n")
        with self.assertRaises(ValueError):
            voice.configure(self.target, agent_only=True)
        self.ini.write_bytes(self.original)
        private = voice.access(self.target).directory
        private.mkdir(parents=True)
        (private / "game.key").write_bytes(b"bad")
        with self.assertRaises(ValueError):
            voice.configure(self.target, agent_only=True)
        self.assertEqual(self.original, self.ini.read_bytes())
        self.install.assert_not_called()
        self.run.assert_not_called()
        self.check.assert_not_called()

    def test_game_running_corrupt_model_or_private_key_prevent_install(self):
        self.running.return_value = True
        with self.assertRaises(RuntimeError):
            self.configure()
        self.running.return_value = False
        self.check.side_effect = RuntimeError("broken ASR")
        with self.assertRaises(RuntimeError):
            self.configure()
        self.check.side_effect = None
        private = voice.access(self.target).directory
        private.mkdir(parents=True)
        (private / "game.key").write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            self.configure()
        self.install.assert_not_called()
        self.assertEqual(self.ini.read_bytes(), self.original)
        self.assertEqual((private / "game.key").read_bytes(), b"invalid")

    def test_install_failure_does_not_enable_agent(self):
        self.install.side_effect = PermissionError()
        with self.assertRaises(PermissionError):
            self.configure()
        self.assertEqual(self.ini.read_bytes(), self.original)

    def test_tests_never_create_bridge_or_authorize(self):
        voice.start("mic", role="guard", tts=True)
        self.run.assert_called_with("echo_voice", "--ptt-test", "--asr", "sensevoice", console=True)
        voice.start("role", role="scout")
        self.assertIn("--role-test", self.run.call_args.args)
        self.assertNotIn("directory", self.run.call_args.kwargs)
        self.assertEqual(self.ini.read_bytes(), self.original)
        self.install.assert_not_called()

    def test_profile_fallback_to_seamless_is_rejected(self):
        target = setup.Target(setup.KIND_ME3, self.root / "conv")
        (target.root / "me3").mkdir(parents=True)
        (target.root / "me3/convergence.me3").touch()
        plan = setup.LaunchPlan(target.kind, True, script=target.root / "me3/convergence - seamless.me3")
        with self.assertRaises(ValueError):
            voice.require_single_player(target, plan)

    def launch_fixture(self, target=None):
        target = target or self.target
        plan = setup.LaunchPlan(target.kind, True, method="me3", command=["me3", "launch"],
                                script=target.root / "single.me3")
        self.enterContext(patch.object(setup, "plan_launch", return_value=plan))
        self.enterContext(patch.object(voice, "bundled", return_value=True))
        self.enterContext(patch.object(voice.time, "time_ns", return_value=123456789))
        return self.enterContext(patch.object(setup, "_run_detached"))

    def test_first_launch_authorizes_in_place_and_next_launch_reuses_access(self):
        dispatch = self.launch_fixture()
        order = []
        dispatch.side_effect = lambda *_: order.append("game")

        def start(module, *args, **kwargs):
            order.append(module)
            self.init(module, *args, **kwargs)
            return "child"

        self.run.side_effect = start
        result = voice.launch_game(self.target, role="guard", tts=True, log=lambda _: None)
        self.assertEqual(result, ("child", {"model": "ok"}))
        self.assertEqual(order, ["bridge.agent_server", "game", "tools.voice_session"])
        grant = voice.access(self.target)
        self.assertTrue(grant.enabled)
        self.run.assert_called_with("tools.voice_session", "--port", "7811", "--game-since-ns",
                                    "123456789", "--role", "guard", "--tts", "--perception", "open",
                                    "--slot", "1", "--game-exe",
                                    str(self.target.root / "eldenring.exe"), directory=grant.directory,
                                    console=True, minimize=True)
        before = self.ini.read_bytes()
        self.assertIn(b"language=ja", before)
        self.assertIn("旧档案.json".encode(), before)
        self.assertEqual(voice.launch_game(self.target, log=lambda _: None), ("child", None))
        self.assertEqual(self.ini.read_bytes(), before)
        self.assertEqual(order[3:], ["game", "tools.voice_session"])
        self.install.assert_not_called()
        self.check.assert_called_once()

    def test_open_perception_migrates_old_preset_and_never_changes_keys_or_mic_consent(self):
        dispatch = self.launch_fixture()
        self.configure()
        grant = voice.access(self.target)
        self.assertEqual(grant.perception, "open")
        before = self.ini.read_bytes().replace(b"perception=open", b"perception=shared")
        self.ini.write_bytes(before)
        self.assertTrue(voice.access(self.target).legacy_perception)
        self.assertEqual(voice.access(self.target).perception, "open")
        with self.assertRaises(ValueError):
            voice.launch_game(self.target, provider="dsh", perception="party")
        self.assertEqual(self.ini.read_bytes(), before)
        dispatch.assert_not_called()
        voice.launch_game(self.target, provider="dsh", log=lambda _: None)
        self.assertEqual(voice.access(self.target).perception, "open")
        after = self.ini.read_bytes()
        self.assertEqual(after, before.replace(b"perception=shared", b"perception=open"))
        for run in (None, lambda: voice.start("game", self.target),
                    lambda: voice.launch_game(self.target, provider="dsh", log=lambda _: None)):
            if run:
                run()
            args = self.run.call_args.args
            self.assertEqual(args[args.index("--perception") + 1], "open")
            self.assertNotIn("--share-transcript", args)
        voice.configure(self.target, agent_only=True)
        self.assertEqual(self.ini.read_bytes(), after)
        self.ini.write_bytes(before)
        voice.configure(self.target, agent_only=True, perception="shared")
        self.assertEqual(self.ini.read_bytes(), after)
        self.assertEqual(voice.access(self.target), grant)
        self.assertEqual((grant.directory / "game.key").read_bytes(), b"f" * 64)

    def test_convergence_tracks_steam_game_and_custom_port(self):
        target = setup.Target(setup.KIND_ME3, self.root / "法魂", game_dir=self.target.root)
        target.plugin_dir.mkdir(parents=True)
        (target.plugin_dir / "er_echo.dll").write_bytes(b"current")
        private = self.root / "private"
        self.init("bridge.agent_server", "init", directory=private)
        target.ini_path.write_text(f"[agent]\nenabled=true\nslots=2\nport=30420\ndirectory={private}\n",
                                   encoding="utf-8")
        dispatch = self.launch_fixture(target)
        voice.launch_game(target, log=lambda _: None)
        dispatch.assert_called_once()
        self.run.assert_called_once_with("tools.voice_session", "--port", "30420", "--game-since-ns",
                                         "123456789", "--perception", "open", "--slot", "2", "--game-exe",
                                         str(self.target.root / "eldenring.exe"),
                                         directory=private, console=True, minimize=True)
        self.check.assert_not_called()

    def test_provider_presets_forward_only_explicit_options(self):
        dispatch = self.launch_fixture()
        for provider, role, share, minimize in (
                ("dsh", None, False, False), ("mcode", None, False, False),
                ("dsh", None, True, True), ("local", None, False, True),
                ("console", "guard", False, True)):
            with self.subTest(provider=provider, share=share):
                self.ini.write_bytes(self.original)
                self.check.reset_mock()
                self.run.reset_mock()
                voice.launch_game(self.target, provider=provider, role=role,
                                  share_transcript=share, log=lambda _: None)
                if not minimize:
                    self.check.assert_not_called()
                    self.run.assert_any_call("echo_voice", "--help")
                else:
                    self.check.assert_called_once()
                options = ["--provider", provider]
                if role:
                    options += ["--role", role]
                if share:
                    options.append("--share-transcript")
                grant = voice.access(self.target)
                self.run.assert_called_with("tools.voice_session", "--port", "7811", "--game-since-ns",
                                            "123456789", *options, "--perception", "open", "--slot", "1", "--game-exe",
                                            str(self.target.root / "eldenring.exe"), directory=grant.directory,
                                            console=True, minimize=minimize)
        self.assertEqual(dispatch.call_count, 5)

    def test_hands_free_requires_explicit_sharing_and_forwards_mode(self):
        dispatch = self.launch_fixture()
        for mode in ("free", "wake"):
            with self.subTest(mode=mode):
                with self.assertRaises(ValueError):
                    voice.launch_game(self.target, provider="dsh", listen=mode)
                self.ini.write_bytes(self.original)
                voice.launch_game(self.target, provider="dsh", share_transcript=True, listen=mode,
                                  log=lambda _: None)
                args = self.run.call_args.args
                self.assertIn("--share-transcript", args)
                self.assertEqual(args[args.index("--listen")+1], mode)
        self.assertEqual(dispatch.call_count, 2)

    def test_invalid_providers_fail_before_install_and_game_launch(self):
        dispatch = self.launch_fixture()
        for options in (dict(provider="stdio"), dict(provider="dsh", role="scout"),
                        dict(provider="local", role="guard"), dict(provider="mcode", share_transcript=True),
                        dict(provider="dsh", share_transcript="false"), dict(share_transcript=True),
                        dict(provider="local", share_transcript=True), dict(provider="console", role="external")):
            with self.subTest(**options), self.assertRaises(ValueError):
                voice.launch_game(self.target, **options)
        dispatch.assert_not_called()
        self.install.assert_not_called()
        self.run.assert_not_called()
        self.assertEqual(self.original, self.ini.read_bytes())

    @unittest.skipUnless(os.name == "nt", "Windows console")
    def test_text_window_not_minimized(self):
        exe = self.payload / "shared" / voice.PYTHON
        exe.parent.mkdir(parents=True)
        exe.touch()
        with patch.object(voice.subprocess, "Popen") as spawn:
            for minimized in (True, False):
                self.start_saved("tools.voice_session", "--game-since-ns", "123", "--provider", "dsh",
                                 console=True, minimize=minimized)
                startup = spawn.call_args.kwargs["startupinfo"]
                if minimized:
                    self.assertEqual(startup.wShowWindow, 7)
                else:
                    self.assertIsNone(startup)

    def test_preflight_and_cancelled_launch_do_not_spawn_voice(self):
        dispatch = self.launch_fixture()
        with patch.object(voice, "bundled", return_value=False), self.assertRaises(RuntimeError):
            voice.launch_game(self.target)
        self.port.side_effect = RuntimeError("busy")
        with self.assertRaises(RuntimeError):
            voice.launch_game(self.target)
        self.assertEqual(self.ini.read_bytes(), self.original)
        self.port.side_effect = None
        self.configure()
        self.run.reset_mock()
        self.running.return_value = True
        with self.assertRaises(SystemExit):
            voice.launch_game(self.target)
        dispatch.assert_not_called()
        self.running.return_value = False
        dispatch.side_effect = SystemExit("cancelled")
        with self.assertRaisesRegex(SystemExit, "cancelled"):
            voice.launch_game(self.target, admin=True, log=lambda _: None)
        self.run.assert_not_called()

    def test_old_plugin_updated_once_before_voice_launch(self):
        dispatch = self.launch_fixture()
        old = self.plugin / "er_echo.dll"
        old.write_bytes(b"previous")

        def upgrade(*_, **kwargs):
            self.assertEqual(kwargs["loader"], "me3")
            self.assertTrue(kwargs["keep_profiles"])
            dispatch.assert_not_called()
            old.write_bytes(b"current")
            return dict(plugin=self.plugin)

        self.install.side_effect = upgrade
        voice.launch_game(self.target, log=lambda _: None)
        self.install.assert_called_once()
        dispatch.assert_called_once()
        self.assertTrue(voice.access(self.target).enabled)

    def test_voice_spawn_failure_does_not_relaunch_game(self):
        dispatch = self.launch_fixture()
        self.configure()
        self.run.side_effect = OSError("console unavailable")
        with self.assertRaisesRegex(RuntimeError, "console unavailable"):
            voice.launch_game(self.target, log=lambda _: None)
        dispatch.assert_called_once()
        self.assertTrue(voice.access(self.target).enabled)

    def test_port_in_use(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            with self.assertRaises(RuntimeError):
                self.port_saved(sock.getsockname()[1])

    port_saved = staticmethod(voice._check_port)
    start_saved = staticmethod(voice._start)
