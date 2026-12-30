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
from agent.role import Role
from agent.stdio import Session, SessionLost
import voice_contract as wire


def arguments():
    p = argparse.ArgumentParser(description="ER Echo Voice V2 | opt-in local speech and captions",
                                allow_abbrev=False)
    p.add_argument("--slots", type=parse_slots, help="2, 2,3 or all")
    p.add_argument("--mode", choices="ABC")
    p.add_argument("--goal", choices=["protect"])
    p.add_argument("--persona", default=Role.persona)
    p.add_argument("--provider", choices=["dsh", "mcode", "stdio", "local"])
    p.add_argument("--model", help="provider model if supported")
    p.add_argument("--command", type=Path, help="trusted UTF-8 JSON argv file for this provider")
    p.add_argument("--timing", action="store_true", help="local timing diagnostics")
    p.add_argument("--json", action="store_true", help="NDJSON events on stderr, dialogue on stdout")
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
    p.add_argument("--listen", choices=("ptt", "wake", "open"), help="enable local speech input")
    p.add_argument("--context", choices=("on", "off"), default="on",
                   help="resolve references locally in this session (default on)")
    p.add_argument("--voice-config", type=Path, help="UTF-8 JSON audio settings")
    p.add_argument("--replay-wav", type=Path, action="append", help="replace microphone with local WAV for /replay N")
    p.add_argument("--share-transcript", action="store_true",
                   help="allow accepted speech to be sent to a trusted stdio role or push-to-talk DSH")
    args = p.parse_args()
    if args.list_devices or args.list_voices or args.list_outputs:
        return args
    if not (0 <= args.volume <= 100 and -10 <= args.rate <= 10
            and (args.output_device is None or 0 <= args.output_device < 0xffffffff)
            and (args.voice is None or wire.printable(args.voice, 128))):
        p.error("invalid voice, volume (0..100), rate (-10..10) or output device")
    if args.mode is None or args.slots is None or args.provider is None:
        p.error("--mode, --slots and --provider are required")
    if not args.listen and (args.voice_config or args.replay_wav or args.share_transcript):
        p.error("audio options require --listen")
    if args.share_transcript and not (args.provider == "stdio" or
                                      args.provider == "dsh" and args.listen == "ptt"):
        p.error("speech sharing requires a trusted stdio provider or push-to-talk DSH")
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
    def __init__(self, adapter, emit):
        self.adapter, self.emit = adapter, emit

    async def __call__(self, request):
        wire.validate(request)
        start = wire.now_ms()
        info = dict(turn=request["turn"], epoch=request["epoch"], source=request["source"])
        self.emit("thinking", info)
        status = "failed"
        try:
            if self.adapter is None:
                self.emit("local_only", None)
                reply = wire.respond(request, {})
            else:
                reply = await self.adapter(request)
            wire.accept(request, reply)
            status = "returned"
            return reply
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except (ValueError, TimeoutError, OSError) as exc:
            self.emit("provider_error", dict(info, error=type(exc).__name__))
            raise
        finally:
            stats = getattr(self.adapter, "last_stats", {})
            counts = {key: stats[key] for key in ("ready_ms", "first_text_ms", "intent_ms",
                      "inputTokens", "outputTokens", "totalTokens", "cachedReadTokens",
                      "context_used", "tool_calls", "denied", "speech_filtered")
                      if wire.integer(stats.get(key))}
            self.emit("provider_time", dict(info, status=status, elapsed_ms=wire.now_ms()-start, **counts))


