"""Local, interactive ER Echo handoff. Keep DSH's cwd independent of each Setup ZIP.

Only --apply asks the signed-in DSH to issue setup/launch actions. Never load a
save, synthesize input, change desktop projects or terminate another session here.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import voice_contract as vc
from harness._acp import ACP
from harness._launch import Child, _job, command, prepare


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def package(archive, base):
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        dest = base / "packages" / digest
        dest.parent.mkdir(exist_ok=True)
        with zipfile.ZipFile(stream) as z:
            if not dest.exists():
                with tempfile.TemporaryDirectory(dir=dest.parent) as stage:
                    unpack = Path(stage) / "package"
                    z.extractall(unpack)
                    unpack.rename(dest)
            # Pin the verification entry and its manifest to this actual build.
            for name in ("ER-Echo-Agent.py", "ER-Echo.files.json"):
                require((dest / name).read_bytes() == z.read(name), "Incorrect cached " + name)
    print("Package", archive.name, digest[:12], flush=True)
    return dest


async def dsh_request(base, task):
    work = base / "workspace"
    work.mkdir(exist_ok=True)
    child, acp = Child(), None
    try:
        # Same account/ACP path and denied tools as the in-game teammate.
        args, _, env = prepare("dsh", command("dsh", None), Path(child.tmp.name))
        config = Path(args[-1])
        patch = json.loads(config.read_bytes())
        for item in patch:
            if item["id"] == "system-prompt":
                item["config"]["personaPrefix"] = "ER Echo acceptance. Return one JSON action. No tools."
        config.write_text(json.dumps(patch), encoding="utf8")
        child.cwd = work
        child.proc = await asyncio.create_subprocess_exec(
            *args, cwd=work, env=env, creationflags=subprocess.CREATE_NO_WINDOW, limit=vc.LIMIT,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        child.kill_job = _job(child.proc.pid)
        acp = ACP(child)
        async with asyncio.timeout(75):
            await acp.open(None)
            acp.start_ms, acp.size = vc.now_ms(), 0
            out = await acp.rpc("session/prompt", sessionId=acp.session, prompt=[dict(type="text", text=task)])
            require(out.get("stopReason") == "end_turn", "DSH did not finish")
            return json.loads("".join(acp.messages))
    finally:
        if acp:
            acp.stop()
            await asyncio.gather(acp.read_task, return_exceptions=True)
        await child.close()


def dispatch(base, action, facts):
    """DSH chooses a typed action. Its output can never supply commands or paths."""
    task = (
        "你是 ER Echo 离线单人验收启动助手。玩家已指定版本、DSH 队友号位、收音和播报设置。"
        "通过返回一个 JSON 指令调用本机执行器，不使用终端。"
        "setup 会按通过预检的预览安装新包并保留档案。launch 仅在安装后核验通过时启动游戏和语音。"
        "根据下方已核验的状态，选择当前请求的动作或在条件不符时选择 abort。"
        '只返回 {"action":"setup"}、{"action":"launch"} 或 {"action":"abort"}，无其他文本。'
        + json.dumps(dict(request=action, **facts))
    )
    result = asyncio.run(dsh_request(base, task))
    if result == {"action": "abort"}:
        raise RuntimeError("DSH declined " + action)
    require(result == {"action": action}, "DSH did not issue the requested action")
    print("DSH requested", result["action"], flush=True)
    return result["action"]


def agent(argv, *, diagnostic=False):
    p = subprocess.run(argv, cwd=Path(argv[5]).parent, capture_output=True, timeout=180,
                       stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    result = json.loads(p.stdout)
    require(result["schema"] == "er-echo.setup/1", "Unexpected Setup protocol")
    require((p.returncode == 0 and result["ok"]) or diagnostic,
            "Setup failed: " + str(result.get("code", argv[6])))
    return result


def confirm(options, result):
    require(result["slot"] == options.slot and result["slots"] == [options.slot], "Wrong companion")
    if options.name is not None:
        require(result["name"] == options.name, "Companion name changed")
    require(result["provider"] == "dsh" and result["listen"] == options.listen
            and result["tts"] is options.tts and result["perception"] == "open"
            and result["share_transcript"] is (options.listen != "text")
            and result.get("microphone", options.listen != "text") is (options.listen != "text"),
            "Voice settings changed")


def backup(base, game, vanilla):
    folder = base / "config-backups" / str(time.time_ns())
    ini = game / ("mods/ER-Echo" if vanilla else "er-echo") / "er_echo.ini"
    profile = game / ("er-echo.me3" if vanilla else "me3/convergence.me3")
    for path in (ini, profile):
        if path.is_file():
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, folder / path.name)
    if folder.exists():
        print("Configuration backup", folder, flush=True)


def run(options, base):
    game = options.game.resolve(strict=True)
    folder = package(options.zip.resolve(strict=True), base)
    cli = [sys.executable, "-I", "-B", "-X", "utf8", str(folder / "ER-Echo-Agent.py")]
    checked = agent([*cli, "verify"])
    found = agent([*cli, "detect"])
    require(found["clients"]["dsh"], "DSH missing")
    doctor = [*cli, "doctor", "--game", str(game)]
    report = agent([*doctor, "--voice"], diagnostic=True)
    errors = [i["code"] for i in report["issues"] if i["severity"] == "error"]
    print("Verified", checked["checked"], "files. Doctor", errors, flush=True)
    require(set(errors) <= {"dll_mismatch", "ai_binder_mismatch"}, "Resolve doctor errors before launch")
    require(not report["game_running"] and not report["launch"]["seamless"], "Active game or online profile")
    voice = report["voice"]
    require(voice["port_available"], "Voice port occupied. Inspect the owner before retrying.")
    audio = voice["environment"]
    require(options.listen == "text" or (audio["model"] == "SenseVoice" and audio["inputs"]),
            "Speech recognition unavailable")
    require(not options.tts or (audio["outputs"] and audio["chinese_voice"]), "Chinese TTS unavailable")
    setup = [*cli, "setup", "--game", str(game), "--loader", "me3", "--agent", "--provider", "dsh",
             "--tts" if options.tts else "--no-tts"]
    setup.extend(["--slot", str(options.slot)])
    if options.name is not None:
        setup.extend(["--name", options.name])
    setup += ["--no-share-transcript"] if options.listen == "text" else ["--share-transcript", "--listen", options.listen]
    plan = agent(setup)
    confirm(options, plan)
    vanilla = plan["edition"] == "vanilla"
    method = "me3-vanilla" if vanilla else "me3"
    require(plan["loader"] == "me3" and report["launch"]["method"] == method, "Unexpected loader")
    facts = dict(edition=plan["edition"], game_running=False, offline=True, provider="dsh",
                 loader=method, slot=options.slot, listen=options.listen, tts=options.tts, package_verified=True,
                 preview_ok=True, preflight_ok=True)
    print("Plan", facts, flush=True)
    if not options.apply:
        return

    stamp = base / ("installed-" + plan["edition"] + ".json")
    build = dict(game=str(game), package=folder.name, slot=options.slot)
    if (errors or not voice["authorized"] or voice["slots"] != [options.slot] or options.name is not None
            or not stamp.exists() or json.loads(stamp.read_bytes()) != build):
        backup(base, game, vanilla)
        action = dispatch(base, "setup", dict(facts, update_approved=True))
        plan = agent([*cli, action, *setup[len(cli)+1:], "--apply"])
        confirm(options, plan)
        report = plan["postcheck"]
    require(report["ok"] and report["voice"]["authorized"] and report["voice"]["credentials_valid"]
            and report["voice"]["slots"] == [options.slot]
            and report["voice"]["perception"] == "open" and report["voice"]["port_available"]
            and all(report["installation"][k]["matches"] for k in ("dll", "ai_binder"))
            and report["launch"]["method"] == method, "Installed files or grant do not match")
    stamp.write_text(json.dumps(build), encoding="utf8")
    launch = plan["launch_argv"]
    require(launch[:len(cli)+3] == [*cli, "launch", "--game", str(game)], "Launch target changed")
    preview = agent(launch)
    confirm(options, preview)
    require(preview["loader"] == method and not preview["apply"], "Incorrect launch preview")
    action = dispatch(base, "launch", dict(facts, installed_ok=True, launch_approved=True))
    started = int(time.time())
    result = agent([*cli, action, *launch[len(cli)+1:], "--apply"])
    confirm(options, result)
    require(result["status"] == "dispatched", "Launch not confirmed. Do not resend.")
    pid = result["session_pid"]
    port = report["voice"]["port"]
    print(f"Dispatched voice PID {pid} on {port}. Waiting for game connection.", flush=True)
    wait_ready(doctor, started, pid, port)


def wait_ready(doctor, started, pid, port):
    check = """
    $game = Get-Process -Name eldenring -ErrorAction SilentlyContinue |
        Where-Object { ([DateTimeOffset]$_.StartTime).ToUnixTimeSeconds() -ge [long]$env:ER_START }
    $link = Get-NetTCPConnection -State Established -LocalPort ([int]$env:ER_PORT) -LocalAddress 127.0.0.1 -ErrorAction SilentlyContinue |
        Where-Object { $_.OwningProcess -eq [int]$env:ER_VOICE }
    if ($game -and $link) { $game.Id }
    """
    env = dict(os.environ, ER_START=str(started), ER_PORT=str(port), ER_VOICE=str(pid))
    deadline = time.monotonic() + 125
    while time.monotonic() < deadline:
        time.sleep(2)
        status = agent(doctor, diagnostic=True)
        last = status["voice"].get("last_session") or {}
        if last.get("updated_at", 0) < started:
            continue
        require(last["state"] not in ("stopped", "failed"), "Voice stopped: " + last["reason"])
        if not status["game_running"] or last["state"] not in ("waiting", "running"):
            continue
        game = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", check],
                              capture_output=True, env=env, timeout=20,
                              creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
        if game.isdigit():
            print("Game PID", game.decode(), "connected.", last["reason"], flush=True)
            return
    raise RuntimeError("No confirmed new game connection. Inspect the session before retrying.")


if __name__ == "__main__":
    import msvcrt
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", required=True, type=Path)
    parser.add_argument("--game", required=True, type=Path)
    parser.add_argument("--slot", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--name", help="Optional conversation name, leaving the game profile intact")
    parser.add_argument("--listen", choices=["free", "wake", "ptt", "text"], required=True)
    parser.add_argument("--tts", action=argparse.BooleanOptionalAction, required=True)
    parser.add_argument("--apply", action="store_true")
    options = parser.parse_args()
    base = Path(os.environ["LOCALAPPDATA"]) / "ER-Echo/acceptance"
    base.mkdir(parents=True, exist_ok=True)
    # The OS releases this lock even after an interrupted run. Never kill a stale PID.
    with (base / "handoff.lock").open("a+b") as lock:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        run(options, base)
