"""Package only the unsigned Windows build and smoke-test the extracted ZIP."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile

import pefile


ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "dist/ci"
ONEDIR = DIST / "ER-Echo-Setup"
EXE = "ER-Echo-Setup.exe"
DLL = "_internal/payload/shared/er_echo.dll"
OUTPUT = DIST / "ER-Echo-Setup-unsigned-code-only.zip"


def check_binary(path):
    with pefile.PE(str(path), fast_load=True) as pe:
        security = pe.OPTIONAL_HEADER.DATA_DIRECTORY[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_SECURITY"]]
        if pe.FILE_HEADER.Machine != pefile.MACHINE_TYPE["IMAGE_FILE_MACHINE_AMD64"] or security.Size:
            raise ValueError(f"Expected an unsigned x64 binary: {path.name}")
    digest = sha256(path.read_bytes()).hexdigest()
    print(f"{path.name} SHA256: {digest}")
    return digest


def check_entry(name):
    if name == EXE or name == "_internal/base_library.zip":
        return
    if not name.startswith("_internal/"):
        raise ValueError(f"Unexpected file: {name}")
    rel = Path(name.removeprefix("_internal/"))
    folder = rel.parts[0]
    if folder == "payload":
        if name == DLL or rel.as_posix() == "payload/shared/THIRD-PARTY-LICENSES.txt":
            return
        if rel.parent.as_posix() == "payload/shared/LICENSES" and rel.name in {
            "LICENSE-MIT-NON-AI", "LICENSE-ASL2-NON-AI", "Apache-2.0.txt", "GPL-3.0.txt",
            "LGPL-3.0.txt", "libffi-LICENSE.txt", "PSF-Python-3.11.txt",
            "PyInstaller-COPYING.txt", "Qt-PySide6-NOTICE.txt",
        }:
            return
    elif folder == "setup_art":
        if len(rel.parts) == 2 and rel.name in {
            "abbey.jpg", "caret-disabled.png", "caret.png", "checked.png", "echo.ico"
        }:
            return
    elif folder.startswith(("pillow-", "zstandard-")) and folder.endswith(".dist-info"):
        if rel.name in {"INSTALLER", "METADATA", "RECORD", "REQUESTED", "top_level.txt", "WHEEL",
                        "LICENSE"} or rel.name.endswith(".cdx.json"):
            return
    elif len(rel.parts) == 1:
        if rel.suffix.lower() == ".pyd":
            return
        if rel.suffix.lower() == ".dll" and rel.stem.lower().startswith((
            "api-ms-win-", "concrt140", "libcrypto-", "libffi-", "libssl-", "msvcp140",
            "pyside6.", "python3", "qt6", "shiboken6.", "ucrtbase", "vcruntime140",
        )):
            return
    elif folder in {"PySide6", "PIL", "shiboken6", "zstandard"}:
        if rel.suffix.lower() == ".pyd":
            return
        if folder == "PySide6" and (rel.suffix == ".qm" or rel.match("plugins/*/q*.dll")):
            return
    raise ValueError(f"Unexpected CI artifact entry: {name}")


def package(version):
    if version != tomllib.loads((ROOT / "mod/Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]:
        raise ValueError("Version mismatch with mod/Cargo.toml")
    with tempfile.TemporaryDirectory(dir=ROOT / "build", prefix="ci-") as tmp:
        staging = Path(tmp)
        archive = staging / OUTPUT.name
        with ZipFile(archive, "w", ZIP_DEFLATED) as z:
            z.writestr("README-CI.txt", f"ER Echo {version} - unsigned CI build for verification only.\n"
                       "Cannot install the mod. Game-derived binders and tables are intentionally absent.\n")
            for file in sorted(ONEDIR.rglob("*")):
                if not file.is_file():
                    continue
                name = file.relative_to(ONEDIR).as_posix()
                # PEP 610 metadata may contain developer-local URLs.
                if file.name == "direct_url.json" and file.parent.name.endswith(".dist-info"):
                    continue
                check_entry(name)
                z.write(file, name)

        extracted = staging / "extracted"
        with ZipFile(archive) as z:
            z.extractall(extracted)  # verifies CRCs while reading
        exe = extracted / EXE
        check_binary(exe)
        digest = check_binary(extracted / DLL)
        if digest != sha256((ROOT / "mod/target/release/er_echo.dll").read_bytes()).hexdigest():
            raise ValueError("Embedded DLL differs from Cargo output")
        report = staging / "runtime.json"
        subprocess.run([exe, "--selftest-runtime", report], cwd=extracted, check=True, timeout=60)
        if json.loads(report.read_text(encoding="utf-8")) != {
            "frozen": True, "platform": "offscreen", "dll_sha256": digest
        }:
            raise ValueError("Extracted Setup runtime check failed")
        archive.replace(OUTPUT)
    print(f"{OUTPUT.name} SHA256: {sha256(OUTPUT.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    package(sys.argv[1])
