"""Discover an explicitly selected SenseVoice CPU runtime without importing it."""
import hashlib
from pathlib import Path
import sys
import sysconfig


ROOT = Path(__file__).resolve().parents[1]
CACHE_NAME = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
# sherpa-onnx conversion, revision 2365baeacb507f821a0c8120fcee3d484dba7a07.
MODEL_FILES = {
    "model.int8.onnx": (239233841, "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51"),
    "tokens.txt": (315894, "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc"),
}
# Ordered relative names and SHA-256 digests of the runtime subset of the
# Win64 CPython 3.11 wheels. Update deliberately when changing a dependency.
_DEPS_HASH = "76eac11a6d300c11f5d032fc890a31620721acb929ba4197f8735ade56128198"


def _location():
    runtime = ROOT / "voice_runtime"
    if runtime.exists() or not (ROOT / "tools" / "stage_voice_sensevoice.py").is_file():
        return runtime / "model", runtime / "deps"
    cache = ROOT / "build" / "voice-asr"
    return cache / CACHE_NAME, cache / "deps"


def _compatible():
    return (sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 11)
            and sysconfig.get_platform() == "win-amd64")


def find_model() -> str | None:
    """Fast presence check. The loader verifies the contents off the audio loop."""
    model, deps = _location()
    required = ("sherpa_onnx/lib/_sherpa_onnx.cp311-win_amd64.pyd",
                "sherpa_onnx/lib/onnxruntime.dll", "numpy/_core/_multiarray_umath.cp311-win_amd64.pyd")
    try:
        if (_compatible() and all((deps / name).is_file() for name in required)
                and all((model / name).stat().st_size == size for name, (size, _) in MODEL_FILES.items())):
            return str(model)
    except OSError:
        pass
    return None


def _digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def verify_model(model):
    for name, (size, sha256) in MODEL_FILES.items():
        file = model / name
        if file.stat().st_size != size or _digest(file).hex() != sha256:
            raise OSError(f"unexpected SenseVoice asset: {name}")


def verified_dependencies(deps):
    """Return only pinned runtime files, excluding CLI tools, tests and caches."""
    names = ["numpy-2.3.5.dist-info/LICENSE.txt", "sherpa_onnx-1.13.8.dist-info/LICENSE"]
    for package in ("numpy", "numpy.libs", "sherpa_onnx"):
        for file in (deps / package).rglob("*"):
            relative = file.relative_to(deps)
            if "tests" in relative.parts or file.name == "conftest.py" or "_tests." in file.name:
                continue
            if file.name.startswith("LICENSE") or file.suffix in (".py", ".pyd", ".dll"):
                names.append(relative.as_posix())
    check = hashlib.sha256()
    for name in sorted(names):
        check.update(name.encode() + b"\0" + _digest(deps / name))
    if check.hexdigest() != _DEPS_HASH:
        raise OSError("incomplete or unexpected SenseVoice dependencies")
    return names


def paired_dependencies(model: Path) -> Path | None:
    """Never import Python code from beside an arbitrary user-selected model."""
    expected, deps = _location()
    if model != expected:
        return None
    if not _compatible():
        raise OSError("the bundled SenseVoice runtime requires CPython 3.11 for Windows x64")
    verify_model(model)
    verified_dependencies(deps)
    return deps
