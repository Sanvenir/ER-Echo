"""Stage SenseVoice and a private Windows x64 CPython for the offline launchers."""
import argparse
import hashlib
from io import BytesIO
from pathlib import Path
import shutil
import sys
import urllib.request
import zipfile


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from voice import sensevoice


# Official Windows embeddable x64 artifact. SHA-256 from its .sigstore digest.
PYTHON_ARCHIVE = "python-3.11.9-embed-amd64.zip"
PYTHON_URL = f"https://www.python.org/ftp/python/3.11.9/{PYTHON_ARCHIVE}"
PYTHON_SHA256 = "009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b"

NOTICES = """ER Echo 本地语音识别 / Offline speech recognition

CPython 3.11.9 Windows embeddable package (x64), Python Software Foundation
https://www.python.org/downloads/release/python-3119/
License and third-party notices: python/LICENSE.txt
ER Echo configures python311._pth to include the plugin folder.

SenseVoiceSmall，作者为阿里巴巴集团 FunAudioLLM / FunASR 团队。
SenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group.
Copyright (C) 2023 Alibaba Group. All rights reserved.
Original model: https://huggingface.co/FunAudioLLM/SenseVoiceSmall
Full terms: ../LICENSES/SenseVoiceSmall-MODEL_LICENSE.md
FunASR Model Open Source License Agreement v1.1 and attribution:
https://github.com/QwenAudio/SenseVoice/blob/main/MODEL_LICENSE.md
INT8 ONNX conversion and vocabulary by the sherpa-onnx project:
https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/2365baeacb507f821a0c8120fcee3d484dba7a07

sherpa-onnx and sherpa-onnx-core 1.13.8 by the sherpa-onnx development team
https://github.com/k2-fsa/sherpa-onnx
Apache License 2.0: deps/sherpa_onnx-1.13.8.dist-info/LICENSE

NumPy 2.3.5 and bundled libraries including OpenBLAS
https://numpy.org/
See deps/numpy-2.3.5.dist-info/LICENSE.txt and license files within deps/numpy.

ONNX Runtime 1.28.2
https://github.com/microsoft/onnxruntime
Third-party notices: https://github.com/microsoft/onnxruntime/blob/v1.28.2/ThirdPartyNotices.txt
MIT License
Copyright (c) Microsoft Corporation. All rights reserved.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""


def python_archive(cache: Path, *, fetch=False) -> bytes:
    """Only the build command may fetch the official archive. Never trust a partial cache."""
    archive = cache / PYTHON_ARCHIVE
    download = fetch and not archive.exists()
    if download:
        print(f"Downloading {PYTHON_URL} for the build ...", flush=True)
        with urllib.request.urlopen(PYTHON_URL, timeout=60) as response:
            data = response.read(16 * 1024 * 1024)
    else:
        data = archive.read_bytes()
    if hashlib.sha256(data).hexdigest() != PYTHON_SHA256:
        raise OSError(f"Unexpected Python archive. Replace {archive} with {PYTHON_URL}")
    if download:
        with archive.open("xb") as out:
            out.write(data)
    return data


def stage(destination: Path, *, fetch_python=False):
    if destination.exists() and any(destination.iterdir()):
        raise FileExistsError("voice_runtime destination must be empty")
    cache = sensevoice.ROOT / "build" / "voice-asr"
    model = cache / sensevoice.CACHE_NAME
    deps = cache / "deps"
    sensevoice.verify_model(model)
    names = sensevoice.verified_dependencies(deps)
    runtime = destination / "python"
    with zipfile.ZipFile(BytesIO(python_archive(cache, fetch=fetch_python))) as bundle:
        bundle.extractall(runtime)
    # Resolve modules relative to python.exe, independent of cwd, PATH, user
    # packages and PYTHONPATH. This also covers the ASR/Bridge/role subprocesses.
    (runtime / "python311._pth").write_bytes(b"python311.zip\r\n.\r\n..\\..\r\n")
    (destination / "model").mkdir(parents=True)
    for name in sensevoice.MODEL_FILES:
        shutil.copyfile(model / name, destination / "model" / name)
    for name in names:
        target = destination / "deps" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(deps / name, target)
    (destination / "THIRD-PARTY-NOTICES.txt").write_text(NOTICES, encoding="utf-8")
    sensevoice.verify_model(destination / "model")
    sensevoice.verified_dependencies(destination / "deps")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch-python", action="store_true",
                        help="cache the verified Python.org x64 archive if missing at build time")
    parser.add_argument("destination", type=Path, help="empty <plugin>/voice_runtime directory")
    args = parser.parse_args()
    stage(args.destination, fetch_python=args.fetch_python)
