"""Run the installed entry points in isolated plugin directories, without a game."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import agent_setup
import er_echo_setup as setup


class AgentInstall(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.payload = self.base / "payload"
        for name in setup.AGENT_FILES:
            target = self.payload / "shared" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        for name in ("shared/er_echo.dll", "shared/profiles/profile.example.json",
                     "me2/config-er-echo.toml", "me2/plugin/launch-er-echo.bat",
                     "me2/plugin/mod/script/096720_logic.luabnd.dcx",
                     "me2/plugin/mod/script/talk/m00_00_00_00.talkesdbnd.dcx",
                     "me3/mod/script/096720_logic.luabnd.dcx",
                     "tables/vanilla/er_echo_equip.json", "tables/vanilla/er_echo_magic.json",
                     "tables/convergence/er_echo_equip.json", "tables/convergence/er_echo_magic.json"):
            path = self.payload / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.env = dict(os.environ, LOCALAPPDATA=str(self.base / "local"))
        for name in ("PYTHONPATH", "ER_ECHO_AGENT_DIR"):
            self.env.pop(name, None)

    def install(self, loader="me2"):
        root = self.base / f"游戏 {loader}"
        if loader == "conv":
            (root / "me3/Windows").mkdir(parents=True, exist_ok=True)
            (root / "me3/Windows/me3.exe").touch()
            (root / "me3/convergence.me3").write_text('profileVersion = "v1"\n')
            (root / "mod").mkdir(exist_ok=True)
            loader = "me3"
        else:
            root.mkdir(exist_ok=True)
            for name in ("eldenring.exe", "modengine2_launcher.exe", "me3.exe"):
                (root / name).touch()
        with (patch.object(setup, "payload_dir", return_value=self.payload),
              patch.object(setup, "_steam_game_for", return_value=None),
              patch.object(setup, "pick_save", return_value=(None, "fixture"))):
            info = setup.install(str(root), loader=loader, log=lambda _: None)
        self.plugin = Path(info["plugin"])
        self.ini = Path(info["ini"])

    def entry(self, *args, status=0):
        proc = subprocess.run([sys.executable, "-B", "-m", *args], cwd=self.plugin,
                              env=self.env, capture_output=True, timeout=15, input=b"")
        self.assertEqual(proc.returncode, status, proc.stderr)
        return proc.stdout + proc.stderr

    def test_shared_runtime_copied_to_all_loaders(self):
        script = (ROOT / "tools/package_payload.ps1").read_text("utf-8-sig")
        for name in setup.AGENT_FILES:
            self.assertIn("'" + name.replace("/", "\\") + "'", script)
        for loader in ("me2", "me3", "conv"):
            with self.subTest(loader=loader):
                self.install(loader)
                self.assertIn("[agent]\nenabled=false", self.ini.read_text("utf-8"))
                for name in setup.AGENT_FILES:
                    self.assertEqual((self.plugin / name).read_bytes(), (ROOT / name).read_bytes())
        self.entry("bridge.agent_server", "--help")
        self.entry("agent", "run", "--help")
        # Without a Bridge, a real host + CLI pair can only report disconnection.
        result = self.entry("agent", "run", "--mode", "C", "--slots", "2",
                            "--model", sys.executable, "-B", "-c", "print('{}')", status=1)
        self.assertIn(b"disconnected", result)

    def test_setup_selftest_requires_runtime_and_rejects_private_files(self):
        report = self.base / "report.json"
        with (patch.object(setup, "payload_dir", return_value=self.payload),
              patch.object(setup, "find_game_dirs", return_value=[]),
              patch.object(setup, "find_convergence_dirs", return_value=[]),
              patch.object(setup, "find_saves", return_value=[])):
            self.assertEqual(setup.selftest(str(report)), 0)
            (self.payload / "shared/bridge/game.key").touch()
            (self.payload / "shared/docs/agent/v1.schema.json").unlink()
            self.assertEqual(setup.selftest(str(report)), 1)
            errors = json.loads(report.read_text("utf-8"))["errors"]
            self.assertTrue(any("credentials" in s for s in errors))
            self.assertTrue(any("v1.schema.json" in s for s in errors))

    def test_install_rejects_credentials_before_writing_any_files(self):
        self.install()
        marker = self.plugin / "er_echo.dll"
        marker.write_bytes(b"installed")
        for name in ("game.key", "ENDPOINT.JSON"):
            credential = self.payload / "shared/bridge" / name
            credential.touch()
            with self.subTest(name=name), self.assertRaisesRegex(SystemExit, "Agent"):
                self.install()
            self.assertEqual(marker.read_bytes(), b"installed")
            self.assertFalse((self.plugin / "bridge" / name).exists())
            credential.unlink()

    def test_upgrade_preserves_custom_v1_and_v2_settings_in_all_loaders(self):
        for loader in ("me2", "me3", "conv"):
            with self.subTest(loader=loader):
                self.install(loader)
                old = self.ini.read_bytes().replace(b"change-me", b"unique-v1")
                self.ini.write_bytes(old)
                output = self.entry("tools.agent_setup", "enable", "--port", "31234",
                                    "--slots", "1", "10", "--perception", "party")
                self.assertIn(b"Director", output)
                ini = self.ini.read_bytes()
                self.assertIn(b"slots=1,10", ini)
                self.assertIn(b"port=31234", ini)
                self.assertIn(b"perception=party", ini)
                (self.plugin / "agent/host.py").write_bytes(b"old runtime")
                self.install(loader)
                self.assertEqual(self.ini.read_bytes(), ini)
                for name in setup.AGENT_FILES:
                    self.assertEqual((self.plugin / name).read_bytes(), (ROOT / name).read_bytes())
                output = self.entry("tools.agent_setup", "disable")
                self.assertIn(b"Agent Bridge", output)
                self.assertEqual(self.ini.read_bytes(), old)

    def test_enable_reinstall_and_disable(self):
        self.install()
        original = self.ini.read_bytes().replace(b"change-me", b"custom-v1")
        self.ini.write_bytes(original)
        output = self.entry("tools.agent_setup", "enable")
        private = self.base / "local/ER-Echo/agent"
        key = (private / "game.key").read_bytes()
        self.assertRegex(key, rb"^[0-9a-f]{64}$")
        self.assertNotIn(key, output + self.ini.read_bytes())
        self.assertFalse(list(self.plugin.rglob("game.key")))
        self.assertIn("[agent]\nenabled=true\nslots=1\nperception=open\nport=7811\n"
                      f"directory={private}\n", self.ini.read_text("utf-8"))
        self.entry("tools.agent_setup", "enable", "--perception", "shared")
        self.assertIn(b"perception=open", self.ini.read_bytes())
        self.install()
        self.assertIn("enabled=true", self.ini.read_text("utf-8"))
        self.entry("tools.agent_setup", "disable")
        self.assertEqual(self.ini.read_bytes(), original)
        self.assertEqual((private / "game.key").read_bytes(), key)

    def test_legacy_ini_custom_directory_and_invalid_inputs(self):
        self.install()
        original = b"\xef\xbb\xbf[ipc]\r\ntoken=my-v1\r\n[custom]\nenabled=yes\nport=5\n"
        self.ini.write_bytes(original)
        invalid = self.base / "existing"
        invalid.mkdir()
        for folder in (invalid, self.plugin / "credentials", "relative"):
            self.env["ER_ECHO_AGENT_DIR"] = str(folder)
            self.entry("tools.agent_setup", "enable", status=2)
            self.assertEqual(self.ini.read_bytes(), original)
        self.assertFalse(list(invalid.iterdir()))
        private = self.base / "私有 2"
        self.env["ER_ECHO_AGENT_DIR"] = str(private)
        for args in (("--port", "0"), ("--slots", "2", "2")):
            self.entry("tools.agent_setup", "enable", *args, status=2)
        self.assertFalse(private.exists())
        self.entry("tools.agent_setup", "enable", "--port", "7899", "--slots", "1", "2",
                   "--perception", "party")
        self.assertTrue(self.ini.read_bytes().startswith(original))
        self.assertIn(f"slots=1,2\nperception=party\nport=7899\ndirectory={private}\n",
                      self.ini.read_text("utf-8"))
        self.entry("tools.agent_setup", "disable")
        self.assertTrue(self.ini.read_bytes().startswith(original))
        self.assertIn("enabled=false", self.ini.read_text("utf-8"))

    def test_section_boundaries(self):
        text = "[ipc]\nport=6\n[agent]\n; note\nextra=value\nenabled=true\n[ai]\nslots=x"
        self.assertEqual(agent_setup.configure(text, {}),
                         "[ipc]\nport=6\n[agent]\nenabled=false\n; note\nextra=value\n[ai]\nslots=x")
        with self.assertRaises(ValueError):
            agent_setup.configure(text + "\n[agent]\n", {})


class SetupHandshake(unittest.TestCase):
    def test_only_integer_v1_receives_welcome_and_export_command(self):
        for version in (2, None, "1", True, 1.0, 1):
            with self.subTest(version=version), patch.object(setup.socket, "socket") as listener:
                conn = MagicMock()
                listener.return_value.accept.return_value = (conn, None)
                conn.__enter__.return_value = conn
                hello = dict(type="hello", token="change-me", v=version)
                conn.recv.side_effect = [setup._ipc_line(hello),
                                         setup._ipc_line(dict(type="ack", cmd="dump_magic", ok=True))]
                if type(version) is int and version == 1:
                    self.assertEqual(setup.ipc_command("dump_magic", log=lambda _: None)["type"], "ack")
                    self.assertEqual([json.loads(c.args[0])["type"] for c in conn.sendall.call_args_list],
                                     ["welcome", "command"])
                else:
                    with self.assertRaisesRegex(SystemExit, "v1.*agent_setup disable"):
                        setup.ipc_command("dump_magic", log=lambda _: None)
                    conn.sendall.assert_not_called()

    def test_refuse_wrong_token_before_sending_anything(self):
        with patch.object(setup.socket, "socket") as listener:
            conn = MagicMock()
            listener.return_value.accept.return_value = (conn, None)
            conn.__enter__.return_value = conn
            conn.recv.return_value = setup._ipc_line(dict(type="hello", token="wrong-value"))
            with self.assertRaisesRegex(SystemExit, "token") as caught:
                setup.ipc_command("dump_magic", token="private-value", log=lambda _: None)
            self.assertNotIn("wrong-value", str(caught.exception))
            self.assertNotIn("private-value", str(caught.exception))
            conn.sendall.assert_not_called()

    def test_buffered_status_and_matching_ack_after_fragmented_hello(self):
        with patch.object(setup.socket, "socket") as listener:
            conn = MagicMock()
            listener.return_value.accept.return_value = (conn, None)
            conn.__enter__.return_value = conn
            hello = setup._ipc_line(dict(type="hello", token=setup.IPC_TOKEN))
            ack = dict(v=1, type="ack", cmd="dump_magic", ok=True)
            batch = b"".join(setup._ipc_line(row) for row in (
                dict(type="state"), dict(ack, cmd="dump_equip"),
                dict(ack, v=2), dict(ack, v=True), ack))
            conn.recv.side_effect = [hello[:6], hello[6:] + batch[:7], batch[7:]]
            self.assertEqual(setup.ipc_command("dump_magic", log=lambda _: None), ack)
            self.assertEqual(conn.recv.call_count, 3)

    def test_occupied_port_and_absent_dll_explain_switch(self):
        with socket.socket() as occupied:
            occupied.bind((setup.IPC_HOST, 0))
            occupied.listen()
            for port in (occupied.getsockname()[1], 0):
                with self.subTest(port=port), self.assertRaisesRegex(SystemExit, "agent_setup disable"):
                    setup.ipc_command("dump_magic", port=port, wait=.1, log=lambda _: None)

    def test_v1_export_over_loopback_and_listener_release(self):
        with socket.socket() as reservation:
            reservation.bind((setup.IPC_HOST, 0))
            addr = reservation.getsockname()

        def dll():
            with socket.create_connection(addr, timeout=4) as peer, peer.makefile("rb") as stream:
                peer.sendall(setup._ipc_line(dict(type="hello", token="local-v1")))
                welcome, cmd = [json.loads(stream.readline()) for _ in range(2)]
                self.assertEqual((welcome["type"], cmd["type"], cmd["cmd"]),
                                 ("welcome", "command", "dump_equip"))
                self.assertEqual(welcome["token"], "local-v1")
                self.assertEqual(cmd["token"], "local-v1")
                with socket.socket() as competing, self.assertRaises(OSError):
                    competing.bind(addr)
                    competing.listen()
                peer.sendall(setup._ipc_line(dict(type="state"))
                             + setup._ipc_line(dict(type="ack", cmd="dump_equip", ok=True)))

        with ThreadPoolExecutor(max_workers=1) as pool:
            tasks = []
            def start(_):
                if not tasks:
                    tasks.append(pool.submit(dll))
            answer = setup.ipc_command("dump_equip", port=addr[1], token="local-v1", wait=4, log=start)
            self.assertTrue(answer["ok"])
            tasks[0].result()
        with socket.socket() as listener:
            listener.bind(addr)

    def test_dump_only_counts_new_nonempty_tables(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(setup.time, "sleep"):
            root = Path(folder)
            (root / "er_echo_magic.json").write_bytes(b"old")
            def dump(cmd, log):
                if cmd == "dump_equip":
                    (root / "er_echo_equip.json").write_bytes(b'{"weapons":[1]}')
                return dict(type="ack", cmd=cmd, ok=True)
            with patch.object(setup, "ipc_command", side_effect=dump):
                result = setup.dump_tables(root, log=lambda _: None)
            self.assertEqual([r["cmd"] for r in result["files"]], ["dump_equip"])
            self.assertEqual(len(result["errors"]), 1)
            self.assertIn("er_echo_magic.json", result["errors"][0])
