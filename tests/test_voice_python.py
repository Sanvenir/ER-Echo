"""Offline build-cache tests and opt-in checks against a staged or installed payload."""
import hashlib
from io import BytesIO
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import stage_voice_sensevoice as stage


class PythonArchive(unittest.TestCase):
    def setUp(self):
        self.cache = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = self.cache / stage.PYTHON_ARCHIVE
        self.fetch = self.enterContext(patch.object(stage.urllib.request, "urlopen"))
        self.enterContext(patch.object(stage, "PYTHON_SHA256", hashlib.sha256(b"ok").hexdigest()))

    def test_no_download_unless_requested_and_cached_archive_is_checked(self):
        with self.assertRaises(FileNotFoundError):
            stage.python_archive(self.cache)
        self.archive.write_bytes(b"bad")
        with self.assertRaisesRegex(OSError, "Unexpected Python archive"):
            stage.python_archive(self.cache, fetch=True)
        self.assertEqual(self.archive.read_bytes(), b"bad")
        self.fetch.assert_not_called()

    def test_fetch_only_caches_verified_bytes(self):
        self.fetch.side_effect = [BytesIO(b"wrong archive"), BytesIO(b"ok")]
        with self.assertRaisesRegex(OSError, "Unexpected Python archive"):
            stage.python_archive(self.cache, fetch=True)
        self.assertFalse(self.archive.exists())
        self.assertEqual(stage.python_archive(self.cache, fetch=True), b"ok")
        self.assertEqual(stage.python_archive(self.cache, fetch=True), b"ok")
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(self.fetch.call_args.args[0], stage.PYTHON_URL)


@unittest.skipUnless(os.environ.get("ECHO_PTT_PLUGIN"), "requires installed voice payload")
class EmbeddedPython(unittest.TestCase):
    def test_cli_and_local_role_without_system_python(self):
        plugin = Path(os.environ["ECHO_PTT_PLUGIN"]).resolve()
        python = plugin / "voice_runtime/python/python.exe"
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        env = dict(os.environ, PATH=str(Path(os.environ["SystemRoot"]) / "System32"),
                   PYTHONHOME=tmp, PYTHONPATH=tmp, LOCALAPPDATA=tmp)

        def run(*args, stdin=""):
            return subprocess.run([python, "-E", "-B", "-S", "-X", "utf8", *args],
                                  env=env, cwd=plugin, input=stdin,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  encoding="utf-8", check=True, timeout=20).stdout

        for module in ("tools.agent_setup", "bridge.agent_server", "bridge.agent_cli"):
            with self.subTest(module=module):
                self.assertIn("usage:", run("-m", module, "--help"))
        result = run("-m", "echo_voice", "--role-test", stdin="/quit\n")
        self.assertIn("已连接", result)
        self.assertIn("未连接游戏", result)
