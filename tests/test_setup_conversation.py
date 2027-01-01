"""Conversation setup prompts and previews. Never run the returned launch command."""
from itertools import product
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class ConversationSetup(unittest.TestCase):
    def setUp(self):
        self.script = Path(os.environ.get("ECHO_AGENT_SCRIPT", ROOT / "tools/setup_agent.py")).resolve()
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="对话配置 QA "))).resolve()
        self.game = self.tmp / "临时 Game"
        self.game.mkdir()
        for name in ("eldenring.exe", "modengine2_launcher.exe"):
            (self.game / name).touch()
        # No installed ACP client, model account or client configuration is needed.
        system = Path(os.environ["SystemRoot"]) / "System32" if os.name == "nt" else self.tmp
        self.env = dict(os.environ, PATH=str(system), USERPROFILE=str(self.tmp), HOME=str(self.tmp),
                        LOCALAPPDATA=str(self.tmp / "local"), APPDATA=str(self.tmp / "roaming"),
                        ER_ECHO_AGENT_DIR=str(self.tmp / "no-credentials"))
        self.setup = ("setup", "--game", self.game, "--agent")

    def cli(self, *args, expected=0):
        before = {p: p.stat().st_mtime_ns for p in self.tmp.rglob("*")}
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", self.script, *args]
        proc = subprocess.run(cmd, cwd=self.tmp, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=20)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.tmp.rglob("*")})
        self.assertEqual(proc.returncode, expected, proc.stderr)
        self.assertEqual(len(proc.stdout.splitlines()), 1)
        result = json.loads(proc.stdout)
        self.assertEqual(result["schema"], "er-echo.setup/1")
        self.assertIs(result["ok"], expected == 0, result.get("code"))
        return result

    def questions(self, items, expected):
        self.assertIsInstance(items, list)
        self.assertTrue(all(isinstance(item, dict) for item in items))
        self.assertCountEqual([item["key"] for item in items], expected)

    def test_detect_offers_three_connections_and_provider_questions(self):
        report = self.cli("detect")
        self.assertEqual(report["perception"], "open")
        self.assertIn("35", report["perception_note"])
        self.assertNotIn("perception_options", report)
        options = report["connection_options"]
        self.assertEqual([option["id"] for option in options], ["setup", "game", "conversation"])
        for item in options[1:]:
            self.assertEqual(item["teammate"]["default_slot"], 1)
            self.assertIn("昵称", item["teammate"]["question"])
            self.assertIn("--name", item["teammate"]["detail"])
        follow_up = options[2]["follow_up"]
        self.assertEqual([q["key"] for q in follow_up["dsh"]], ["listen", "tts"])
        mode, playback = follow_up["dsh"]
        self.assertNotIn("when", mode)
        self.assertIn("共享语音转写", mode["question"])
        self.assertEqual([playback["yes"], playback["no"]], ["--tts", "--no-tts"])
        for disclosure in ("持续拾音", "附近人声", "DSH", "模型用量", "F2", "自主战术", "/mode A"):
            self.assertIn(disclosure, mode["detail"])
        self.assertEqual([item["value"] for item in mode["choices"]], ["free", "wake", "ptt", "text"])
        self.assertIn("推荐", mode["choices"][0]["label"])
        self.assertIn("小月", mode["choices"][1]["detail"])
        for item in mode["choices"][:3]:
            self.assertEqual(item["args"], ["--share-transcript", "--listen", item["value"]])
        self.assertEqual(mode["choices"][3]["args"], ["--no-share-transcript"])
        self.assertNotIn("default", mode)
        self.questions(follow_up["mcode"], ["tts"])

    def test_preview_asks_only_unanswered_questions_and_apply_refuses_incomplete_answers(self):
        for provider, answers, missing in (
            ("dsh", (), ["listen", "tts"]),
            ("dsh", ("--share-transcript",), ["listen", "tts"]),
            ("dsh", ("--share-transcript", "--tts"), ["listen"]),
            ("dsh", ("--share-transcript", "--no-tts"), ["listen"]),
            ("dsh", ("--no-share-transcript",), ["tts"]),
            ("dsh", ("--share-transcript", "--listen", "wake"), ["tts"]),
            ("dsh", ("--no-tts",), ["listen"]),
            ("mcode", (), ["tts"]),
        ):
            with self.subTest(provider=provider, answers=answers):
                args = (*self.setup, "--provider", provider, *answers)
                preview = self.cli(*args)
                self.assertIs(preview["apply"], False)
                self.questions(preview["pending_questions"], missing)
                self.assertNotIn("launch_argv", preview)
                if "listen" in missing:
                    question = next(q for q in preview["pending_questions"] if q["key"] == "listen")
                    values = ["free", "wake", "ptt"]
                    if "--share-transcript" not in answers:
                        values.append("text")
                    self.assertEqual([item["value"] for item in question["choices"]], values)
                    self.assertNotIn("default", question)
                blocked = self.cli(*args, "--apply", expected=2)
                self.assertEqual(blocked["code"], "answers_required")
                self.questions(blocked["pending_questions"], missing)
                self.assertNotIn("launch_argv", blocked)

    def check_preview(self, provider, answers, share, tts, mode=None):
        data = self.cli(*self.setup, "--provider", provider, *answers)
        self.assertIs(data["apply"], False)
        self.assertIs(data["share_transcript"], share)
        self.assertIs(data["tts"], tts)
        expected = mode if share else "text"
        self.assertEqual(data["listen"], expected)
        self.assertNotIn("listen_question", data)
        self.assertFalse(data.get("pending_questions"))
        argv = data["launch_argv"]
        self.assertIsInstance(argv, list)
        self.assertEqual(Path(argv[0]), Path(sys.executable).resolve())
        self.assertEqual(argv[argv.index("launch") - 1], str(self.script))
        self.assertEqual(argv[argv.index("--game") + 1], str(self.game))
        self.assertEqual(argv[argv.index("--provider") + 1], provider)
        self.assertNotIn("--apply", argv)
        self.assertNotIn("--no-share-transcript", argv)
        self.assertNotIn("--no-tts", argv)
        self.assertEqual(argv.count("--share-transcript"), int(share))
        self.assertEqual(argv.count("--tts"), int(tts))
        self.assertEqual(argv.count("--listen"), int(share))
        if share:
            self.assertEqual(argv[argv.index("--listen") + 1], expected)

    def test_dsh_all_four_input_choices_are_independent_of_playback(self):
        mode, playback = self.cli("detect")["connection_options"][2]["follow_up"]["dsh"]
        for choice, tts in product(mode["choices"], (False, True)):
            with self.subTest(mode=choice["value"], tts=tts):
                answers = (*choice["args"], playback["yes" if tts else "no"])
                self.check_preview("dsh", answers, choice["value"] != "text", tts, choice["value"])

    def test_listen_never_implies_dsh_sharing_or_enables_mcode_audio(self):
        for args in ((), ("--provider", "dsh"), ("--provider", "dsh", "--no-share-transcript"),
                     ("--provider", "mcode")):
            with self.subTest(args=args):
                response = self.cli(*self.setup, *args, "--listen", "free", "--tts", expected=2)
                self.assertEqual(response["code"], "invalid_options")
                self.assertNotIn("launch_argv", response)
        invalid = self.cli(*self.setup, "--provider", "dsh", "--share-transcript",
                           "--listen", "open", "--tts", expected=2)
        self.assertEqual(invalid["code"], "invalid_arguments")

    def test_active_game_allows_preview_but_blocks_changes(self):
        from tools import setup_agent as entry
        entry.load_setup()
        args = entry.arguments(["setup", "--game", str(self.game), "--agent", "--provider", "dsh",
                                "--no-share-transcript", "--tts"])
        with patch.dict(os.environ, self.env), patch.object(entry.setup, "game_running", return_value=True), \
                patch.object(entry.voice, "configure") as configure:
            self.assertTrue(entry.action(args)["tts"])
            args.apply = True
            with self.assertRaises(entry.Problem) as error:
                entry.action(args)
            self.assertEqual(error.exception.code, "game_running")
            configure.assert_not_called()

    def test_mcode_only_asks_about_speech_output(self):
        for tts in (False, True):
            with self.subTest(tts=tts):
                self.check_preview("mcode", ("--tts" if tts else "--no-tts",), False, tts)
        denied = self.cli(*self.setup, "--provider", "mcode", "--share-transcript", "--tts", expected=2)
        self.assertEqual(denied["code"], "invalid_options")

    def test_plain_agent_setup_does_not_prompt_or_accept_audio_answers(self):
        data = self.cli(*self.setup)
        self.assertIs(data["apply"], False)
        self.assertTrue(data["authorize_agent"])
        self.assertEqual(data["slots"], [1])
        self.assertEqual(data["perception"], "open")
        self.assertFalse(data.get("pending_questions"))
        for option in ("--share-transcript", "--no-share-transcript", "--tts", "--no-tts"):
            with self.subTest(option=option):
                self.cli(*self.setup, option, expected=2)

    def test_optional_name_and_explicit_multi_slot_game_mcp(self):
        named = self.cli(*self.setup, "--slot", "3", "--name", "小月", "--provider", "dsh",
                         "--no-share-transcript", "--tts")
        self.assertEqual((named["slot"], named["name"], named["slots"]), (3, "小月", [3]))
        group = self.cli(*self.setup, "--slots", "1", "3", "10")
        self.assertEqual(group["slots"], [1, 3, 10])
        self.assertIsNone(group["slot"])
        for flags in (("--slots", "1", "2", "--provider", "dsh"),
                      ("--slots", "1", "2", "--name", "小月"),
                      ("--slots", "3", "3"), ("--slot", "11"), ("--name", "二号")):
            with self.subTest(flags=flags):
                self.cli(*self.setup, *flags, expected=2)
        self.cli("setup", "--game", self.game, "--name", "小月", expected=2)

    def test_open_perception_applies_to_all_agents_including_legacy_setup_commands(self):
        args = (*self.setup, "--perception", "open")
        self.assertEqual(self.cli(*self.setup, "--perception", "shared")["perception"], "open")
        self.cli("setup", "--game", self.game, "--perception", "open", expected=2)
        self.cli(*self.setup, "--perception", "party", expected=2)
        data = self.cli(*args)
        self.assertEqual(data["perception"], "open")
        self.assertIn("35", data["perception_detail"])
        self.assertNotIn("launch_argv", data)
        pending = self.cli(*args, "--provider", "dsh")
        self.questions(pending["pending_questions"], ["listen", "tts"])
        data = self.cli(*args, "--provider", "dsh", "--share-transcript", "--listen", "free", "--tts")
        self.assertEqual(data["perception"], "open")
        self.assertIn("/mode A", data["tactics"])
