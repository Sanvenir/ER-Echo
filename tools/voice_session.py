"""Run Setup's companion console and its own loopback Bridge together."""
import argparse
import asyncio
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import secrets
import sys
import time

from agent.role import alive
from agent.voice_feedback import NUMBERS
from bridge.agent_contract import line
from bridge.agent_server import Server
from bridge.agent_state import Bridge
from harness._launch import _job
from tools.agent_setup import private_directory
from tools.voice_game import HISTORY_FILE, HISTORY_LIMIT, recovery_history, recovery_item
from tools.voice_name import validate_name


PROVIDERS = ("local", "console", "dsh", "mcode")
_GAME_FAULTS = ("game_eof", "game_invalid", "game_heartbeat", "game_io")


def _record(folder, reason, result=None, *, reconnecting=False):
    """One last-known supervisor status, never transcripts, arguments or exceptions."""
    if reconnecting:
        state = "reconnecting"
    elif result is None:
        state = "running" if reason == "running" else "waiting"
    else:
        state = "failed" if result else "stopped"
    data = dict(state=state, reason=reason, updated_at=int(time.time()), exit_code=result)
    _save(folder, "voice-status.json", data)


def _save(folder, name, data):
    # An unavailable diagnostic path must never interrupt input or cleanup.
    with suppress(OSError):
        tmp = folder / f"{secrets.token_hex(16)}.tmp"
        stream = tmp.open("x", encoding="utf-8")
        try:
            with stream:
                json.dump(data, stream)
            tmp.replace(folder / name)
        finally:
            tmp.unlink(missing_ok=True)


class RecoveryLog:
    """The bound console keeps the original supervisor and private endpoint."""

    def __init__(self):
        self.directory = None
        if os.environ.get("ER_ECHO_VOICE_WATCH") == "1":
            folder = Path(os.environ.get("ER_ECHO_AGENT_DIR", ""))
            if folder.is_absolute() and folder.name.startswith("voice-"):
                self.directory = folder
        self.fault = None
        self.history = recovery_history(self.directory.parent) if self.directory else []
        self.started = self.frame_started = self.model_stage = None

    def _note(self, state, reason, stage, tool="", elapsed_ms=0, attempt=1, model_context="none"):
        if self.directory is None:
            return
        item = recovery_item(dict(state=state, reason=reason, stage=stage, tool=tool,
                                  elapsed_ms=min(max(0, elapsed_ms), 86400000), attempt=attempt,
                                  model_context=model_context, updated_at=int(time.time())), history=True)
        if item:
            self.history = [*self.history, item][-HISTORY_LIMIT:]
            _save(self.directory.parent, HISTORY_FILE, self.history)

    def frame_wait(self, fault):
        stage = "tool_slow" if getattr(fault, "stage", None) == "tool_slow" else "game_frame"
        tool = fault.tool if stage == "tool_slow" else ""
        elapsed = fault.elapsed_ms if stage == "tool_slow" else 0
        self.frame_started = time.monotonic(), stage, tool
        self._note("waiting", "frame_wait", stage, tool, elapsed)

    def frame_restored(self, model_context):
        if self.frame_started:
            start, stage, tool = self.frame_started
            self.frame_started = None
            self._note("restored", "frame_wait", stage, tool,
                       int((time.monotonic() - start) * 1000), model_context=model_context)

    def model(self, kind, data):
        # No transcripts, provider output, exceptions or identity information.
        if kind == "provider_error":
            stage = ("model_warmup" if data.get("stage") == "warmup" else
                     {"TimeoutError": "model_timeout", "OSError": "model_io"}.get(
                         data.get("error"), "model_invalid"))
            self.model_stage = stage
            self._note("waiting", "provider", stage, elapsed_ms=data.get("elapsed_ms", 0))
        elif kind == "provider_time" and data["status"] == "returned" and self.model_stage:
            self._note("restored", "provider", self.model_stage, elapsed_ms=data["elapsed_ms"])
            self.model_stage = None
        elif kind == "provider_time" and data["status"] == "returned" and data.get("model_reset"):
            reason = {"binding": "scope_changed", "retired": "turn_cancelled",
                      "offline": "provider"}[data["model_reset"]]
            self._note("restored", reason, "model_context", elapsed_ms=data["elapsed_ms"],
                       model_context="reset")

    def stopping(self):
        return self.directory is not None and (self.directory / "closing").exists()

    def update(self, state, attempt, *, reason=None, fault=None, model_context="none"):
        if self.fault is None:
            self.started = time.monotonic()
            self.frame_started = None
            stage = getattr(fault, "stage", "voice_host")
            tool = getattr(fault, "tool", None) or ""
            elapsed = min(86400000, max(0, getattr(fault, "elapsed_ms", 0)))
            # A lost game stream is observed by the supervisor, not the CLI.
            if self.directory and stage in ("tool_reply", "voice_host"):
                path = self.directory / "game-fault.json"
                with suppress(OSError, ValueError, KeyError, TypeError):
                    event = json.loads(path.read_bytes())
                    if event["stage"] in _GAME_FAULTS and 0 <= time.monotonic() - event["at"] < 5:
                        stage = event["stage"]
            self.fault = dict(reason=reason, stage=stage, tool=tool, elapsed_ms=elapsed)
        data = dict(self.fault, state=state, attempt=min(attempt, 1000000), updated_at=int(time.time()))
        if self.directory and recovery_item(data):
            _save(self.directory.parent, "voice-recovery.json", data)
            waiting = state == "waiting"
            _record(self.directory.parent, data["reason"] if waiting else "running",
                    reconnecting=waiting)
            # Keep the initial fault and final recovery even during long outages.
            if attempt == 1 or not waiting:
                elapsed = data["elapsed_ms"] if waiting else int((time.monotonic() - self.started) * 1000)
                self._note(state, data["reason"], data["stage"], data["tool"], elapsed,
                           data["attempt"], model_context)
        if state == "restored":
            self.fault = None
        return data


