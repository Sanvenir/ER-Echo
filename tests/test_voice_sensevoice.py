"""No device or downloads. Set ECHO_SENSEVOICE_QA=1 for the staged CPU replay."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.stage_voice_sensevoice import stage
from voice import asr, sensevoice


class VoiceRuntime(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch.object(sensevoice, "ROOT", self.root))
        self.enterContext(patch.object(sensevoice, "_compatible", return_value=True))
        files = {name: (1, sha256(b"x").hexdigest()) for name in sensevoice.MODEL_FILES}
        self.enterContext(patch.object(sensevoice, "MODEL_FILES", files))

    def assets(self, path, dirname):
        for name in sensevoice.MODEL_FILES:
            file = path / dirname / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"x")
        for name in ("sherpa_onnx/lib/_sherpa_onnx.cp311-win_amd64.pyd",
                     "sherpa_onnx/lib/onnxruntime.dll", "numpy/_core/_multiarray_umath.cp311-win_amd64.pyd"):
            file = path / "deps" / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        return path / dirname

    def test_detection_distinguishes_source_and_incomplete_install(self):
        cache = self.assets(self.root / "build/voice-asr", sensevoice.CACHE_NAME)
        self.assertIsNone(sensevoice.find_model())
        (self.root / "tools").mkdir()
        (self.root / "tools/stage_voice_sensevoice.py").touch()
        self.assertEqual(sensevoice.find_model(), str(cache))
        runtime = self.root / "voice_runtime"
        runtime.mkdir()
        self.assertIsNone(sensevoice.find_model())
        model = self.assets(runtime, "model")
        self.assertEqual(sensevoice.find_model(), str(model))
        with patch.object(sensevoice, "_compatible", return_value=False):
            self.assertIsNone(sensevoice.find_model())
        (model / "tokens.txt").unlink()
        self.assertIsNone(sensevoice.find_model())

    def test_corruption_rejected_before_native_start(self):
        model = self.assets(self.root / "voice_runtime", "model")
        with patch.object(asr, "_Decoder") as decoder:
            for name in sensevoice.MODEL_FILES:
                (model / name).write_bytes(b"y")
                with self.assertRaisesRegex(OSError, "unexpected SenseVoice asset"):
                    asr.load("sensevoice", model)
                (model / name).write_bytes(b"x")
            with self.assertRaises(OSError):
                asr.load("sensevoice", model)
            decoder.assert_not_called()

    def test_custom_model_cannot_supply_python_code_via_sibling_deps(self):
        model = self.assets(self.root / "other", "model")
        self.assertIsNone(sensevoice.paired_dependencies(model))
        with patch.object(asr.importlib.util, "find_spec", return_value=None):
            with self.assertRaisesRegex(OSError, "missing local speech dependencies"):
                asr.load("sensevoice", model)

    def test_stage_has_no_download_or_overwrite_fallback(self):
        target = self.root / "voice_runtime"
        with self.assertRaises(FileNotFoundError):
            stage(target)
        self.assertFalse(target.exists())
        target.mkdir()
        (target / "keep.txt").write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            stage(target)
        self.assertEqual((target / "keep.txt").read_bytes(), b"keep")


@unittest.skipUnless(os.environ.get("ECHO_SENSEVOICE_QA") == "1", "opt-in local CPU replay")
class PortableRuntime(unittest.TestCase):
    def test_staged_replay_without_site_packages(self):
        root = sensevoice.ROOT
        with tempfile.TemporaryDirectory(prefix="语音 QA ", dir=root / "build") as folder:
            plugin = Path(folder)
            stage(plugin / "voice_runtime")
            (plugin / "voice").mkdir()
            for name in ("asr.py", "sensevoice.py"):
                shutil.copyfile(root / "voice" / name, plugin / "voice" / name)
            program = """
import sys, wave
sys.path.insert(0, sys.argv[1])
from voice import asr, sensevoice
path = list(sys.path)
decoder = asr.load("sensevoice", sensevoice.find_model())
try:
    with wave.open(sys.argv[2], "rb") as source:
        result = decoder.recognize(source.readframes(source.getnframes()))
    assert result == ("二号回来", None)
    assert path == sys.path and "numpy" not in sys.modules and "sherpa_onnx" not in sys.modules
finally:
    decoder.close()
"""
            subprocess.run([sys.executable, "-I", "-S", "-B", "-c", program, str(plugin),
                            str(root / "build/voice-samples/recall.wav")],
                           cwd=plugin, timeout=30, check=True)
