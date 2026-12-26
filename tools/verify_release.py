"""Smoke-test the final Windows release archives in isolated install targets."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
BINDER = "script/096720_logic.luabnd.dcx"
TALK_ESD = "m00_00_00_00.talkesdbnd.dcx"


def digest(path):
    return hashlib.sha256(path.read_bytes()).digest()


def check_file(path, expected):
    if digest(path) != digest(expected):
        raise ValueError(f"{path} differs from {expected}")


def check_entry(archive, name, expected):
    if hashlib.sha256(archive.read(name)).digest() != digest(expected):
        raise ValueError(f"{archive.filename}: {name} differs from {expected}")


def check_zip(archive):
    names = archive.namelist()
    if len(names) != len(set(names)) or any("\\" in name for name in names):
        raise ValueError(f"{archive.filename}: duplicate or nonportable entry names")
    if any("mambo_obs" in name.casefold().split("/") for name in names):
        raise ValueError(f"{archive.filename}: local-only tools/mambo_obs directory in archive")
    damaged = archive.testzip()
    if damaged:
        raise ValueError(f"{archive.filename}: invalid CRC for {damaged}")


def run_setup(exe, *arguments):
    subprocess.run([exe, *arguments], cwd=exe.parent, check=True, timeout=60)


def verify(out_dir, version):
    dll = ROOT / "mod/target/release/er_echo.dll"
    ai = ROOT / "ai/096720_logic.luabnd.dcx"
    with ZipFile(out_dir / f"ER-Echo-{version}.zip") as manual:
        check_zip(manual)
        check_entry(manual, "er_echo.dll", dll)
        check_entry(manual, f"mod/{BINDER}", ai)
        check_entry(manual, f"mod/script/talk/{TALK_ESD}", ROOT / "ui/out_vanilla" / TALK_ESD)
    with ZipFile(out_dir / f"ER-Echo-{version}-ESD-fallback.zip") as fallback:
        check_zip(fallback)
        check_entry(fallback, f"mod/script/talk/{TALK_ESD}", ROOT / "ui/out_rootmenu" / TALK_ESD)

    with tempfile.TemporaryDirectory(prefix="release-qa-", dir=ROOT / "build") as tmp:
        qa = Path(tmp)
        extracted = qa / "Setup"
        with ZipFile(out_dir / f"ER-Echo-Setup-{version}.zip") as setup:
            check_zip(setup)
            setup.extractall(extracted)
        exe = extracted / "ER-Echo-Setup.exe"
        payload = extracted / "_internal/payload"
        report = qa / "selftest.json"
        run_setup(exe, "--selftest-setup", report)
        info = json.loads(report.read_text(encoding="utf-8"))
        if info["errors"] or Path(info["payload"]).resolve() != payload.resolve():
            raise ValueError(f"Setup self-test failed for the extracted payload: {info['errors']}")
        check_file(payload / "shared/er_echo.dll", dll)
        check_file(payload / "me2/plugin/mod" / BINDER, ai)
        check_file(payload / "me3/mod" / BINDER, ai)

        game = qa / "Game"
        game.mkdir()
        (game / "eldenring.exe").touch()
        no_save = qa / "missing-save.sl2"
        run_setup(exe, "--install", game, no_save, "--loader", "me2")
        plugin = game / "mods/ER-Echo"
        check_file(plugin / "er_echo.dll", dll)
        check_file(plugin / "mod" / BINDER, ai)

        conv = qa / "Convergence"
        (conv / "mod").mkdir(parents=True)
        (conv / "me3/Windows").mkdir(parents=True)
        (conv / "me3/Windows/me3.exe").touch()
        (conv / "me3/convergence.me3").write_text('profileVersion = "v1"\n', encoding="utf-8")
        run_setup(exe, "--install", conv, no_save)
        check_file(conv / "er-echo/er_echo.dll", dll)
        check_file(conv / "er-echo/command-ai" / BINDER, ai)

    print("Three ZIPs verified. Extracted Setup installed matching DLL/AI on ME2 and Convergence fixtures.")
    print(f"DLL SHA-256 {digest(dll).hex()}")
    print(f"AI binder SHA-256 {digest(ai).hex()}")


if __name__ == "__main__":
    output, release_version = sys.argv[1:]
    verify(Path(output), release_version)