class Console:
    def __init__(self, args, sid, audio):
        self.args, self.sid, self.audio = args, sid, audio
        self.out, self.err = Output(sys.stdout), Output(sys.stderr)
        self.input_turn = self.output_turn = self.epoch = 0
        self.playing = None
        self.host = None
        self.speech = None
        self.replies = None
        self.quit = asyncio.Event()

    def report(self, kind, data):
        if self.args.json:
            self.err.send(json.dumps(dict(kind=kind, at_ms=wire.now_ms(), data=data),
                                     ensure_ascii=False, allow_nan=False), diagnostic=kind == "timing")
        elif kind == "ready":
            self.err.send("文字指挥已就绪。输入 /status 查状态，/pause 暂停并退出。")
            if self.replies:
                self.err.send("已启用回应。/skip 跳过当前回复，/quiet 静音，/speak 恢复已启用的播音。")
        elif kind == "played" and data["status"] == "failed":
            self.err.send("播音失败，本次回复改用文字。")
        elif kind == "caption" and data["state"] == "failed":
            self.err.send("字幕浮窗不可用，仍可查看控制台。")
        elif kind == "playback" and (self.args.timing or data["state"] == "playing"):
            self.err.send(kind + " " + json.dumps(data), diagnostic=True)
        elif kind == "audio":
            from voice.live import audio_notice
            message = audio_notice(data)
            if message:
                self.err.send(message)
            if self.args.timing and "asr_ms" in data:
                self.err.send("audio " + json.dumps(data), diagnostic=True)
        elif kind == "clarify" and not self.replies:
            from agent.voice_host import clarify_text
            self.err.send(clarify_text(data))
        elif kind == "receipt":
            for item in data["outcomes"]:
                self.err.send(f'[{item["target"]["slot"]}] {item["state"]} · {item["code"]}')
        elif kind in ("stop", "error", "unbound", "discard", "rejected", "status", "voice_decision"):
            self.err.send(kind + " " + json.dumps(data, ensure_ascii=False))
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
        if kind == "interrupt":
            self.interrupt()
        elif kind in ("say", "feedback"):
            from harness.speech import speakable
            if self.quit.is_set():
                return
            data = speakable(data)
            if data is None:
                self.report("discard", "unsafe_speech")
                return
            if self.replies:
                self.replies.say(data, self.host.epoch)
                return
            self.interrupt()
            self.output_turn += 1
            message = wire.event("play", self.sid, self.output_turn, self.host.epoch,
                                 text=data, part=1)
            self.out.send(data)
            self.playing = wire.identity(message)
            self.receipts(self.audio.receive(message))
        elif kind in ("voice_decision", "thinking", "provider_error", "local_only", "receipt",
                      "submit", "unbound", "error", "discard", "provider_time", "timing", "clarify"):
            self.report(kind, data)

    def input(self, line):
        if self.quit.is_set():
            return
        if line is None or line.strip() in ("/pause", "/quit"):
            self.interrupt()
            self.quit.set()
            return
        if line.strip() == "/status":
            self.report("status", dict(self.host._summary(), context=self.args.context,
                                       output=self.replies.describe() if self.replies else "off",
                                       audio=self.speech.describe() if self.speech else "off"))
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

    async def run(self, role, call, adapter):
        from agent.voice_host import VoiceHost
        self.host = VoiceHost(role, call, Decisions(adapter, self.emit), self.emit,
                              sid=self.sid, timing=self.args.timing, local_commands=True,
                              spoken_feedback=bool(self.replies), coalesce_feedback=bool(self.replies),
                              allow_speech_provider=self.args.share_transcript,
                              context_enabled=self.args.context == "on")
        worker = None
        try:
            await self.host.start()
            self.epoch = self.host.epoch
            if self.replies:
                self.replies.set_epoch(self.epoch)
            if self.speech:
                self.speech.start()
            self.report("ready", dict(provider=self.args.provider, mode=role.mode,
                                      slots=role.slots, epoch=self.epoch, context=self.args.context))
            loop = asyncio.get_running_loop()
            threading.Thread(target=read_input, args=(loop, self.input), daemon=True).start()
            worker = asyncio.create_task(self.steps())
            worker.add_done_callback(lambda _: self.quit.set())
            await self.quit.wait()
        finally:
            self.quit.set()
            self.interrupt()
            if self.speech:
                self.speech.stop()
            if worker:
                if not worker.done():
                    worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            await self.host.close()
        if not worker.cancelled():
            worker.result()

    async def steps(self):
        while not self.quit.is_set():
            await self.host.step()
            if self.host.epoch != self.epoch:
                self.interrupt()
                if self.speech:
                    self.speech.reset()
                self.epoch = self.host.epoch
                if self.replies:
                    self.replies.set_epoch(self.epoch)
            self.receipts(self.audio.advance())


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
    role = Role(args.slots, args.mode, args.goal, args.persona)
    sid = uuid4().hex
    cli = Console(args, sid, FakeAudio(sid))
    adapter = None
    try:
        if args.tts != "off" or args.subtitles:
            from voice.presentation import Replies
            cli.replies = Replies(sid, args, cli.out.send, cli.report)
        if args.listen:
            from voice.live import Settings, Speech
            cli.speech = Speech(cli, Settings.read(args.voice_config), args.listen, args.replay_wav)
            try:
                await cli.speech.load()
            except (ValueError, ImportError, OSError, RuntimeError, TimeoutError):
                cli.report("audio", dict(state="load_failed"))
                await cli.speech.close()
                cli.speech = None
        if args.provider != "local":
            from harness import create_provider
            adapter = create_provider(args.provider, argv=command(args.command), model=args.model)
            warmup = getattr(adapter, "warmup", None)
            if warmup:
                start = wire.now_ms()
                try:
                    await asyncio.wait_for(warmup(), 20)
                except (TimeoutError, ValueError, OSError):
                    cli.report("provider_error", dict(stage="warmup"))
                else:
                    cli.report("warm", dict(elapsed_ms=wire.now_ms()-start))
        async with Session() as call:
            await cli.run(role, call, adapter)
        cli.report("stop", "local")
    except (Stopped, SessionLost) as exc:
        cli.report("stop", str(exc))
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
                    if adapter:
                        await adapter.aclose()
        finally:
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
