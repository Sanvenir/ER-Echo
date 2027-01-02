"""Offline companion console. Only an explicit --listen can enable a microphone."""
import argparse
import asyncio
import json
from pathlib import Path
import queue
import sys
import threading
from uuid import uuid4

from agent.__main__ import parse_slots
from agent.host import Stopped
from agent.role import Role, alive
from agent.stdio import Session, SessionLost
from echo_session import SessionOptions
from tools.voice_name import validate_name
import voice_contract as wire


def arguments():
    p = argparse.ArgumentParser(description="ER Echo Voice V4 | offline companion console",
                                allow_abbrev=False)
    p.add_argument("--slots", type=parse_slots, help="1, 1,2 or all")
    p.add_argument("--name", type=validate_name, help="nickname and wake word for a single companion")
    p.add_argument("--mode", choices="ABC")
    p.add_argument("--goal", choices=["protect"])
    p.add_argument("--persona", default=Role.persona)
    p.add_argument("--provider", choices=["dsh", "mcode", "stdio", "local", "console"])
    p.add_argument("--conversation", choices="ABC", help="A receipts, B chat, C companion")
    p.add_argument("--role", help="initial role ID from --roles or the selected console")
    p.add_argument("--roles", type=Path, help="local JSON object of permitted role profiles")
    p.add_argument("--panel-command", type=Path, help="trusted JSON argv file for a read-only console")
    p.add_argument("--model", help="provider model if supported")
    p.add_argument("--command", type=Path, help="trusted UTF-8 JSON argv file for this provider")
    p.add_argument("--timing", action="store_true", help="local timing diagnostics")
    p.add_argument("--json", action="store_true", help="NDJSON events on stderr, dialogue on stdout")
    p.add_argument("--game-bound", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--list-devices", action="store_true", help="list recording devices and exit without recording")
    p.add_argument("--list-voices", action="store_true", help="list installed speech voices and exit")
    p.add_argument("--list-outputs", action="store_true", help="list playback devices and exit")
    p.add_argument("--tts", choices=("off", "sapi", "silent"), default="off",
                   help="enable local speech or synthesize silently for testing")
    p.add_argument("--subtitles", choices=("console", "overlay"), help="enable local feedback and captions")
    p.add_argument("--voice", help="installed Windows speech voice")
    p.add_argument("--volume", type=int, default=70)
    p.add_argument("--rate", type=int, default=0)
    p.add_argument("--output-device", type=int)
    p.add_argument("--mood", choices=("auto", "neutral", "calm", "urgent", "happy", "sad"), default="auto")
    p.add_argument("--listen", choices=("ptt", "wake", "open", "free"),
                   help="push-to-talk, wake window, addressed speech, or hands-free dialogue")
    p.add_argument("--ptt-test", action="store_true",
                   help="test PTT locally without a game, Bridge, role, playback or actions")
    p.add_argument("--role-test", action="store_true",
                   help="try a simulated teammate (default slot 1), without connecting to the game")
    p.add_argument("--asr", choices=("sensevoice", "sapi"),
                   help="select local speech recognition")
    p.add_argument("--ptt-diagnostics", action="store_true",
                   help="show local key state, input level, recognition timing and rejection reasons")
    p.add_argument("--player-subtitles", choices=("console", "overlay", "off"),
                   help="show your PTT transcript locally, separate from companion speech")
    p.add_argument("--context", choices=("on", "off"), default="on",
                   help="resolve references locally in this session (default on)")
    p.add_argument("--voice-config", type=Path, help="UTF-8 JSON audio settings")
    p.add_argument("--replay-wav", type=Path, action="append", help="replace microphone with local WAV for /replay N")
    p.add_argument("--share-transcript", action="store_true",
                   help="share accepted speech with a trusted stdio/console role or DSH")
    args = p.parse_args()
    if args.list_devices or args.list_voices or args.list_outputs:
        return args
    if args.role_test:
        if (args.ptt_test or args.provider not in (None, "console") or args.panel_command
                or args.goal or args.mode not in (None, "A")
                or args.slots is not None and len(args.slots) != 1):
            p.error("--role-test is a console preview only, mode A, one slot, without a panel")
        args.mode, args.slots, args.provider = "A", args.slots or (1,), "console"
        if not args.subtitles:
            args.subtitles = "console"
    if args.name and (args.roles or not args.slots or len(args.slots) != 1):
        p.error("--name requires one slot and cannot override --roles")
    if args.ptt_test:
        if (args.listen not in (None, "ptt") or args.share_transcript or args.tts != "off"
                or args.subtitles or args.player_subtitles == "overlay"
                or any(opt is not None for opt in (args.mode, args.slots, args.goal, args.provider,
                    args.conversation, args.command, args.panel_command, args.role, args.roles, args.model))):
            p.error("--ptt-test is local only. Omit game, role, sharing and output options")
        args.listen = "ptt"
        args.ptt_diagnostics = True
        if not args.asr and not args.voice_config:
            args.asr = "sensevoice"
        if args.player_subtitles is None and not args.json:
            args.player_subtitles = "console"
    if args.player_subtitles == "off":
        args.player_subtitles = None
    if args.json and args.player_subtitles == "console":
        p.error("console transcripts cannot be mixed with --json diagnostics")
    if not (0 <= args.volume <= 100 and -10 <= args.rate <= 10
            and (args.output_device is None or 0 <= args.output_device < 0xffffffff)
            and (args.voice is None or wire.printable(args.voice, 128))):
        p.error("invalid voice, volume (0..100), rate (-10..10) or output device")
    if not args.ptt_test and (args.mode is None or args.slots is None or args.provider is None):
        p.error("--mode, --slots and --provider are required")
    if not args.listen and (args.voice_config or args.replay_wav or args.share_transcript
                            or args.asr or args.player_subtitles or args.ptt_diagnostics):
        p.error("audio options require --listen")
    if args.listen == "free" and not args.share_transcript:
        p.error("--listen free requires a dialogue provider and --share-transcript")
    if args.provider == "console" and args.model:
        p.error("select a model in the external console")
    if args.provider == "console" and args.conversation is None:
        args.conversation = "C"
    if args.share_transcript and not (args.provider in ("stdio", "console") or
                                      args.provider == "dsh" and args.listen in ("ptt", "wake", "free")):
        p.error("speech sharing requires a trusted stdio/console provider or DSH with ptt, wake, or free")
    if args.provider == "dsh" and args.share_transcript and args.listen in ("free", "wake"):
        if args.conversation is None:
            args.conversation = "B"
    if args.replay_wav and len(args.replay_wav) > 64:
        p.error("at most 64 WAV inputs")
    if args.provider == "stdio" and args.command is None:
        p.error("--provider stdio requires --command")
    if args.provider == "local" and (args.command or args.model or args.mode != "A"):
        p.error("local mode only supports explicit short commands (--mode A)")
    if not wire.printable(args.persona, 1024):
        p.error("invalid persona")
    return args


def command(path):
    if path is None:
        return None
    argv = json.loads(path.read_text("utf-8-sig"))
    if not isinstance(argv, list) or not 1 <= len(argv) <= 64 or not all(
            wire.printable(s, 8192) for s in argv):
        raise ValueError("expected an argv array")
    return argv


def lines(chunks):
    buf = bytearray()
    overflow = False
    for chunk in chunks:
        parts = chunk.split(b"\n")
        for i, part in enumerate(parts):
            if len(buf) + len(part) > 2049:
                overflow = True
            elif not overflow:
                buf.extend(part)
            if i + 1 == len(parts):
                continue
            try:
                yield "" if overflow else buf.removesuffix(b"\r").decode("utf8")
            except UnicodeDecodeError:
                yield ""
            buf.clear()
            overflow = False


def read_input(loop, enqueue):
    """Read only complete lines. Never interpret a truncated prefix as a short command."""
    try:
        # On Windows the raw console streams translate UTF-16 to/from UTF-8.
        # Avoid holding a buffered I/O lock while the main thread is exiting.
        stream = getattr(sys.stdin.buffer, "raw", sys.stdin.buffer)
        for text in lines(iter(lambda: stream.read(2048), b"")):
            loop.call_soon_threadsafe(enqueue, text)
    except (OSError, RuntimeError):
        pass
    finally:
        try:
            loop.call_soon_threadsafe(enqueue, None)
        except RuntimeError:
            pass


class Output:
    """One bounded, disposable writer per stream. A slow reader never owns the lease."""
    def __init__(self, stream):
        self.stream = getattr(stream.buffer, "raw", stream.buffer)
        self.items = queue.Queue(128)
        self.worker = threading.Thread(target=self._drain, daemon=True)
        self.worker.start()

    def _drain(self):
        try:
            while (item := self.items.get()) is not None:
                data = memoryview((item + "\n").encode("utf-8"))
                while data:
                    written = self.stream.write(data)
                    if not written:
                        return
                    data = data[written:]
        except (OSError, ValueError):
            return

    def send(self, text, *, diagnostic=False):
        if diagnostic and self.items.qsize() >= 32:
            return
        try:
            self.items.put_nowait(text)
        except queue.Full:
            pass

    def finish(self):
        try:
            self.items.put_nowait(None)
        except queue.Full:
            return
        self.worker.join(.25)


class Decisions:
    def __init__(self, adapter, emit, journal=None):
        self.adapter, self.emit = adapter, emit
        self.journal = journal

    @property
    def verified_recall(self):
        return getattr(self.adapter, "verified_recall", None)

    async def __call__(self, request):
        wire.validate(request)
        start = wire.now_ms()
        info = dict(turn=request["turn"], epoch=request["epoch"], source=request["source"])
        if self.journal:
            self.journal("offered", request)
        self.emit("thinking", info)
        status = "failed"
        try:
            if self.adapter is None:
                self.emit("local_only", None)
                reply = wire.respond(request, {})
            else:
                reply = await self.adapter(request)
            wire.accept(request, reply)
            if self.journal:
                self.journal("selected", reply)
            status = "returned"
            return reply
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except (ValueError, TimeoutError, OSError) as exc:
            self.emit("provider_error", dict(info, error=type(exc).__name__, elapsed_ms=wire.now_ms()-start))
            raise
        finally:
            stats = getattr(self.adapter, "last_stats", {})
            if status == "returned" and stats.get("dialogue") in (
                    "answered", "skipped", "timeout", "unavailable", "invalid"):
                self.emit("dialogue", dict(info, state=stats["dialogue"], elapsed_ms=wire.now_ms()-start))
            counts = {key: stats[key] for key in ("ready_ms", "first_text_ms", "intent_ms",
                      "inputTokens", "outputTokens", "totalTokens", "cachedReadTokens",
                      "session_no", "context_used", "context_size", "tool_calls", "denied", "speech_filtered")
                      if wire.integer(stats.get(key))}
            if stats.get("model_reset") in ("binding", "offline", "retired"):
                counts["model_reset"] = stats["model_reset"]
            self.emit("provider_time", dict(info, status=status, elapsed_ms=wire.now_ms()-start, **counts))


class Console:
    def __init__(self, args, sid, audio):
        self.args, self.sid, self.audio = args, sid, audio
        self.options = SessionOptions(self)
        self.out, self.err = Output(sys.stdout), Output(sys.stderr)
        self.input_turn = self.output_turn = self.epoch = 0
        self.playing = None
        self.host = None
        self.speech = None
        self.replies = None
        self.player = None
        self.quit = asyncio.Event()
        self.reconnecting = False
        self._reading = False
        self._online_once = False
        self._prewarm = None
        self._model_binding = self._saved_context = self.recovery = None
        self._continuity = args.provider == "dsh" and args.game_bound
        self._dialogue_anchor = None
        self.journal = None
        if args.game_bound:
            from tools.voice_session import RecoveryLog
            self.recovery = RecoveryLog()
            if self.recovery.directory:
                from voice.action_log import ActionLog
                try:
                    self.journal = ActionLog(self.recovery.directory.parent)
                except (OSError, RuntimeError):
                    pass

    def report(self, kind, data):
        if self.journal and kind == "audio":
            self.journal(kind, data)
        if self.recovery and self.args.provider in ("dsh", "mcode") and kind in ("provider_error", "provider_time"):
            self.recovery.model(kind, data)
        if self.player:
            self.player.event(kind, data)
        if kind in ("audio", "played", "playback", "voice_decision", "submit", "receipt"):
            self.options.notify(kind, data)
        if self.args.json:
            self.err.send(json.dumps(dict(kind=kind, at_ms=wire.now_ms(), data=data),
                                     ensure_ascii=False, allow_nan=False), diagnostic=kind == "timing")
        elif kind == "ready":
            if data.get("test"):
                self.err.send("F2 静音或恢复。/device 编号 切换设备，/resume 重连，/quit 退出。")
                return
            if self.args.role_test:
                self.err.send(f"【试聊】模拟 {self.args.slots[0]} 号队友，未连接游戏。只预览动作，不产生游戏回执。")
            self.err.send("文字指挥已就绪。输入 /status 查状态，/pause 暂停并退出。")
            if self.args.listen:
                self.err.send("允许将筛选后的对话转写交给当前角色。" if self.args.share_transcript
                              else "语音只走本机短令。与角色语音交流需启动时加 --share-transcript。")
            self.err.send("用 /mode、/conversation、/listen、/role 切换设置。/hold 暂停指挥，/resume 恢复。")
            if self.host.role.tactical:
                self.err.send("战术模式 " + self.host.role.mode + "。/mode A 仅听指令，/mode C 自主作战，/hold 暂停。")
            self.err.send("用 /v4 查看战术约定和共同经历。经历默认关闭，跨局约定须手动重绑。")
            if self.replies:
                self.err.send("已启用回应。/skip 跳过当前回复，/quiet 静音，/speak 恢复已启用的播音。")
        elif kind == "reconnect":
            from voice.player import reconnect_notice
            message = reconnect_notice(data)
            if message:
                self.err.send(message)
                if data["state"] == "waiting":
                    self.err.send("静音设置会保留，输入 /quit 可结束语音。")
        elif kind == "voice_binding":
            from voice.player import BINDING
            self.err.send(BINDING[data["state"]])
        elif kind == "played" and data["status"] == "failed":
            self.err.send("播音失败，本次回复改用文字。")
        elif kind == "caption" and data["state"] == "failed":
            self.err.send("字幕浮窗不可用，仍可查看控制台。")
        elif kind == "playback" and (self.args.timing or data["state"] == "playing"):
            self.err.send(kind + " " + json.dumps(data), diagnostic=True)
        elif kind == "audio":
            from voice.live import audio_notice
            message = audio_notice(data)
            if message and not (self.args.ptt_diagnostics and data["state"] == "speech"):
                self.err.send(message)
            if self.args.timing and "asr_ms" in data:
                self.err.send("audio " + json.dumps(data), diagnostic=True)
        elif (kind == "clarify" and not self.replies
              and data.get("reason") not in ("pending", "unverified_task", "transfer_failed")):
            from agent.voice_host import clarify_text
            self.err.send(clarify_text(data))
        elif kind == "formation":
            state = {"moving": "正在调整", "holding": "已到位", "blocked": "路线受阻",
                     "paused": "暂时离位", "off": "已解除"}.get(data["state"], "等待确认")
            if data["state"] == "off":
                self.err.send("阵型已解除。")
            else:
                f, r = data["forward_m"], data["right_m"]
                axes = ("前" if f > 0 else "后") + str(abs(f)) + "米" if f else ""
                if r:
                    axes += ("右" if r > 0 else "左") + str(abs(r)) + "米"
                self.err.send(f"阵位 · {axes or '玩家身边'} · {state}")
        elif kind == "receipt":
            for item in data["outcomes"]:
                self.err.send(f'[{item["target"]["slot"]}] {item["state"]} · {item["code"]}')
        elif kind == "channel":
            label = "只读面板" if data["panel"] else "角色控制台"
            state = {"offline": "离线，本地指令可用", "online": "已连接",
                     "connecting": "连接中", "busy": "忙碌"}.get(data["state"], data["state"])
            self.err.send(f"{label} {data['role']} · {state}")
        elif kind == "discard" and data == "speech_local_only":
            self.err.send("转写未分享，角色没有收到这句话。请使用文字或启动时加 --share-transcript。")
        elif kind in ("stop", "error", "unbound", "discard", "rejected", "status", "voice_decision",
                      "session", "listening"):
            self.err.send(kind + " " + json.dumps(data, ensure_ascii=False))
        elif kind == "preview":
            from agent.voice_practice import describe
            self.err.send("【仅预览】" + describe(data))
        elif kind == "voice_route" and data["kind"] == "chat" and self.options.peer:
            name = self.options.roles[self.options.key].get("name", "角色")
            self.err.send(f"等待{name}回应中… 仍可输入新指令。", diagnostic=True)
        elif kind == "dialogue":
            labels = dict(answered="模型已答复", skipped="角色选择沉默", timeout="模型超时",
                          unavailable="模型不可用", invalid="模型回复未通过检查")
            self.err.send(f"角色对话 · {labels[data['state']]} · {data['elapsed_ms']} ms")
        elif kind == "provider_error":
            self.err.send("角色没有有效回复。仍可尝试本地短令或 /pause。")
        elif kind == "local_only":
            self.err.send("本地模式只处理短令。")
        elif self.args.timing and kind in ("timing", "provider_time"):
            self.err.send(kind + " " + json.dumps(data, ensure_ascii=False), diagnostic=True)

    def receipts(self, messages):
        for message in messages:
            wire.validate(message)
            if (message["kind"] == "played" and wire.identity(message) == self.playing
                    and message["part"] == 1):
                self.playing = None
                self.report("simulated_audio", dict(status=message["status"], turn=message["turn"]))

    def interrupt(self):
        if self.replies:
            self.replies.interrupt()
        if self.playing:
            sid, epoch, turn = self.playing
            self.receipts(self.audio.receive(wire.event("stop", sid, turn, epoch)))
            self.playing = None

    def barge_in(self, at_ms=None):
        if self.replies:
            self.replies.interrupt(at_ms)
            self.host.interrupt_playback(tentative=at_ms is not None)
        else:
            self.interrupt()

    def emit(self, kind, data):
        if self.journal:
            # Retries retain their originating turn even after a later utterance.
            origin = getattr(self.host, "_speaking", None) if kind in ("submit", "player_wait") else None
            self.journal(kind, data, input_turn=getattr(origin, "turn", None))
        if kind == "scout":
            return  # Local movement diagnostics, never dialogue or a notification.
        if self.recovery and kind == "thinking":
            self._model_binding = self._binding()
            self._mark_dialogue()
        if kind == "voice_route":
            peer = self.options.peer
            if peer:
                peer.note_input(self.sid, data["epoch"], data["turn"], data["origin"],
                                practice=self.args.role_test)
            self.report(kind, data)
        elif kind == "interrupt":
            self.options.notify("interrupt", {})
            self.interrupt()
        elif kind == "voice_reset":
            if self.recovery:
                reason = data["reason"]
                rebind = reason in ("control or binding changed", "actor lifecycle")
                if not rebind:
                    self._dialogue_anchor = None
                if reason == "waiting for game frame":
                    self._remember_context()
                    self.recovery.frame_wait(getattr(self.host.call, "last_fault", None))
                elif reason == "game frame restored":
                    self.recovery.frame_restored(self._resume_context())
                elif reason == "session lost":
                    if not self.reconnecting and not self._saved_context:
                        self._remember_context()
                else:
                    self._saved_context = None
                    if rebind and not self._continue_dialogue():
                        self._prewarm_binding(data["epoch"])
            self.report(kind, data)
            if self.args.game_bound and not self.args.json:
                if data["reason"] == "waiting for game frame":
                    self.err.send("等待游戏恢复更新，超过 10 秒会重新连接。等待期间不接受指令。")
                elif data["reason"] == "game frame restored":
                    self.err.send("已恢复游戏连接。上轮指令不会重发，请确认队友在场后重新说话或输入。")
            self.sync_epoch()
        elif kind in ("say", "acknowledge", "feedback"):
            from harness.speech import speakable
            if self.quit.is_set():
                return
            data = speakable(data)
            if data is None:
                self.report("discard", "unsafe_speech")
                return
            if self.replies:
                self.replies.say(data, self.host.epoch, acknowledgement=kind == "acknowledge",
                                 follow_up=kind == "feedback")
                return
            self.interrupt()
            self.output_turn += 1
            message = wire.event("play", self.sid, self.output_turn, self.host.epoch,
                                 text=data, part=1)
            self.out.send(data)
            self.playing = wire.identity(message)
            self.receipts(self.audio.receive(message))
        elif kind in ("voice_binding", "voice_decision", "thinking", "provider_error", "local_only", "receipt", "preview", "dialogue", "speech_context", "context", "speech_drop", "formation",
                      "submit", "unbound", "error", "discard", "provider_time", "timing", "clarify"):
            self.report(kind, data)

    def input(self, line):
        if self.quit.is_set():
            return
        if line is None or line.strip() in ("/pause", "/quit"):
            self.interrupt()
            self.quit.set()
            return
        if self.reconnecting:
            command = line.strip()
            if command == "/status":
                self.report("status", dict(reconnecting=True, paused=self.host.paused,
                                           audio=self.speech.describe() if self.speech else "off"))
            elif command == "/mute" and self.speech:
                self.speech.mute(True)
            elif command == "/hold":
                self.host.paused = True
            elif command == "/quiet" and self.replies:
                self.replies.control(command, self.barge_in)
            else:
                self.report("rejected", "reconnecting")
            return
        if self.args.ptt_test:
            if line.strip() == "/status":
                self.report("status", dict(test=True, audio=self.speech.describe()))
            elif not self.speech.control(line.strip()):
                self.report("rejected", "test_only")
            return
        if self.args.game_bound and self.args.provider == "dsh" and line.strip() in (
                "/continuity on", "/continuity off"):
            self._continuity = line.strip().endswith(" on")
            self._dialogue_anchor = None
            self.report("status", dict(continuity=self._continuity))
            return
        if line.strip() == "/status":
            stats = getattr(self.host.decide.adapter, "last_stats", {})
            window = {k: stats[k] for k in ("session_no", "context_used", "context_size")
                      if wire.integer(stats.get(k))}
            self.report("status", dict(self.host._summary(), **self.options.describe(), context=self.args.context,
                                       continuity=self._continuity, formation=self.host.formation(), **window,
                                       output=self.replies.describe() if self.replies else "off",
                                       audio=self.speech.describe() if self.speech else "off"))
            return
        if line.startswith("/"):
            try:
                if self.options.configure(line.strip()):
                    return
            except (ValueError, OSError, RuntimeError):
                self.report("rejected", "session")
                return
        if self.host.paused and not line.startswith("/"):
            self.report("rejected", "paused")
            return
        if self.replies and line.startswith("/"):
            try:
                if self.replies.control(line.strip(), self.barge_in):
                    self.report("status", dict(output=self.replies.describe()))
                    return
            except (ValueError, OSError, RuntimeError):
                self.report("rejected", "output")
                return
        if self.speech and line.startswith("/"):
            try:
                if self.speech.control(line.strip()):
                    return
            except (OSError, ValueError, RuntimeError):
                self.report("rejected", "audio")
                return
        from voice.live import directed
        name = self.options.roles[self.options.key].get("name", self.options.name)
        line, _ = directed(line, name)
        if not wire.printable(line, 512) or line.lstrip().startswith("/"):
            self.report("rejected", "input")
            return
        if self.speech:
            self.speech.reset(replacing_with_text=True)
        self.barge_in()
        self.input_turn += 1
        try:
            messages = self.audio.capture(line, turn=self.input_turn, epoch=self.host.epoch,
                                          source="text")
            for m in messages:
                if not self.host.feed(wire.validate(m)):
                    self.report("rejected", dict(kind=m["kind"], turn=m["turn"]))
                    return
            self.report("input", dict(turn=self.input_turn))
        except ValueError:
            self.report("rejected", "input")

    async def test_input(self):
        # No Bridge, provider, playback, peer or command dispatcher is constructed.
        self.host = _TestSink()
        self.speech.start()
        self.report("ready", dict(test=True, engine=self.speech.cfg.engine))
        loop = asyncio.get_running_loop()
        threading.Thread(target=read_input, args=(loop, self.input), daemon=True).start()
        await self.quit.wait()
        self.report("stop", "test")

    def _read_once(self):
        if not self._reading:
            self._reading = True
            loop = asyncio.get_running_loop()
            threading.Thread(target=read_input, args=(loop, self.input), daemon=True).start()

    def _binding(self):
        # This key is used only in memory. Do not put it into diagnostics.
        h = self.host
        field = h.field
        if (not field or h.paused or not h.targets or field["control"] != "ready"
                or not alive(field["player"])):
            return None
        ctx = field["context"]
        return (ctx["session_id"], ctx["world_id"], ctx["controller_id"], ctx["control_seq"],
                field["perception"], tuple((g["slot"], g["actor_id"]) for g in field["grants"]),
                tuple((t["slot"], t["actor_id"]) for t in h.targets), h.role, self.options.key,
                h.conversation, h.allow_speech_provider, field.get("dialogue_generation"))

    def _dialogue_key(self):
        """Opaque in-process proof, never copied to prompts or diagnostics."""
        h = self.host
        f = h.field
        if (not self._continuity or not f or h.paused or h.role.slots == "all"
                or len(h.role.slots) != 1 or not wire.integer(f.get("dialogue_generation"), 1)
                or not alive(f["player"]) or f["control"] not in ("ready", "player")):
            return None
        if h.ready:
            if (len(h.targets) != 1 or h.targets != f["grants"]
                    or h.targets[0]["slot"] != h.role.slots[0]):
                return None
        elif f["grants"]:
            return None
        ctx = f["context"]
        return (ctx["session_id"], ctx["world_id"], ctx["controller_id"], f["perception"],
                f["dialogue_generation"], h.role, self.options.key, h.conversation, h.allow_speech_provider)

    def _mark_dialogue(self):
        self._dialogue_anchor = None
        key = self._dialogue_key()
        if key and self.host.ready:
            ctx = self.host.field["context"]
            self._dialogue_anchor = (key, (self.sid, self.host.epoch), ctx["snapshot_seq"], ctx["sample_ms"])

    def _continue_dialogue(self):
        # VoiceHost has already retired all game work, speech and pacts. Only
        # an idle DSH conversation may outlive the old entity, never its grant.
        anchor, self._dialogue_anchor = self._dialogue_anchor, None
        if not anchor:
            return False
        key, previous, seq, stamp = anchor
        h = self.host
        ctx = h.field["context"]
        adapter = h.decide.adapter
        state = "reset"
        if (key == self._dialogue_key() and ctx["snapshot_seq"] > seq and ctx["sample_ms"] >= stamp
                and h._fresh(ctx, h.observed) and getattr(adapter, "idle_scope", None)
                and adapter.idle_scope(previous)):
            if not h.ready:
                # Do not prompt, move the ACP scope or refresh the grant while absent.
                self._dialogue_anchor = anchor
                state = "waiting"
            elif adapter.resume_scope(previous, (self.sid, h.epoch)):
                self._model_binding = self._binding()
                self._mark_dialogue()
                state = "preserved"
        self.emit("context", dict(state=state, epoch=h.epoch))
        return state != "reset"

    def _remember_context(self):
        self._saved_context = None
        if self.args.provider not in ("dsh", "mcode"):
            return
        adapter = self.host.decide.adapter
        previous = self.sid, self.epoch
        binding = self._binding()
        idle = getattr(type(adapter), "idle_scope", None)
        if binding and binding == self._model_binding and idle and idle(adapter, previous):
            ctx = self.host.field["context"]
            self._saved_context = (binding, previous, ctx["snapshot_seq"], ctx["sample_ms"])

    def _resume_context(self):
        saved, self._saved_context = self._saved_context, None
        if self.args.provider not in ("dsh", "mcode"):
            return "none"
        if saved and self.host.ready:
            binding, previous, seq, stamp = saved
            ctx = self.host.field["context"]
            adapter = self.host.decide.adapter
            if (binding == self._binding() and ctx["snapshot_seq"] > seq
                    and ctx["sample_ms"] >= stamp
                    and adapter.resume_scope(previous, (self.sid, self.host.epoch))):
                self._mark_dialogue()
                return "preserved"
        return "reset"

    def _prewarm_binding(self, epoch):
        # Start on the death/loading frame rather than on the first order
        # after respawn. No game facts or player input enter this handshake.
        if (self.args.provider not in ("dsh", "mcode") or self.quit.is_set()
                or self.reconnecting or self._prewarm and not self._prewarm.done()):
            return
        adapter = self.host.decide.adapter
        if getattr(type(adapter), "prepare_reconnect", None):
            self._prewarm = asyncio.create_task(
                self._warm_replacement(adapter, rebind=(self.sid, epoch)))

    async def _warm_replacement(self, adapter, *, rebind=None):
        # A cold DSH launch can take longer than a combat order's lifetime.
        # Never queue a prompt or a game action while bringing up a new peer.
        prepare = getattr(adapter, "prepare_reconnect", None)
        if prepare:
            try:
                handshake = prepare() if rebind is None else prepare(rebind=rebind)
                await asyncio.wait_for(handshake, 10)
            except (TimeoutError, ValueError, OSError):
                self.report("provider_error", dict(stage="warmup"))

    def _new_host(self, role, call, adapter):
        from agent.voice_host import VoiceHost
        Host = VoiceHost
        if self.args.role_test:
            from agent.voice_practice import PracticeHost
            Host = PracticeHost
        previous = self.host
        if previous:
            role = previous.role
        self.host = Host(role, call, Decisions(adapter, self.emit, self.journal), self.emit,
                              sid=self.sid, timing=self.args.timing, local_commands=True,
                              semantic=self.args.provider in ("dsh", "mcode"),
                              conversation=previous.conversation if previous else self.args.conversation,
                              spoken_feedback=bool(self.replies), coalesce_feedback=bool(self.replies),
                              allow_speech_provider=self.args.share_transcript,
                              pacts=self.options.notebook(),
                              context_enabled=self.args.context == "on")
        self.host.game_bound = self.args.game_bound
        self.host.companion_name = self.options.roles[self.options.key].get("name", self.options.name)
        if previous:
            self.host.paused = previous.paused
            # Never match an old ASR result, role reply or acknowledgement.
            self.host.epoch = previous.epoch + 1
            # Never recycle model-visible choice labels after reconnecting.
            self.host._decision_id = previous._decision_id

    async def _serve(self, recovery=None, attempt=0):
        if self.reconnecting:
            await self.host.start(reconnecting=True)
        else:
            await self.host.start()
        if self.quit.is_set() or recovery and recovery.stopping():
            return
        if self.reconnecting:
            deferred = self._saved_context is not None
            model_context = self._resume_context()
            if deferred and model_context == "reset":
                # We deferred a cold launch to try the old idle conversation.
                # Its authority did not match. Recheck the roster after warmup
                # instead of accepting orders against the pre-warmup frame.
                old = self.host
                await old.close()
                await self._warm_replacement(old.decide.adapter)
                if self.quit.is_set() or recovery.stopping():
                    return
                self._new_host(old.role, old.call, old.decide.adapter)
                await self.host.start(reconnecting=True)
        self.sync_epoch()
        if self.reconnecting:
            self.reconnecting = False
            if self.speech:
                self.speech.suspend(False)
            self.report("reconnect", recovery.update("restored", attempt, model_context=model_context))
        if self._online_once:
            await self.steps()
            return
        if self.replies:
            self.replies.set_epoch(self.host.epoch)
        # Keep consuming game updates during the first panel handshake.
        worker = asyncio.create_task(self.steps())
        try:
            if not self.options.started:
                await self.options.start()
            if not self.quit.is_set() and not worker.done():
                if self.speech:
                    self.speech.start()
                self._online_once = True
                role = self.host.role
                self.report("ready", dict(provider=self.args.provider, mode=role.mode, practice=self.args.role_test,
                                          slots=role.slots, epoch=self.epoch, context=self.args.context,
                                          conversation=self.host.conversation, role=self.options.key))
                self._read_once()
            await worker
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def _bound_sessions(self, role, adapter):
        from tools.voice_game import SESSION_REASONS, session_exit
        recovery = self.recovery
        attempt = 0
        while not self.quit.is_set() and not recovery.stopping():
            # New pipe, new owner and new host. In particular, never consume
            # a late reply from a timed-out FIFO or replay a pending write.
            session = Session()
            session.read_grace = .75
            try:
                async with session as call:
                    self._new_host(role, call, adapter)
                    try:
                        await self._serve(recovery, attempt)
                        return
                    finally:
                        await self.host.close()
            except (Stopped, SessionLost) as exc:
                reason = SESSION_REASONS.get(session_exit(str(exc)))
                if not reason:
                    raise
                if self.quit.is_set() or recovery.stopping():
                    return
                if not self.reconnecting:
                    attempt = 0
                    self.reconnecting = True
                    self.interrupt()
                    if self.speech:
                        self.speech.suspend(True)
                    self._read_once()
                attempt += 1
                fault = exc if isinstance(exc, SessionLost) else getattr(session, "last_fault", None)
                data = recovery.update("waiting", attempt, reason=reason, fault=fault)
                self.report("reconnect", data)
                deferred = self._saved_context is not None
                if reason != "disconnected" or data["stage"] not in ("tool_timeout", "tool_io", "tool_eof"):
                    self._saved_context = None
                if ((attempt == 1 or deferred) and not self._saved_context
                        and self.args.provider in ("dsh", "mcode")):
                    await self._warm_replacement(adapter)
                # Keep listening for /quit while the original game is alive.
                await asyncio.sleep(min(2, .25 * 2 ** min(attempt - 1, 3)))

    async def run(self, role, call, adapter):
        if call is None:
            worker = asyncio.create_task(self._bound_sessions(role, adapter))
        else:
            self._new_host(role, call, adapter)
            worker = asyncio.create_task(self._serve())
        worker.add_done_callback(lambda _: self.quit.set())
        try:
            await self.quit.wait()
        finally:
            self.quit.set()
            self.interrupt()
            if self.speech:
                self.speech.stop()
            if not worker.done():
                worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            if self._prewarm:
                self._prewarm.cancel()
                await asyncio.gather(self._prewarm, return_exceptions=True)
            if self.host:
                await self.host.close()
        if not worker.cancelled():
            worker.result()

    def sync_epoch(self):
        if self.host.epoch != self.epoch:
            self.epoch = self.host.epoch
            self.interrupt()
            if self.speech:
                self.speech.reset()
            if self.replies:
                self.replies.set_epoch(self.epoch)
        self.options.sync()

    async def steps(self):
        while not self.quit.is_set():
            await self.host.step()
            self.sync_epoch()
            self.receipts(self.audio.advance())


class _TestSink:
    """Consume the same final as the live path without retaining or executing it."""
    epoch = 0

    def feed(self, message, **kwargs):
        wire.validate(message)
        return True

    def discard_speech(self):
        pass


async def main(args):
    if args.list_devices:
        from voice.capture import devices
        print(json.dumps(devices(), ensure_ascii=False))
        return 0
    if args.list_voices or args.list_outputs:
        from voice.render import voices, output_devices
        print(json.dumps(await (voices() if args.list_voices else output_devices()), ensure_ascii=False))
        return 0
    from voice import FakeAudio
    sid = uuid4().hex
    cli = Console(args, sid, FakeAudio(sid))
    adapter = None
    try:
        if args.player_subtitles or args.ptt_diagnostics:
            from voice.player import PlayerDisplay
            # Only show raw text in a real local terminal or the dedicated window.
            # A redirected stderr may be a persistent log or another process.
            def display(line):
                if not args.json and sys.stderr.isatty():
                    cli.err.send(line, diagnostic=True)
            cli.player = PlayerDisplay(args.player_subtitles, args.ptt_diagnostics, display)
        if not args.ptt_test:
            role = cli.options.role(args.mode, args.goal)
        if args.tts != "off" or args.subtitles or args.conversation:
            from voice.presentation import Replies
            cli.replies = Replies(sid, args, cli.out.send, cli.report)
            cli.options.voice()
        if args.listen:
            from voice.live import Settings, Speech
            cfg = cli.options.audio_settings(Settings.read(args.voice_config).select_engine(args.asr))
            cli.speech = Speech(cli, cfg, args.listen, args.replay_wav)
            try:
                if not args.json and cfg.engine == "sensevoice":
                    cli.err.send("加载本机 SenseVoice 中文识别器…")
                await cli.speech.load()
            except (ValueError, ImportError, OSError, RuntimeError, TimeoutError):
                cli.report("audio", dict(state="load_failed", engine=cfg.engine))
                await cli.speech.close()
                cli.speech = None
                if args.ptt_test:
                    return 2
        if args.ptt_test:
            await cli.test_input()
            return 0
        adapter = cli.options.connect(command)
        if adapter is not None and adapter is not cli.options.peer:
            warmup = getattr(adapter, "warmup", None)
            if warmup:
                start = wire.now_ms()
                try:
                    await asyncio.wait_for(warmup(), 20)
                except (TimeoutError, ValueError, OSError):
                    cli.report("provider_error", dict(stage="warmup"))
                else:
                    cli.report("warm", dict(elapsed_ms=wire.now_ms()-start))
        if args.role_test:
            from agent.voice_practice import Practice
            await cli.run(role, Practice(role.slots[0]), adapter)
        elif args.game_bound:
            await cli.run(role, None, adapter)
        else:
            async with Session() as call:
                await cli.run(role, call, adapter)
        cli.report("stop", "local")
    except (Stopped, SessionLost) as exc:
        cli.report("stop", str(exc))
        if args.game_bound and str(exc) != "paused":
            from tools.voice_game import session_exit
            return session_exit(str(exc))
        return 0 if str(exc) == "paused" else 1
    finally:
        try:
            try:
                if cli.speech:
                    await cli.speech.close()
            finally:
                try:
                    if cli.replies:
                        await cli.replies.close()
                finally:
                    try:
                        if adapter:
                            await adapter.aclose()
                    finally:
                        if cli.options.panel:
                            await cli.options.panel.aclose()
        finally:
            if cli.journal:
                cli.journal.close()
            if cli.player:
                cli.player.close()
            cli.out.finish()
            cli.err.finish()
    return 0


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        sys.exit(asyncio.run(main(arguments())))
    except KeyboardInterrupt:
        sys.exit(0)
    except (ValueError, OSError, TimeoutError, RecursionError) as exc:
        print("Voice configuration or connection error", type(exc).__name__, file=sys.stderr)
        sys.exit(2)