def voice_args(role, tts, provider=None, share_transcript=False, listen="ptt", slot=1, name=None):
    """Only built-in presets. No extra commands, models, audio files or role profiles."""
    if provider is None:
        provider = "console" if role else "local"
    if provider not in PROVIDERS or role not in (None, "scout", "guard"):
        raise ValueError("Unknown companion preset")
    if role and provider != "console":
        raise ValueError("Only the built-in console supports a role")
    if type(share_transcript) is not bool or share_transcript and provider != "dsh":
        raise ValueError("Only DSH supports optional transcript sharing")
    if type(tts) is not bool:
        raise ValueError("Expected a Windows speech switch")
    if listen not in ("ptt", "free", "wake") or (
            listen != "ptt" and not (provider == "console" or share_transcript)):
        raise ValueError("Continuous listening requires DSH sharing or a built-in voice role")
    autonomous = provider == "dsh" and share_transcript and listen in ("free", "wake")
    if type(slot) is not int or not 1 <= slot <= 10:
        raise ValueError("Expected one companion slot from 1 to 10")
    args = ["--mode", "C" if autonomous else "A", "--slots", str(slot), "--provider", provider]
    if name is not None:
        args.extend(["--name", validate_name(name)])
    if provider in ("local", "console") or share_transcript:
        args.extend(["--listen", listen, "--asr", "sensevoice",
                     "--player-subtitles", "overlay", "--subtitles", "overlay"])
        if listen == "ptt":
            args.append("--ptt-diagnostics")
    else:
        args.extend(["--subtitles", "console"])
    if provider == "console":
        # Only the two bundled, offline example roles receive these transcripts.
        args.extend(["--role", role or "scout", "--share-transcript"])
    elif share_transcript:
        args.append("--share-transcript")
    if tts:
        args.extend(["--tts", "sapi"])
    return args


async def wait_for_party(bridge, game=None, started=None, slot=1):
    # The DLL does not grant slots until a controller attaches. Read only the
    # live roster here. VoiceHost verifies the real grants after attachment.
    observer = object()
    previous = None
    while game is None or not game.done():
        reply = await bridge.call(observer, {"tool": "get_battlefield", "arguments": {}})
        if not reply["ok"]:
            status = ("等待本次启动的游戏连接，请进档。游戏退出时此窗口会自动关闭。"
                      if game is not None else
                      "等待游戏连接。请用 Setup 启动当前离线单人配置并进档。"
                      "已在游戏中但连不上时，请退出游戏，重新配置语音后再启动。")
        elif not alive(reply["data"]["player"]):
            status = "已连接游戏，等待玩家进入世界。"
        elif not any(actor["target"]["slot"] == slot and alive(actor)
                     for actor in reply["data"]["party"]):
            status = f"已进入世界，请让{NUMBERS[slot - 1]}号队友出战并保持存活。"
        elif started is not None and not started.is_set():
            status = "已发现队友，等待确认本次启动的游戏进程。"
        else:
            return game is None or not game.done()
        if status != previous:
            print(status, flush=True)
            previous = status
        await asyncio.sleep(.25)
    return False


@contextmanager
def private_endpoint(folder, endpoint):
    # Never replace a manual Bridge's endpoint.json. Try once so an ACL denial
    # fails promptly even on Windows, where mkdtemp retries PermissionError.
    rendezvous = folder / f"voice-{secrets.token_hex(16)}"
    rendezvous.mkdir(mode=0o700)
    path = rendezvous / "endpoint.json"
    try:
        path.write_bytes(line(endpoint))
        yield str(rendezvous)
    finally:
        path.unlink(missing_ok=True)
        for name in ("game-fault.json", "closing"):
            (rendezvous / name).unlink(missing_ok=True)
        rendezvous.rmdir()


