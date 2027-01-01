"""Public headless interface: no personal accounts, GUI, game, audio or network."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from setup_agent import write_manifest


class SetupCLI(unittest.TestCase):
    def setUp(self):
        self.script = Path(os.environ.get("ECHO_AGENT_SCRIPT", ROOT / "tools/setup_agent.py")).resolve()
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="排障 QA "))).resolve()
        self.game = self.tmp / "Game"
        self.game.mkdir()
        for name in ("eldenring.exe", "modengine2_launcher.exe"):
            (self.game / name).touch()
        self.env = dict(os.environ, LOCALAPPDATA=str(self.tmp / "local"), APPDATA=str(self.tmp / "roaming"),
                        ER_ECHO_AGENT_DIR=str(self.tmp / "not-a-key"), PYTHONPATH=str(self.tmp / "ignore"))

    def cli(self, *args, script=None, expected=0):
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", script or self.script, *args]
        p = subprocess.run(cmd, cwd=self.tmp, env=self.env, capture_output=True, timeout=15)
        self.assertEqual(p.returncode, expected, (p.stdout, p.stderr))
        self.assertEqual(len(p.stdout.splitlines()), 1)
        output = json.loads(p.stdout)
        self.assertEqual(output["schema"], "er-echo.setup/1")
        self.assertEqual(output["ok"], expected == 0)
        return output

    def test_clients_absolute_python_no_user_file_replacement(self):
        for name, ext in (("dsh", ".yaml"), ("codex", ".toml"), ("generic", ".json"), ("mcode", ".json")):
            with self.subTest(client=name):
                output = self.tmp / (name + ext)
                args = ["client", "--client", name, "--output", output]
                data = self.cli(*args)
                original = output.read_bytes()
                if name == "dsh":
                    item, = json.loads(original)[0]["insert"]
                    self.assertEqual(item["name"], "@deepseek-ai/dsh-mcp-manager/server")
                    self.assertEqual(data["start_argv"][1:4], ["web", "--patch", str(output)])
                    service = item["config"]
                elif name == "codex":
                    service = tomllib.loads(original.decode())["mcp_servers"]["er_echo_setup"]
                else:
                    service = json.loads(original)["mcpServers"]["er_echo_setup"]
                self.assertEqual(Path(service["command"]), Path(sys.executable).resolve())
                self.assertEqual(service["args"], ["-I", "-B", "-X", "utf8", str(self.script), "mcp"])
                self.assertNotIn("env", service)
                self.assertNotIn(b"not-a-key", original)
                self.assertEqual(self.cli(*args, expected=2)["code"], "exists")
                self.assertEqual(output.read_bytes(), original)

    def test_preview_and_bad_input_do_not_install_or_authorize(self):
        data = self.cli("setup", "--game", self.game, "--agent")
        self.assertTrue(data["authorize_agent"])
        self.assertEqual(data["slots"], [1])
        self.assertEqual(data["name"], "")
        self.assertFalse(data["apply"])
        self.assertFalse((self.game / "mods").exists())
        self.assertFalse((self.tmp / "local/ER-Echo").exists())
        self.assertEqual(self.cli("setup", "--game", self.game, "--app", expected=2)["code"], "invalid_arguments")
        self.assertEqual(self.cli("client", "--client", "dsh", "--scope", "game", expected=2)["code"],
                         "game_required")
        self.assertEqual(self.cli("doctor", "--game", "Game", expected=2)["code"], "local_path_required")

    def test_launch_preview_and_dispatch_use_only_authorized_listening_modes(self):
        import setup_agent as entry
        entry.load_setup()
        target, plan = SimpleNamespace(edition="base"), SimpleNamespace(method="me2-bat")
        grant = SimpleNamespace(enabled=True, port=7811, perception="open", slot=4, slots=(4,), name="露娜")
        self.enterContext(patch.object(entry, "single", return_value=(target, plan)))
        self.enterContext(patch.object(entry, "access", return_value=grant))
        self.enterContext(patch.object(entry, "clients", return_value={"dsh": True, "mcode": True}))
        self.enterContext(patch.object(entry.setup, "game_running", return_value=False))
        self.enterContext(patch.object(entry.voice, "_check_port"))
        raw = self.enterContext(patch.object(entry.setup, "execute_launch"))
        dispatch = self.enterContext(patch.object(entry.voice, "launch_game",
                                                  return_value=(SimpleNamespace(pid=42), None)))
        base = ["launch", "--game", str(self.game), "--provider"]
        for provider, flags, mode in (
            ("dsh", ["--tts"], "text"),
            ("dsh", ["--share-transcript"], "ptt"),
            ("dsh", ["--share-transcript", "--listen", "ptt"], "ptt"),
            ("dsh", ["--share-transcript", "--listen", "free", "--tts"], "free"),
            ("dsh", ["--share-transcript", "--listen", "wake"], "wake"),
            ("mcode", ["--tts"], "text"),
            ("console", [], "ptt"),
            ("console", ["--listen", "free"], "free"),
            ("console", ["--listen", "wake", "--role", "guard"], "wake"),
            ("local", ["--listen", "ptt"], "ptt"),
        ):
            with self.subTest(provider=provider, flags=flags):
                dispatch.reset_mock()
                args = entry.arguments([*base, provider, *flags])
                preview = entry.action(args)
                dispatch.assert_not_called()
                self.assertEqual(preview["listen"], mode)
                self.assertEqual(preview["perception"], "open")
                self.assertEqual((preview["slot"], preview["name"]), (4, "露娜"))
                self.assertEqual("tactics" in preview, provider == "dsh" and mode in ("free", "wake"))
                self.assertIs(preview["microphone"], mode != "text")
                args.apply = True
                self.assertEqual(entry.action(args)["session_pid"], 42)
                dispatch.assert_called_once()
                options = dispatch.call_args.kwargs
                self.assertEqual(options["provider"], provider)
                self.assertEqual(options["listen"], mode if mode != "text" else "ptt")
                self.assertIs(options["tts"], "--tts" in flags)
                self.assertIs(options["share_transcript"], "--share-transcript" in flags)
        dispatch.reset_mock()
        for flags in (["dsh", "--listen", "free"], ["mcode", "--listen", "wake"],
                      ["mcode", "--share-transcript"], ["console", "--share-transcript"],
                      ["off", "--listen", "ptt"], ["local", "--listen", "free"]):
            with self.subTest(invalid=flags):
                with self.assertRaises(entry.Problem) as error:
                    entry.action(entry.arguments([*base, *flags, "--apply"]))
                self.assertEqual(error.exception.code, "invalid_options")
        dispatch.assert_not_called()
        raw.assert_not_called()

    def test_reconfigure_single_companion_and_mcp_without_widening_an_existing_grant(self):
        import setup_agent as entry
        entry.load_setup()
        target = entry.setup.probe(self.game)
        target.plugin_dir.mkdir(parents=True)
        private = self.tmp / "本机授权"
        private.mkdir()
        (private / "game.key").write_bytes(b"1" * 64)
        target.ini_path.write_text(f"[agent]\nenabled=true\nslots=2\ndirectory={private}\n", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, self.env))
        self.enterContext(patch.object(entry.setup, "game_running", return_value=False))
        self.enterContext(patch.object(entry.voice, "_check_port"))
        self.enterContext(patch.object(entry.setup, "install", return_value={"plugin": str(target.plugin_dir)}))
        self.enterContext(patch.object(entry, "doctor", return_value={"ok": True}))

        def run(*flags):
            return entry.action(entry.arguments(["setup", "--game", str(self.game), "--agent", *flags]))

        self.assertEqual(run()["slots"], [2])
        planned = run("--slot", "1", "--name", "白露")
        self.assertEqual(planned["previous_slots"], [2])
        self.assertEqual((planned["slot"], planned["name"]), (1, "白露"))
        self.assertEqual(run()["slots"], [2])
        run("--slot", "1", "--name", "白露", "--apply")
        self.assertEqual(run()["slots"], [1])
        self.assertEqual(run()["name"], "白露")
        run("--clear-name", "--apply")
        self.assertEqual(run()["name"], "")
        run("--slots", "1", "3", "--apply")
        self.assertEqual(run()["slots"], [1, 3])
        with self.assertRaises(entry.Problem):
            run("--slot", "1", "--apply")
        with self.assertRaises(entry.Problem):
            run("--provider", "dsh", "--no-share-transcript", "--no-tts", "--apply")
        self.assertEqual(run()["slots"], [1, 3])
        self.assertEqual((private / "game.key").read_bytes(), b"1" * 64)

    def test_independent_verify_without_payload_imports(self):
        folder = self.tmp / "业务包"
        (folder / "_internal/payload/shared/tools").mkdir(parents=True)
        script = folder / "ER-Echo-Agent.py"
        shutil.copyfile(self.script, script)
        for path in ("AGENTS.md", "ER-Echo-Setup.exe", "_internal/payload/shared/er_echo.dll",
                     "_internal/payload/shared/tools/er_echo_setup.py"):
            (folder / path).write_bytes(b"placeholder")
        write_manifest(folder)
        self.assertEqual(self.cli("verify", script=script)["checked"], 5)
        (folder / "ER-Echo-Setup.exe").write_bytes(b"changed")
        (folder / "_internal/payload/shared/tools/er_echo_setup.py").unlink()
        report = self.cli("verify", script=script, expected=2)
        self.assertEqual(report["changed"], ["ER-Echo-Setup.exe"])
        self.assertEqual(report["missing"], ["_internal/payload/shared/tools/er_echo_setup.py"])
        self.assertEqual(self.cli("doctor", script=script, expected=2)["code"], "payload_missing")

    def test_setup_mcp_does_not_offer_writes_or_accept_extra_arguments(self):
        cfg = self.cli("client", "--client", "generic")["config"]["mcpServers"]["er_echo_setup"]
        requests = [
            dict(id=0, method="initialize", params={"protocolVersion": "2025-06-18"}),
            dict(method="notifications/initialized"),
            dict(id=1, method="tools/list"),
            dict(id=2, method="tools/call", params=dict(name="setup_doctor", arguments={"game": str(self.game)})),
            dict(id=3, method="tools/call", params=dict(name="setup_doctor", arguments={"apply": True})),
            dict(id=4, method="tools/call", params=dict(name="move")),
            dict(id=5, method="tools/call", params=dict(name="setup_doctor", arguments={"check_voice": True})),
            dict(id=6, method="tools/call", params=dict(name="setup_detect", arguments={})),
            dict(id=7, method="tools/call", params=dict(name="setup_detect", arguments={"listen": "free"})),
        ]
        lines = "".join(json.dumps(dict(jsonrpc="2.0", **obj)) + "\n" for obj in requests)
        p = subprocess.run([cfg["command"], *cfg["args"]], env=self.env, cwd=self.tmp,
                           input=lines.encode(), capture_output=True, timeout=15)
        self.assertEqual(p.returncode, 0, p.stderr)
        replies = {item["id"]: item for item in map(json.loads, p.stdout.splitlines())}
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual({t["name"] for t in replies[1]["result"]["tools"]},
                         {"setup_verify", "setup_detect", "setup_doctor"})
        doctor = replies[2]["result"]["structuredContent"]
        self.assertIn("dll_missing", {i["code"] for i in doctor["issues"]})
        self.assertNotIn(str(self.tmp), json.dumps(doctor, ensure_ascii=False))
        choices = replies[6]["result"]["structuredContent"]["connection_options"]
        questions = choices[2]["follow_up"]["dsh"]
        self.assertEqual([q["key"] for q in questions], ["listen", "tts"])
        self.assertEqual([c["value"] for c in questions[0]["choices"]], ["free", "wake", "ptt", "text"])
        for i in (3, 4, 5, 7):
            self.assertEqual(replies[i]["error"]["code"], -32602)
        self.assertFalse((self.game / "mods").exists())
