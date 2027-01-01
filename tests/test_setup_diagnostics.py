"""Shareable diagnostics against temporary payloads, with no devices or launcher."""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import er_echo_setup as setup
import setup_diagnostics as diagnostics
import setup_voice as voice


def write(path, content="sample"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class SetupDiagnostics(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.root / "local")))
        self.payload = self.root / "payload"
        self.payload_dir = self.enterContext(patch.object(setup, "payload_dir", return_value=self.payload))
        self.running = self.enterContext(patch.object(setup, "game_running", return_value=False))
        self.enterContext(patch.object(setup, "find_me3_exe", return_value=None))
        self.enterContext(patch.object(setup, "_steam_game_for", return_value=None))
        self.low = self.enterContext(patch.object(diagnostics.permissions, "is_low_integrity", return_value=False))
        self.blocked = self.enterContext(patch.object(
            diagnostics.permissions, "blocked_install_path", return_value=None))
        for owner, attr in ((setup, "install"), (setup, "execute_launch"), (setup, "install_portable_me3"),
                            (voice, "configure"), (voice, "_start"), (voice, "disable")):
            self.enterContext(patch.object(owner, attr, side_effect=AssertionError(attr)))
        self.check = self.enterContext(patch.object(voice, "check_environment"))
        self.target = setup.Target(setup.KIND_ME2, self.root / "private-location" / "Game")
        self.plugin = self.target.plugin_dir
        self.agent = self.root / "secret-location"
        for file in diagnostics._REQUIRED:
            write(self.payload / file)
        write(self.target.root / "eldenring.exe")
        write(self.target.root / "modengine2_launcher.exe")
        write(self.target.root / "config-er-echo.toml", setup.ME2_CONFIG)
        write(self.plugin / "launch-er-echo.bat")
        write(self.plugin / "er_echo.dll")
        write(self.plugin / "mod" / diagnostics._AI)
        write(self.target.ini_path, "[ipc]\ntoken=private-value\n[agent]\nenabled=false")

    def bundle(self):
        write(self.payload / "shared" / voice.PYTHON)
        for name in setup.voice_payload_files(self.payload):
            write(self.payload / "shared" / name)

    def snapshot(self):
        return {p: p.read_bytes() if p.is_file() else None for p in self.root.rglob("*")}

    def check_report(self, report):
        data = json.dumps(report, ensure_ascii=False)
        for private in (self.root.name, "private-location", "secret-location", "private-value",
                        "private-device", "deadbeef" * 8):
            self.assertNotIn(private, data)
        for item in report["issues"]:
            self.assertTrue(item["message"] and item["fix"])
            self.assertIn(item["severity"], ("error", "warning", "info"))
        return {item["code"] for item in report["issues"]}

    def test_me2_default_is_read_only_and_voice_is_optional(self):
        before = self.snapshot()
        with patch.object(voice, "_check_port"):
            report = diagnostics.diagnose(self.target)
        self.assertTrue(report["ok"])
        self.assertEqual(self.check_report(report), set())
        self.assertEqual(report["launch"]["method"], "me2-bat")
        self.assertTrue(report["installation"]["dll"]["matches"])
        self.assertTrue(report["installation"]["ai_binder"]["matches"])
        self.assertFalse(report["voice"]["authorized"])
        self.check.assert_not_called()
        self.assertEqual(before, self.snapshot())

    def test_convergence_uses_command_ai_and_rejects_seamless_voice(self):
        conv = setup.Target(setup.KIND_ME3, self.root / "ConvergenceER")
        (conv.root / "mod").mkdir(parents=True)
        write(conv.root / "me3/Windows/me3.exe")
        write(conv.root / "SeamlessCoop/ersc.dll")
        write(conv.root / "me3/convergence - seamless.me3", setup._CONV_NATIVE + setup._CONV_AI)
        write(conv.plugin_dir / "er_echo.dll")
        write(conv.plugin_dir / "command-ai" / diagnostics._AI, "convergence")
        write(self.payload / "me3/mod" / diagnostics._AI, "convergence")
        write(conv.ini_path, "[agent]\nenabled=false")
        with patch.object(voice, "_check_port"):
            report = diagnostics.diagnose(conv)
        self.assertEqual(self.check_report(report), {"voice_seamless"})
        self.assertTrue(report["launch"]["seamless"])
        self.assertTrue(report["installation"]["ai_binder"]["matches"])

    def test_damage_and_custom_grants_are_reported_without_editing(self):
        write(self.target.ini_path, "[agent]\nenabled=true\nslots=1,2\nperception=party")
        write(self.plugin / "er_echo.dll", "older")
        (self.plugin / "mod" / diagnostics._AI).unlink()
        write(self.target.root / "config-er-echo.toml", "[private-value")
        self.running.return_value = self.low.return_value = True
        self.blocked.return_value = self.target.ini_path
        before = self.snapshot()
        report = diagnostics.diagnose(self.target)
        self.assertFalse(report["ok"])
        self.assertTrue({"game_running", "low_integrity", "install_access_denied", "dll_mismatch",
                         "ai_binder_missing", "launch_config_invalid", "voice_config_conflict"}
                        <= self.check_report(report))
        self.assertEqual(before, self.snapshot())

    def test_enabled_agent_and_busy_local_port_without_service_or_key_disclosure(self):
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
            write(self.target.ini_path, f"[agent]\nenabled=true\nslots=2\nperception=open\ndirectory={self.agent}\nport={port}")
            write(self.agent / "game.key", "deadbeef" * 8)
            report = diagnostics.diagnose(self.target)
            self.assertTrue(report["voice"]["authorized"])
            self.assertEqual(report["voice"]["perception"], "open")
            self.assertTrue(report["voice"]["credentials_valid"])
            self.assertIn("voice_port_busy", self.check_report(report))
        write(self.agent / "game.key", "private-value")
        invalid = diagnostics.diagnose(self.target)
        self.assertIn("voice_credentials_invalid", self.check_report(invalid))

    def test_diagnostic_reports_selected_slots_without_disclosing_nickname(self):
        write(self.agent / "game.key", "deadbeef" * 8)
        for slots, name, warnings in (("3", "青云", set()), ("1, 3", "", {"voice_multiple_slots"})):
            with self.subTest(slots=slots), patch.object(voice, "_check_port"):
                write(self.target.ini_path,
                      f"[agent]\nenabled=true\nslots={slots}\nname={name}\ndirectory={self.agent}\n")
                before = self.snapshot()
                report = diagnostics.diagnose(self.target)
                self.assertTrue(report["ok"])
                self.assertEqual(self.check_report(report), warnings)
                self.assertEqual(report["voice"]["slot"], 3 if name else None)
                self.assertEqual(report["voice"]["slots"], [3] if name else [1, 3])
                self.assertEqual(report["voice"]["named"], bool(name))
                self.assertNotIn("青云", json.dumps(report, ensure_ascii=False))
                self.assertEqual(before, self.snapshot())

    def test_last_session_exposes_only_known_supervisor_fields(self):
        write(self.target.ini_path, f"[agent]\nenabled=true\nslots=2\ndirectory={self.agent}\nport=7811")
        write(self.agent / "game.key", "deadbeef" * 8)
        status = self.agent / "voice-status.json"
        expected = dict(state="failed", reason="frame_timeout", updated_at=1234, exit_code=1)
        write(status, json.dumps(dict(expected, transcript="private-value")))
        report = diagnostics.diagnose(self.target)
        self.check_report(report)
        self.assertEqual(report["voice"]["last_session"], expected)
        for bad in ("{", "x" * 1100, "[]", json.dumps(dict(expected, reason="private-value"))):
            write(status, bad)
            self.assertIsNone(diagnostics.diagnose(self.target)["voice"]["last_session"])

    def test_reconnecting_and_restored_are_read_only_and_do_not_leak_user_input(self):
        write(self.target.ini_path, f"[agent]\nenabled=true\nslots=2\ndirectory={self.agent}\nport=7811")
        write(self.agent / "game.key", "deadbeef" * 8)
        self.assertIsNone(diagnostics.diagnose(self.target)["voice"]["last_recovery"])
        for state, outcome in (("reconnecting", "waiting"), ("running", "restored")):
            with self.subTest(state=state):
                status = dict(state=state, reason="disconnected" if state == "reconnecting" else "running",
                              updated_at=1234, exit_code=None)
                recovery = dict(state=outcome, reason="disconnected", stage="tool_timeout", tool="get_battlefield",
                                elapsed_ms=2020, attempt=2, updated_at=1234)
                write(self.agent / "voice-status.json", json.dumps(status))
                write(self.agent / "voice-recovery.json", json.dumps(dict(recovery, transcript="private-value")))
                before = self.snapshot()
                report = diagnostics.diagnose(self.target)
                self.check_report(report)
                self.assertEqual(report["voice"]["last_session"], status)
                self.assertEqual(report["voice"]["last_recovery"], recovery)
                self.assertTrue(report["ok"])
                self.assertEqual(before, self.snapshot())
        self.check.assert_not_called()

    def test_recovery_limits_and_vocabulary(self):
        from bridge.agent_contract import TOOLS
        self.assertEqual(set(diagnostics._RECOVERY_TOOLS), set(TOOLS))
        record = self.agent / "voice-recovery.json"
        valid = dict(state="waiting", reason="disconnected", stage="game_eof", tool="",
                     elapsed_ms=0, attempt=1, updated_at=1)
        for item in (valid, dict(valid, reason="unknown_result", stage="tool_io", tool="move",
                                 elapsed_ms=86400000, attempt=1000000, updated_at=2**40-1)):
            write(record, json.dumps(item))
            self.assertEqual(diagnostics._last_recovery(self.agent), item)
        for key in valid:
            item = valid.copy()
            del item[key]
            write(record, json.dumps(item))
            self.assertIsNone(diagnostics._last_recovery(self.agent))
        for key, invalid in (("state", ["running"]), ("reason", ["game_exited"]), ("stage", ["private-value"]),
                             ("tool", ["private-value", [], 0]), ("elapsed_ms", [False, -1, 86400001]),
                             ("attempt", [True, 0, 1000001, 1.5]), ("updated_at", [True, 0, 2**40])):
            for value in invalid:
                with self.subTest(key=key, value=value):
                    write(record, json.dumps(dict(valid, **{key: value})))
                    self.assertIsNone(diagnostics._last_recovery(self.agent))
        for bad in ("[]", "{", json.dumps(dict(valid, junk="x"*1024))):
            write(record, bad)
            self.assertIsNone(diagnostics._last_recovery(self.agent))
        for reason, code in (("running", None), ("disconnected", 1)):
            write(self.agent / "voice-status.json", json.dumps(dict(state="reconnecting", reason=reason,
                                                                    updated_at=1, exit_code=code)))
            self.assertIsNone(diagnostics._last_session(self.agent))

    def test_recovery_history_private_rolling_and_reloaded_after_exit(self):
        from tools.voice_game import HISTORY_FILE, HISTORY_LIMIT
        from tools.voice_session import RecoveryLog
        from agent.stdio import SessionLost
        write(self.target.ini_path, f"[agent]\nenabled=true\nslots=2\ndirectory={self.agent}\nport=7811")
        write(self.agent / "game.key", "deadbeef" * 8)
        runtime = self.agent / "voice-test"
        runtime.mkdir()
        self.enterContext(patch.dict(os.environ, ER_ECHO_VOICE_WATCH="1", ER_ECHO_AGENT_DIR=str(runtime)))
        history = self.agent / HISTORY_FILE
        log = RecoveryLog()
        log.model("provider_error", dict(error="TimeoutError", text="private-value", elapsed_ms=1000))
        log.model("provider_time", dict(status="returned", elapsed_ms=500))
        log.update("waiting", 1, reason="disconnected",
                   fault=SessionLost("private-value", stage="tool_timeout", tool="get_battlefield"))
        log.update("waiting", 2, reason="disconnected")
        log.update("restored", 2, model_context="preserved")
        next_log = RecoveryLog()
        next_log.update("waiting", 1, reason="frame_timeout")
        before = self.snapshot()
        report = diagnostics.diagnose(self.target)
        self.check_report(report)
        items = report["voice"]["recovery_history"]
        self.assertEqual([e["stage"] for e in items], ["model_timeout"]*2 + ["tool_timeout"]*2 + ["voice_host"])
        self.assertEqual(items[3]["model_context"], "preserved")
        self.assertEqual(before, self.snapshot())
        self.assertNotIn("private-value", history.read_text(encoding="utf-8"))
        malicious = dict(items[0], tool="private-value")
        write(history, json.dumps([malicious, dict(items[0], text="private-value")]))
        self.assertEqual(diagnostics.diagnose(self.target)["voice"]["recovery_history"], items[:1])
        write(history, json.dumps([items[0]] * (HISTORY_LIMIT + 10)))
        next_log = RecoveryLog()
        next_log.frame_wait(None)
        self.assertEqual(len(diagnostics.diagnose(self.target)["voice"]["recovery_history"]), HISTORY_LIMIT)
        for bad in ("{", "x"*16385, "[1,2]", "{}"):
            write(history, bad)
            self.assertEqual(diagnostics.diagnose(self.target)["voice"]["recovery_history"], [])

    def test_missing_payload_loader_and_stale_target(self):
        (self.target.root / "modengine2_launcher.exe").unlink()
        (self.payload / "shared/er_echo.dll").unlink()
        write(self.payload / "shared/secret-location/game.key", "private-value")
        report = diagnostics.diagnose(self.target, check_voice=True)
        self.assertTrue({"loader_missing", "payload_incomplete", "payload_private_data"}
                        <= self.check_report(report))
        self.check.assert_not_called()
        (self.target.root / "eldenring.exe").unlink()
        self.payload_dir.side_effect = SystemExit("private-value")
        self.assertEqual(self.check_report(diagnostics.diagnose(self.target)),
                         {"target_unrecognized", "payload_unavailable"})

    def test_no_payload_or_target_never_starts_a_subprocess_for_voice(self):
        self.payload_dir.side_effect = SystemExit("private-value")
        report = diagnostics.diagnose(check_voice=True)
        self.assertFalse(report["ok"])
        self.assertFalse(report["payload"]["complete"])
        self.assertEqual(self.check_report(report), {"payload_unavailable", "target_not_selected"})
        self.check.assert_not_called()

    def test_environment_summary_is_opt_in_and_no_names_or_exceptions_escape(self):
        self.assertIn("voice_bundle_missing", self.check_report(diagnostics.diagnose(check_voice=True)))
        self.check.assert_not_called()
        self.bundle()
        self.check.return_value = dict(model="SenseVoice", inputs=[], outputs=["private-device"],
                                       voices=["private-value"], chinese_voice=False)
        report = diagnostics.diagnose(check_voice=True)
        self.assertEqual(self.check_report(report),
                         {"target_not_selected", "voice_no_input", "voice_no_chinese_tts"})
        self.assertEqual(report["voice"]["environment"]["outputs"], 1)
        self.check.side_effect = RuntimeError("private-value")
        self.assertIn("voice_runtime_failed", self.check_report(diagnostics.diagnose(check_voice=True)))