async def run_console(server, directory, args, game):
    env = dict(os.environ, ER_ECHO_AGENT_DIR=directory, ER_ECHO_VOICE_WATCH="0")
    if game is not None:
        if game.done():
            return 0
        args = [*args, "--game-bound"]
        env["ER_ECHO_VOICE_WATCH"] = "1"
        server.on_fault = lambda stage: _save(Path(directory), "game-fault.json",
                                               dict(stage=stage, at=time.monotonic()))
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-E", "-B", "-S", "-X", "utf8", "-m", "echo_voice",
        *args, cwd=Path(__file__).resolve().parents[1],
        env=env)
    kill_job = None
    waiter = asyncio.create_task(child.wait())
    try:
        # Only our console, the CLI and its audio/character workers belong to
        # this job. Neither Setup nor the game is ever assigned to it.
        if os.name == "nt":
            kill_job = _job(child.pid)
        if game is None:
            return await waiter
        await asyncio.wait((game, waiter), return_when=asyncio.FIRST_COMPLETED)
        if game.done():
            return 0
        return waiter.result()
    finally:
        if game is not None:
            server.on_fault = None
        if child.returncode is None:
            # Let the console observe a lost session and close its microphone,
            # decoder and role normally. Bound the wait even during model load.
            if game is not None:
                with suppress(OSError):
                    (Path(directory) / "closing").touch()
            await server.close()
            with suppress(TimeoutError):
                await asyncio.wait_for(child.wait(), 1.5)
        if kill_job:
            with suppress(OSError):
                kill_job()
        if child.returncode is None:
            with suppress(ProcessLookupError):
                child.terminate()
            await child.wait()
        await asyncio.gather(waiter, return_exceptions=True)


