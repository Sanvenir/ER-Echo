"""Local speech input. Only the console's asyncio loop touches the role host."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
import json
from pathlib import Path
import re
import unicodedata
import wave

import voice_contract as wire


@dataclass(frozen=True)
class Settings:
    engine: str = "sapi"
    model: str | None = None
    device: int | None = None
    key: str = "F3"
    mute_key: str = "F2"
    name: str = "小月"
    followup_ms: int = 3000
    threshold: int = 400
    silence_ms: int = 260
    min_confidence: float = .75
    allow_unscored: bool = False

    @classmethod
    def read(cls, path):
        from .capture import validate_key
        opts = {}
        if path:
            if path.stat().st_size > 16384:
                raise ValueError("voice config too large")
            opts = json.loads(path.read_text("utf-8-sig"), object_pairs_hook=wire._unique)
        if not isinstance(opts, dict) or opts.keys() - cls.__dataclass_fields__.keys():
            raise ValueError("unknown audio option")
        cfg = cls(**opts)
        if (cfg.engine not in ("sapi", "sensevoice", "paraformer")
                or not isinstance(cfg.name, str) or not re.fullmatch(r"[\u3400-\u9fffA-Za-z]{2,16}", cfg.name)
                or _ADDRESS.match(cfg.name) or _RESERVED.search(cfg.name)
                or not wire.integer(cfg.followup_ms, 0, 6000)
                or not wire.integer(cfg.threshold, 1, 32767)
                or not wire.integer(cfg.silence_ms, 120, 1000) or cfg.silence_ms % 20
                or type(cfg.min_confidence) not in (int, float) or not .5 <= cfg.min_confidence <= 1
                or type(cfg.allow_unscored) is not bool
                or cfg.device is not None and not wire.integer(cfg.device, 0, 65535)
                or cfg.model is not None and not (wire.printable(cfg.model, 1024) and Path(cfg.model).is_absolute())
                or (cfg.model is None) != (cfg.engine == "sapi")
                or not isinstance(cfg.key, str) or not isinstance(cfg.mute_key, str)
                or validate_key(cfg.key) == validate_key(cfg.mute_key)):
            raise ValueError("invalid audio options")
        return cfg


def audio_notice(data):
    state = data["state"]
    if state == "low_confidence" and data.get("context"):
        # The host owns the single clarification. Unaddressed speech stays quiet.
        return None
    if state == "configured":
        shared = "允许将通过筛选的文字交给外部角色" if data["shared"] else "语音指令仅本地处理"
        return f'{data["listen"]} · {data["engine"]} · {shared}'
    return {
        "load_failed": "识别引擎加载失败，设备未打开。请核对中文语音或模型目录。文字指挥仍可用。",
        "opening": "正在开启麦克风…",
        "recording": "● 麦克风已开启。输入 /mute 静音，/pause 关闭会话。",
        "muted": "麦克风已静音。输入 /unmute 恢复。",
        "offline": "麦克风不可用。检查设备后输入 /resume，或 /device 编号。",
        "key_unavailable": "无法读取静音键，已静音。",
        "replay_ready": "仅播放测试输入。输入 /replay 序号发送 WAV，未开启麦克风。",
        "speech": "正在听…",
        "awake": "在听，请继续。",
        "low_confidence": "没听清，请再说一次。",
        "unscored": "当前引擎没有置信度，未执行。请检查语音设置。",
        "stale": "这句话已超时，请重说。",
        "busy": "识别器忙，这句话未执行。",
        "unavailable": "回放不可用。",
        "bad_wave": "音频文件无效，请提供 16 kHz、16 位、单声道的 PCM WAV。",
        "recognizer_error": "本地识别失败，仍可输入文字。",
    }.get(state)


_ADDRESS = re.compile(r"^(?:第?(?:10|[一二三四五六七八九十1-9])(?:号|[和与、,])|全体|全部|全队|大家|所有人|你们)")
_RESERVED = re.compile(r"不|别|没|莫|勿|如果|假如|假设|要是|说|喊|叫|命令|取消|不要|回来|停下|打这个|保护我|奶我")
_MARK = " ，。！、,.!：:"


class Gate:
    """A wake window is based on speech onset, with no extension from background speech."""
    def __init__(self, mode, config):
        self.mode, self.config = mode, config
        self.until = 0

    def select(self, raw, confidence, started_ms, now_ms):
        if not wire.printable(raw, 512):
            return None, "unrecognized"
        if confidence is None and not self.config.allow_unscored:
            return None, "unscored"
        if confidence is not None and (type(confidence) not in (int, float)
                                       or not self.config.min_confidence <= confidence <= 1):
            return None, "low_confidence"
        return self.address(raw, started_ms, now_ms, activate=True)

    def address(self, raw, started_ms, now_ms, *, activate=False):
        """Apply the same addressee rules to a hypothesis, never waking on an alternate."""
        text = unicodedata.normalize("NFKC", raw).strip(_MARK)
        text = re.sub(r"(?<=[\u3400-\u9fff0-9]) +(?=[\u3400-\u9fff0-9])", "", text)
        name = self.config.name
        named = text[:len(name)].casefold() == name.casefold()
        if named:
            text = text[len(name):].lstrip(_MARK)
        if not named and self.mode == "wake" and started_ms >= self.until:
            return None, "not_awake"
        if not named and self.mode == "open" and not _ADDRESS.match(text):
            return None, "not_addressed"
        if activate and named and self.mode == "wake":
            self.until = now_ms + self.config.followup_ms
            if not text:
                return None, "awake"
        if not wire.printable(text, 512) or text.startswith("/"):
            return None, "unrecognized"
        return text, "accepted"

    def hypotheses(self, rows, started_ms, now_ms):
        """No second recognition pass. A rejected top result can never become an order."""
        if not rows:
            return None, "unrecognized", ()
        raw, score = rows[0]
        text, reason = self.select(raw, score, started_ms, now_ms)
        if reason == "low_confidence":
            text, _ = self.address(raw, started_ms, now_ms)
        if not text or (len(rows) == 1 and reason == "accepted"):
            return text, reason, ()
        candidates = [(text, score)]
        seen = {text}
        for alt, value in rows[1:5]:
            if not wire.printable(alt, 512):
                continue
            routed, _ = self.address(alt, started_ms, now_ms)
            # Keep conflicting evidence even if that alternate wouldn't wake us.
            phrase = routed or alt
            if phrase not in seen:
                candidates.append((phrase, value))
                seen.add(phrase)
        return text, reason, tuple(candidates)


def read_wave(path):
    """Bounded mono PCM replay for opt-in integration tests. No device involved."""
    try:
        with wave.open(str(path), "rb") as f:
            if ((f.getframerate(), f.getsampwidth(), f.getnchannels()) != (16000, 2, 1)
                    or not 1 <= f.getnframes() <= 16000 * 8):
                raise ValueError("expected mono 16 kHz 16 bit WAV, at most eight seconds")
            pcm = f.readframes(f.getnframes())
            if len(pcm) != 2 * f.getnframes():
                raise ValueError("truncated WAV")
            return pcm
    except (wave.Error, EOFError) as exc:
        raise ValueError("invalid WAV") from exc


class Speech:
    def __init__(self, console, cfg, mode, waves=()):
        self.console, self.cfg, self.mode = console, cfg, mode
        self.waves = waves
        self.gate = Gate(mode, cfg)
        self.context = getattr(console.args, "context", "off") == "on"
        self.replies = getattr(console, "replies", None)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="echo-asr")
        self.backend = self.mic = self.pending = self.playback = self.keys = None
        self.turn = None
        self.muted = self.closed = False
        self.key_fault = False
        self.status = "loading"
        self.generation = 0
        self.revision = 0

    def report(self, state, **data):
        self.console.report("audio", dict(state=state, **data))

    def describe(self):
        return dict(listen=self.mode, engine=self.cfg.engine, state=self.status,
                    device=self.mic.device if self.mic else None, replay=bool(self.waves),
                    shared=self.console.args.share_transcript)

    async def load(self):
        from . import asr
        self.loop = asyncio.get_running_loop()
        loader = partial(asr.load, self.cfg.engine, self.cfg.model, hotwords=(self.cfg.name,),
                         context_enabled=self.context, feedback=bool(self.replies))
        self.backend = await self.loop.run_in_executor(self.pool, loader)

    def start(self):
        from .capture import Capture
        self.report("configured", listen=self.mode, engine=self.cfg.engine,
                    shared=self.console.args.share_transcript)
        if self.waves:
            self.status = "replay_ready"
            self.report(self.status, files=len(self.waves))
            return
        self.mic = Capture(self.mode, self._post, device=self.cfg.device, key=self.cfg.key,
                           threshold=self.cfg.threshold, silence_ms=self.cfg.silence_ms,
                           frame_filter=self.replies.filter_frame if self.replies else None)
        self.mic.start()
        self.keys = self.loop.create_task(self._watch_key())

    async def _watch_key(self):
        from .capture import pressed
        last = True
        while not self.closed:
            try:
                down = pressed(self.cfg.mute_key)
                self.key_fault = False
                if down and not last:
                    self.mute(not self.muted)
                last = down
            except (OSError, ValueError):
                last = True
                if not self.key_fault:
                    self.key_fault = True
                    self.mute(True)
                    self.report("key_unavailable")
            await asyncio.sleep(.3 if self.key_fault else .03)

    def _post(self, generation, kind, data, at_ms):
        if not self.closed:
            try:
                self.loop.call_soon_threadsafe(self._deliver, self.revision, generation, kind, data, at_ms)
            except RuntimeError:
                pass

    def _deliver(self, revision, generation, kind, data, at_ms):
        if kind in ("start", "end", "abort") and revision != self.revision:
            return
        self.capture(generation, kind, data, at_ms)

    def capture(self, generation, kind, data, at_ms):
        if self.closed or (self.mic and generation != self.mic.generation):
            return
        if kind not in ("start", "end", "abort"):
            if generation != self.generation or kind in ("muted", "offline", "closed"):
                self.reset(invalidate_queue=False)  # device generation already separates these events
            self.generation, self.status = generation, kind
            self.report(kind)
            return
        if self.muted or self.console.quit.is_set() or generation != self.generation:
            return
        if kind == "abort":
            self.abort()
            self.report("aborted")
        elif kind == "start":
            self.abort()
            if not 0 <= wire.now_ms() - at_ms <= 250:
                self.report("stale")
                return
            c = self.console
            if self.replies:
                # Stop audible output at onset, before decoding or wake checks.
                # The role still needs a valid final to issue any game command.
                c.barge_in(at_ms)
            c.input_turn += 1
            token = (c.input_turn, c.host.epoch, at_ms, generation)
            msg = wire.event("start", c.sid, *token[:2], source=self.mode, at_ms=at_ms)
            if c.host.feed(msg):
                self.turn = token
                if self.mode == "ptt" and not self.replies:
                    c.interrupt()
                self.report("speech", turn=token[0])
            else:
                self.report("inactive")
        elif self.turn:
            if self.pending and not self.pending.done():
                self.abort()
                self.report("busy")
                return
            self.pending = self.loop.create_task(self._finish(self.turn, data, at_ms))

    def abort(self):
        if self.turn:
            token, self.turn = self.turn, None
            self.console.host.feed(wire.event("abort", self.console.sid, *token[:2]))

    def reset(self, *, invalidate_queue=True, replacing_with_text=False):
        if invalidate_queue:
            self.revision += 1
        self.abort()
        self.gate.until = 0
        # A text start immediately preempts live ASR in the same turn loop.
        # Retain verified assignments so a typed follow-up can refer to speech.
        if not replacing_with_text:
            self.console.host.discard_speech()
            if self.replies:
                self.console.barge_in()
        if self.playback and not self.playback.done():
            self.playback.cancel()

    def mute(self, state):
        if not state and self.key_fault:
            self.report("key_unavailable")
            return
        self.muted = state
        self.reset()
        if self.mic:
            self.mic.set_muted(state)
        else:
            self.status = "muted" if state else "replay_ready"
            self.report(self.status)

    def _valid(self, token):
        return (not self.closed and not self.muted and self.turn == token
                and not self.console.quit.is_set() and self.console.host.epoch == token[1]
                and (self.mic is None or self.mic.generation == token[3]))

    async def _finish(self, token, pcm, end_ms):
        c = self.console
        if not self._valid(token):
            return
        try:
            if self.context:
                rows = await self.loop.run_in_executor(self.pool, self.backend.recognize_candidates, pcm)
            else:
                raw, confidence = await self.loop.run_in_executor(self.pool, self.backend.recognize, pcm)
        except Exception:
            # Backend errors cannot upload audio, reinterpret incomplete text or stop text input.
            if self.turn == token:
                self.abort()
                self.report("recognizer_error")
            return
        if not self._valid(token):
            return
        now = wire.now_ms()
        if not 0 <= now - end_ms < 1800:
            self.abort()
            self.report("stale")
            return
        if self.replies:
            # A lower-ranked echo candidate must never veto a distinct primary
            # instruction. Only the primary can pass the normal command gate.
            primary = (rows[0][0] if rows else None) if self.context else raw
            if primary and self.replies.is_echo(primary, token[2]):
                self.abort()
                self.report("echo", turn=token[0])
                return
        if self.context:
            text, reason, candidates = self.gate.hypotheses(rows, token[2], now)
        else:
            text, reason = self.gate.select(raw, confidence, token[2], now)
            candidates = ()
        uncertain = reason == "low_confidence"
        if text is None:
            self.abort()
        else:
            message = wire.event("final", c.sid, *token[:2], text=text, at_ms=now)
            accepted = (c.host.feed(message, alternatives=candidates, uncertain=uncertain)
                        if candidates else c.host.feed(message))
            if accepted:
                self.turn = None
                if not uncertain:
                    c.interrupt()
                    c.report("input", dict(turn=token[0], source=self.mode))
            else:
                self.abort()
                reason = "inactive"
        self.report(reason, turn=token[0], asr_ms=now-end_ms, speech_ms=end_ms-token[2],
                    context=self.context)

    def control(self, line):
        if line in ("/mute", "/unmute"):
            self.mute(line == "/mute")
        elif self.mic and line == "/resume":
            self.reset()
            self.mic.resume()
        elif self.mic and re.fullmatch(r"/device (?:default|[0-9]{1,5})", line):
            self.reset()
            self.mic.switch(None if line.endswith("default") else int(line.split()[1]))
        elif self.waves and re.fullmatch(r"/replay(?: [1-9][0-9]{0,2})?", line):
            index = int(line.split()[1]) - 1 if " " in line else 0
            if self.muted or index >= len(self.waves) or self.playback and not self.playback.done():
                self.report("unavailable")
            else:
                self.playback = self.loop.create_task(self._replay(self.waves[index]))
        else:
            return False
        return True

    async def _replay(self, path):
        from .capture import Segmenter, FRAME_BYTES, FRAME_MS
        try:
            pcm = await asyncio.to_thread(read_wave, path)
            detector = Segmenter(self.mode, threshold=self.cfg.threshold, silence_ms=self.cfg.silence_ms)
            block = bytes(FRAME_BYTES)
            pad = (self.cfg.silence_ms // FRAME_MS + 4) * FRAME_BYTES
            start = self.loop.time()
            for off in range(-pad, len(pcm) + pad, FRAME_BYTES):
                due = start + ((off + pad) // FRAME_BYTES) * FRAME_MS / 1000
                await asyncio.sleep(max(0, due - self.loop.time()))
                if self.loop.time() - due > .2:
                    self.abort()
                    self.report("stale")
                    return
                held = 0 <= off < len(pcm)
                frame = pcm[off:off + FRAME_BYTES].ljust(FRAME_BYTES, b"\0") if held else block
                if self.replies and (held or self.mode != "ptt"):
                    frame = self.replies.filter_frame(frame, wire.now_ms())
                for kind, chunk in detector.feed(frame, pressed=held):
                    self.capture(self.generation, kind, chunk, wire.now_ms())
            self.report("replayed")
        except (OSError, ValueError):
            self.abort()
            self.report("bad_wave")

    def stop(self):
        if self.closed:
            return
        self.closed = True
        if self.console.host:
            self.reset()
        if self.keys:
            self.keys.cancel()
        if self.mic:
            self.mic.close()
        if self.pending:
            self.pending.cancel()

    async def close(self):
        self.stop()
        await asyncio.gather(*(t for t in (self.keys, self.playback, self.pending) if t),
                             return_exceptions=True)
        try:
            if self.mic:
                await asyncio.to_thread(self.mic.wait_closed, 2.0)
            if self.backend:
                await self.loop.run_in_executor(self.pool, self.backend.close)
        finally:
            self.pool.shutdown(wait=False, cancel_futures=True)