async def run(folder, port, role=None, tts=False, *, game_since_ns=None, game_exe=None,
              provider=None, share_transcript=False, listen="ptt", perception="open", slot=1, name=None):
    args = voice_args(role, tts, provider, share_transcript, listen, slot, name)
    key = folder / "game.key"
    if key.is_symlink() or not key.is_file() or key.stat().st_size != 64:
        raise ValueError("invalid Agent installation")
    if perception not in ("shared", "open"):
        raise ValueError("Expected open perception")
    server = Server(Bridge([slot], "open"), bytes.fromhex(key.read_text("ascii")), "session")
    try:
        await server.start(port)
    except OSError:
        print(f"无法监听本机端口 {port}。请先关闭旧语音窗口、Bridge、Director 或导表工具。", flush=True)
        return 1
    game = started = None

    def finish(reason, code):
        if game is not None:
            _record(folder, reason, code)
        return code

    try:
        if game_since_ns is not None:
            from tools.voice_game import SESSION_REASONS, wait_game_exit

            started = asyncio.Event()
            game = asyncio.create_task(wait_game_exit(game_since_ns, game_exe, started=started))
            _record(folder, "waiting_for_party")
        print(f"本机 Bridge 已启动（127.0.0.1:{server.game_port}）。"
              "请保持窗口开启，按 Ctrl+C 可结束。等待期间不开麦。", flush=True)
        if await wait_for_party(server.bridge, game, started, slot):
            label = NUMBERS[slot - 1] + "号"
            greeting = f"发现{label}队友" + (f"「{name}」。" if name else "。")
            if listen in ("free", "wake"):
                wake_name = name or ("小月" if provider == "dsh" else ("岩舟" if role == "guard" else "小岚"))
                guide = ("自由对话，直接说话即可。" if listen == "free"
                         else f"唤醒续聊，先叫「{wake_name}」，安静一段时间后需要再次唤醒。")
                print(f"{greeting}{guide}麦克风将持续拾音，F2 静音，按住 F3 临时按键说话。"
                      "输入 /listen ptt 可仅使用按键，/quit 结束语音。", flush=True)
            elif "--listen" in args:
                print(f"{greeting}等待麦克风就绪后按住 F3 说「{name or label}回来」，松开提交。"
                      "F2 静音或恢复，输入 /quit 结束语音和 Bridge。", flush=True)
            else:
                print(f"{greeting}当前仅文字输入，不开麦。就绪后输入「{name or label}回来」并回车，"
                      "输入 /quit 结束本次会话和 Bridge。", flush=True)
            if provider in ("dsh", "mcode"):
                client = "DeepSeek Harness" if provider == "dsh" else "MiniMax Code"
                inputs = "键入的文字"
                if share_transcript:
                    inputs += {"ptt": "和按键语音转写", "free": "和持续拾音转写（可能包含旁人说话）",
                               "wake": "和唤醒后的语音转写（可能包含旁人说话）"}[listen]
                print(f"{client} 可接收{inputs}及战况，可能产生费用。按键短令由本机处理。", flush=True)
                if provider == "dsh" and listen in ("free", "wake"):
                    print(f"{name or label}会根据战况主动判断，即使未说话也可能消耗模型额度。"
                          "输入 /mode A 仅听指令，/mode C 恢复自主作战，/hold 暂停指挥。", flush=True)
            elif role or provider == "console":
                print("通过筛选的语音文字会交给包内示例角色，仅在本机处理。", flush=True)
            with private_endpoint(folder, server.endpoint) as rendezvous:
                if game is not None:
                    _record(folder, "running")
                result = await run_console(server, rendezvous, args, game)
            if game is None:
                return result
            if result and not game.done():
                reason = SESSION_REASONS.get(result, "voice_error")
                # Keep the immediate failure available to diagnostics during
                # the grace period. Normal game shutdown supersedes it below.
                _record(folder, reason, 1)
                # Convergence can stop sending frames well before Windows signals
                # process exit. Release all voice resources now, and let only the
                # watcher distinguish that teardown from a mid-game disconnect.
                status = await server.bridge.call(object(), {"tool": "get_battlefield", "arguments": {}})
                if not status["ok"]:
                    await server.close()
                    print("游戏连接中断，语音已停止。正在确认游戏是否退出…", flush=True)
                    await asyncio.wait((game,), timeout=30)
                if not game.done():
                    print(f"语音会话已停止（{reason}），未重发旧指令。", flush=True)
                    return 1
            if not game.done():
                return finish("user_stopped", 0)
        try:
            await game
        except TimeoutError:
            print("等待游戏启动超时，语音已关闭。", flush=True)
            return finish("game_timeout", 3)
        except OSError:
            print("无法继续跟踪本次游戏进程，已停止语音。", flush=True)
            return finish("watch_error", 1)
        print("本次游戏已退出，语音已关闭。", flush=True)
        return finish("game_exited", 0)
    except asyncio.CancelledError:
        finish("user_stopped", 0)
        raise
    except (OSError, ValueError):
        finish("voice_error", 1)
        raise
    finally:
        if game is not None:
            game.cancel()
            await asyncio.gather(game, return_exceptions=True)
        await server.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--port", type=int, default=7811)
    parser.add_argument("--slot", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--name", type=validate_name, help="companion nickname and wake word")
    parser.add_argument("--perception", choices=("shared", "open"), default="open", help=argparse.SUPPRESS)
    parser.add_argument("--role", choices=("scout", "guard"))
    parser.add_argument("--provider", choices=PROVIDERS)
    parser.add_argument("--listen", choices=("free", "wake", "ptt"), default="ptt")
    parser.add_argument("--share-transcript", action="store_true",
                        help="share accepted SenseVoice transcripts with DSH in the chosen listening mode")
    parser.add_argument("--tts", action="store_true", help="Windows SAPI playback")
    parser.add_argument("--game-since-ns", type=int, help="track the game started by Setup")
    parser.add_argument("--game-exe", help="absolute path to the expected game")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("invalid port")
    if args.game_since_ns is not None and args.game_since_ns <= 0:
        parser.error("invalid game start time")
    if args.game_exe is not None and (args.game_since_ns is None or not Path(args.game_exe).is_absolute()):
        parser.error("--game-exe requires --game-since-ns and an absolute path")
    if args.share_transcript and args.provider != "dsh":
        parser.error("--share-transcript requires --provider dsh")
    if args.role and args.provider not in (None, "console"):
        parser.error("--role requires the built-in console")
    if args.listen != "ptt" and not (args.share_transcript or args.provider == "console" or args.role):
        parser.error("continuous input requires --provider dsh --share-transcript or a built-in role")
    try:
        result = asyncio.run(run(private_directory(), args.port, args.role, args.tts,
                                 perception=args.perception, slot=args.slot, name=args.name,
                                 provider=args.provider, share_transcript=args.share_transcript, listen=args.listen,
                                 game_since_ns=args.game_since_ns, game_exe=args.game_exe))
    except PermissionError:
        print("语音组件访问被拒绝。请确认已完整解压到个人可写目录，"
              "并且安装和游戏语音使用同一 Windows 用户。")
        result = 1
    except (OSError, ValueError):
        print("无法启动本机语音。请检查完整安装及本机 Agent 私有目录，回到 Setup 重新配置。")
        result = 1
    if result and result != 3:
        print("语音会话未正常运行。检查上方提示，确认仅使用当前离线单人配置后重试。")
        if args.game_since_ns is None and sys.stdin and sys.stdin.isatty():
            with suppress(EOFError):
                input("按回车关闭此窗口。")
    return result


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
