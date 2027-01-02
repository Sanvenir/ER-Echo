"""Local speech input. Only the console's asyncio loop touches the role host."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from functools import partial
import json
from pathlib import Path
import re
import unicodedata
import wave

import voice_contract as wire
from tools.voice_name import ADDRESS as _ADDRESS, RESERVED as _RESERVED, validate_name


@dataclass(frozen=True)
class Settings:
    engine: str = "sapi"
    model: str | None = None
    device: int | None = None
    key: str = "F3"
    mute_key: str = "F2"
    name: str = "小月"
    # None selects the engine default. An explicit zero disables follow-ups.
    followup_ms: int | None = None
    threshold: int = 400
    silence_ms: int | None = None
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
        validate_name(cfg.name)
        if (cfg.engine not in ("sapi", "sensevoice", "paraformer")
                or "followup_ms" in opts and not wire.integer(cfg.followup_ms, 0, 60000)
                or not wire.integer(cfg.threshold, 1, 32767)
                or "silence_ms" in opts and (not wire.integer(cfg.silence_ms, 120, 1000) or cfg.silence_ms % 20)
                or type(cfg.min_confidence) not in (int, float) or not .5 <= cfg.min_confidence <= 1
                or type(cfg.allow_unscored) is not bool
                or cfg.device is not None and not wire.integer(cfg.device, 0, 65535)
                or cfg.model is not None and not (wire.printable(cfg.model, 1024) and Path(cfg.model).is_absolute())
                or cfg.engine == "sapi" and cfg.model is not None
                or cfg.engine == "paraformer" and cfg.model is None
                or not isinstance(cfg.key, str) or not isinstance(cfg.mute_key, str)
                or validate_key(cfg.key) == validate_key(cfg.mute_key)):
            raise ValueError("invalid audio options")
        return cfg

    def select_engine(self, engine):
        if engine is None or engine == self.engine:
            return self
        if engine not in ("sensevoice", "sapi"):
            raise ValueError("unknown recognizer")
        # An explicit override must not reuse another recognizer's files or permissions.
        return replace(self, engine=engine, model=None, allow_unscored=False)


def audio_notice(data):
    state = data["state"]
    if state == "low_confidence" and data.get("context"):
        # The host owns the single clarification. Unaddressed speech stays quiet.
        return None
    if state == "quality":
        return (f'收音 #{data["turn"]} · 过门限 {data.get("active_ms", 0)} ms'
                f' · 底噪 {data.get("floor_rms", 0)} · 门限 {data.get("threshold", 0)}'
                f' · 峰值 {data.get("peak_rms", 0)} · 播报重叠 {data.get("tts_ms", 0)} ms'
                f' · 回声匹配 {data.get("echo_frames", 0)} 帧')
    if state == "configured":
        if data.get("test"):
            return (f'仅测试 · {data["engine"]} · 按住 {data["key"]} 说话，松开后看识别结果。'
                    '不连接游戏、不发指令。输入 /status 查设备，/quit 退出。')
        shared = "允许将通过筛选的文字交给外部角色" if data["shared"] else "语音指令仅本地处理"
        notice = f'{data["listen"]} · {data["engine"]} · {shared}'
        if data["listen"] in _CONTINUOUS:
            notice += f' · 持续拾音，按住 {data["key"]} 可临时切换为按键说话。'
        return notice
    if state == "load_failed" and data.get("engine") == "sensevoice":
        return "SenseVoice 加载失败。请检查完整解压的语音组件和 64 位 Python 3.11，或改用 --asr sapi。未开启麦克风。"
    return {
        "load_failed": "识别引擎加载失败，设备未打开。请核对中文语音或模型目录。文字指挥仍可用。",
        "opening": "正在开启麦克风…",
        "text": "已关闭拾音，当前只接收文字。",
        "switching": "正在切换语音输入，文字指挥仍可用。",
        "recording": "● 麦克风已开启。输入 /mute 静音，/pause 关闭会话。",
        "muted": "麦克风已静音。输入 /unmute 恢复。",
        "offline": "麦克风不可用。检查设备后输入 /resume，或 /device 编号。",
        "key_unavailable": "无法读取静音键，已静音。",
        "replay_ready": "仅播放测试输入。输入 /replay 序号发送 WAV，未开启麦克风。",
        "speech": "正在听…",
        "stats_on": "自由对话收音统计已开启。本次只记录分段数值，不记录声音或原话。输入 /audio-stats off 关闭。",
        "stats_off": "自由对话收音统计已关闭。",
        "awake": "在听，请继续。",
        "low_confidence": "没听清，请再说一次。",
        "unscored": "当前引擎没有置信度，未执行。请检查语音设置。",
        "unclear_name": "没听清角色称呼。这句没有转交，请直接说号位和动作。",
        "stale": "这句话已超时，请重说。",
        "busy": "识别器忙，这句话未执行。",
        "unavailable": "回放不可用。",
        "bad_wave": "音频文件无效，请提供 16 kHz、16 位、单声道的 PCM WAV。",
        "recognizer_error": "本地识别失败，仍可输入文字。",
        "restarting": "正在重新加载本地识别器。本句已丢弃。",
        "recovered": "识别器已恢复，请重新按键说话。",
    }.get(state)


_CONTINUOUS = ("wake", "open", "free")
_CAPTURE_EVENTS = ("start", "end", "abort", "noise", "quality", "ptt", "ptt_down", "ptt_start")
_FILLER = re.compile(r"[啊呀呃额嗯唔哦噢哎诶哈哼哇哟嘿欸\W_]+")
_MARK = " ，。！、,.!：:"
_AFTER_NAME = re.compile(
    r"(?:第?(?:10|[一二三四五六七八九十1-9])号[，,]?)?你?再?"
    r"(?:跟着我|跟我走|回来|停下|奶我|打这个|招手|(?:去|到|往|向|站在|绕到|在)(?:我的?)?[左右前后又])")


def directed(raw, name):
    """Same leading address and punctuation rules for typed and spoken turns."""
    text = unicodedata.normalize("NFKC", raw).strip(_MARK)
    text = re.sub(r"(?<=[\u3400-\u9fff0-9]) +(?=[\u3400-\u9fff0-9])", "", text)
    named = bool(name) and text[:len(name)].casefold() == name.casefold()
    if named:
        text = text[len(name):].lstrip(_MARK)
    return text, named


class Gate:
    """Use speech onset for expiry and accepted primary utterances for renewal."""
    def __init__(self, mode, config, *, sensevoice_ptt=False, explicit_sensevoice=False):
        if mode not in (*_CONTINUOUS, "ptt", "text"):
            raise ValueError("invalid listening mode")
        self.mode, self.config = mode, config
        self.sensevoice = config.engine == "sensevoice" and (
            explicit_sensevoice or mode == "ptt" and sensevoice_ptt)
        self.sensevoice_ptt = self.sensevoice and mode == "ptt"
        self.followup_ms = config.followup_ms
        if self.followup_ms is None:
            self.followup_ms = 15000 if self.sensevoice else 3000
        self.until = 0

    def select(self, raw, confidence, started_ms, now_ms):
        if not wire.printable(raw, 512):
            return None, "unrecognized"
        if confidence is None and not (self.config.allow_unscored or self.sensevoice):
            return None, "unscored"
        if confidence is not None and (type(confidence) not in (int, float)
                                       or not self.config.min_confidence <= confidence <= 1):
            return None, "low_confidence"
        return self.address(raw, started_ms, now_ms, activate=True)

    def address(self, raw, started_ms, now_ms, *, activate=False):
        """Apply the same addressee rules to a hypothesis, never waking on an alternate."""
        if self.mode == "text":
            return None, "unavailable"
        text, named = directed(raw, self.config.name)
        if not named and self.mode == "wake" and (not self.followup_ms or started_ms >= self.until):
            return None, "not_awake"
        if not named and self.mode == "open" and not _ADDRESS.match(text):
            return None, "not_addressed"
        if self.sensevoice and not named and not _ADDRESS.match(text):
            # A one-character error in a short Chinese name must not promote
            # the remainder to a command, or send a misaddressed order to chat.
            name = self.config.name
            prefix = text[:len(name)]
            if (len(text) > len(name) and re.fullmatch(r"[\u3400-\u9fff]{2,4}", name)
                    and re.fullmatch(r"[\u3400-\u9fff]+", prefix) and not _RESERVED.search(prefix)
                    and sum(x != y for x, y in zip(name, prefix)) == 1
                    and _AFTER_NAME.match(text[len(name):].lstrip(_MARK))):
                return None, "unclear_name"
        if activate and named and self.mode == "wake" and not text.strip("？?… "):
            self.until = now_ms + self.followup_ms
            return None, "awake"
        if (not wire.printable(text, 512) or text.startswith("/")
                or self.mode in _CONTINUOUS and _FILLER.fullmatch(text)):
            return None, "unrecognized"
        if activate and self.mode == "wake":
            self.until = now_ms + self.followup_ms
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


@dataclass
class _Followup:
    """At most one automatic segment following a decode still in progress."""
    start_ms: int
    end_ms: int | None = None
    pcm: bytes = b""
    quality: dict | None = None


class Speech:
    def __init__(self, console, cfg, mode, waves=()):
        self.console, self.cfg, self.mode = console, cfg, mode
        self._check_mode(mode)
        self.waves = waves
        self.explicit_sensevoice = getattr(console.args, "asr", None) == "sensevoice"
        self.diagnostics = getattr(console.args, "ptt_diagnostics", False)
        self.audio_stats = False
        self.testing = getattr(console.args, "ptt_test", False)
        self.player = getattr(console, "player", None)
        self.gate = Gate(mode, cfg, explicit_sensevoice=self.explicit_sensevoice)
        self.context = getattr(console.args, "context", "off") == "on"
        self.replies = getattr(console, "replies", None)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="echo-asr")
        self.backend = self.mic = self.pending = self.playback = self.keys = None
        self.turn = self._followup = None
        self.muted = self.suspended = self.closed = False
        self.key_fault = False
        self.status = "loading"
        self.generation = 0
        self.revision = 0
        self._source = 0
        self._profile = self._loaded = 0
        self._transition = asyncio.Lock()
        self._switches = set()
        self._retried = False

    def report(self, state, **data):
        self.console.report("audio", dict(state=state, **data))

    def _check_mode(self, mode):
        args = self.console.args
        if mode not in (*_CONTINUOUS, "ptt", "text"):
            raise ValueError("invalid listening mode")
        if mode not in _CONTINUOUS:
            return
        shared = getattr(args, "share_transcript", False)
        provider = getattr(args, "provider", None)
        initial = getattr(args, "listen", None)
        if mode == "free" and not (shared and initial == "free"):
            raise ValueError("free dialogue requires explicit startup consent")
        if not shared:
            return
        if provider == "console" and not getattr(args, "command", None):
            return  # Built-in offline characters retain their wake/open controls.
        # External sessions may narrow but never expand their startup consent.
        if provider in ("stdio", "console", "dsh") and (initial == mode or initial == "free"):
            if provider == "dsh" and mode == "open":
                raise ValueError("DSH does not support addressed open sharing")
            return
        raise ValueError("continuous speech sharing requires explicit startup consent")

    @property
    def capture_mode(self):
        return "open" if self.mode == "free" else self.mode

    @property
    def silence_ms(self):
        # Leave room for a pause after a name or clause in hands-free speech.
        if self.cfg.silence_ms is not None:
            return self.cfg.silence_ms
        if self.mode == "free" and self.cfg.engine == "sensevoice":
            # Keep a natural mid-clause pause in one waveform. Never splice
            # two final transcripts or rebind the original target at the tail.
            return 800
        return 560 if self.mode in _CONTINUOUS and self.cfg.engine == "sensevoice" else 260

    def describe(self):
        return dict(listen=self.mode, engine=self.cfg.engine, state=self.status,
                    device=self.mic.device if self.mic else self.cfg.device, replay=bool(self.waves),
                    muted=self.muted, name=self.cfg.name,
                    awake=self.mode == "wake" and wire.now_ms() < self.gate.until,
                    shared=bool(self.mode != "text" and self.console.args.share_transcript))

    async def load(self):
        from . import asr
        self.loop = asyncio.get_running_loop()
        profile = self._profile
        model = self.cfg.model
        if self.cfg.engine == "sensevoice" and model is None:
            from .sensevoice import find_model
            model = find_model()
            if not model:
                raise OSError("local SenseVoice assets missing")
        loader = partial(asr.load, self.cfg.engine, model, hotwords=(self.cfg.name,),
                         context_enabled=self.context, feedback=bool(self.replies))
        self.backend = await self.loop.run_in_executor(self.pool, loader)
        self._loaded = profile

    def start(self):
        from .capture import Capture
        if self.closed or self.mode == "text":
            return
        self.report("configured", listen=self.mode, engine=self.cfg.engine,
                    key=self.cfg.key, device=self.cfg.device, threshold=self.cfg.threshold,
                    test=self.testing, unscored=self.gate.sensevoice or self.cfg.allow_unscored,
                    shared=self.console.args.share_transcript)
        if self.waves:
            self.status = "muted" if self.muted or self.suspended else "replay_ready"
            self.report(self.status, files=len(self.waves))
            return
        callback = partial(self._post, source=self._source)
        self.mic = Capture(self.capture_mode, callback, device=self.cfg.device, key=self.cfg.key,
                           hands_free=self.mode in _CONTINUOUS, free=self.mode == "free",
                           diagnostics=self.diagnostics,
                           fresh_start=bool(self._source),
                           threshold=self.cfg.threshold, silence_ms=self.silence_ms,
                           frame_filter=self.replies.filter_frame if self.replies else None)
        if self.muted or self.suspended:
            self.mic.set_muted(True)
        self.status = "muted" if self.muted or self.suspended else "opening"
        self.mic.start()
        self.keys = self.loop.create_task(self._watch_key())

    def switch(self, mode, *, name=None):
        """Close the old input gate immediately, then change devices off-loop.

        Each Capture starts numbering its own generations from one. A separate
        source token also fences callbacks already posted by a retired device.
        """
        if self.closed:
            raise ValueError("invalid listening mode")
        self._check_mode(mode)
        cfg = replace(self.cfg, name=self.cfg.name if name is None else validate_name(name),
                      device=self.mic.device if self.mic else self.cfg.device)
        self._source += 1
        if name is not None:
            self._profile += 1
        self.reset()
        self.audio_stats = False
        self.cfg, self.mode = cfg, mode
        self.gate = Gate(mode, cfg, explicit_sensevoice=self.explicit_sensevoice)
        self._retried = False
        self.status = "switching"
        if self.keys:
            self.keys.cancel()
        if self.mic:
            self.mic.close()
        if self.pending:
            self.pending.cancel()
        self.report("switching", listen=mode)
        task = self.loop.create_task(self._switch(self._source))
        self._switches.add(task)
        task.add_done_callback(self._switches.discard)
        return task

    async def _switch(self, source):
        def current():
            return not self.closed and source == self._source and not self.console.quit.is_set()

        async with self._transition:
            if not current():
                return False
            try:
                if self.mic:
                    if not await asyncio.to_thread(self.mic.wait_closed, 2.0):
                        raise OSError("old capture still active")
                    self.mic = None
                if not current():
                    return False
                if self.backend and (self.mode == "text" or self._loaded != self._profile):
                    old, self.backend = self.backend, None
                    await self.loop.run_in_executor(self.pool, old.close)
                if not current():
                    return False
                if self.mode == "text":
                    self.status = "text"
                    self.report(self.status)
                    return True
                if self.backend is None:
                    await self.load()
                if not current():
                    return False
                self.generation += 1
                self.start()
                return True
            except (OSError, ValueError, RuntimeError, ImportError):
                if current():
                    if self.mic:
                        self.mic.close()
                    self.mode = self.status = "text"
                    self.gate = Gate("text", self.cfg)
                    self.report("load_failed", engine=self.cfg.engine)
                return False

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

    def _post(self, generation, kind, data, at_ms, *, source=None):
        if not self.closed and (source is None or source == self._source):
            try:
                self.loop.call_soon_threadsafe(self._deliver, self.revision, generation, kind, data, at_ms,
                                               source)
            except RuntimeError:
                pass

    def _deliver(self, revision, generation, kind, data, at_ms, source=None):
        if (source is not None and source != self._source
                or kind in _CAPTURE_EVENTS and revision != self.revision):
            return
        self.capture(generation, kind, data, at_ms)

    def _quality(self, data, end_ms):
        if not self.audio_stats or not self.turn or self.turn[4].mode != "free":
            return
        values = {k: data[k] for k in ("active_ms", "periodic_ms", "floor_rms", "peak_rms", "threshold")
                  if wire.integer(data.get(k), 0, 65535)}
        start_ms = self.turn[2]
        if self.replies:
            values.update(self.replies.echo_stats(start_ms, end_ms))
        self.report("quality", turn=self.turn[0], speech_ms=max(0, end_ms - start_ms), **values)

    def capture(self, generation, kind, data, at_ms):
        if (self.closed or self.mode == "text" or self.status == "switching"
                or self.mic and generation != self.mic.generation):
            return
        if kind == "ptt":
            if (self.diagnostics and not self.muted
                    and generation == self.generation and not self.console.quit.is_set()):
                self.console.report("ptt", data)
            return
        if kind not in _CAPTURE_EVENTS:
            if generation != self.generation or kind in ("muted", "offline", "closed"):
                self.reset(invalidate_queue=False)  # device generation already separates these events
            self.generation, self.status = generation, kind
            self.report(kind, **({"device": self.mic.device} if self.mic and kind == "recording" else {}))
            return
        if self.muted or self.suspended or self.console.quit.is_set() or generation != self.generation:
            return
        busy = self.pending and not self.pending.done() and not self.pending.cancelling()
        if kind in ("ptt_down", "ptt_start"):
            # The capture thread has discarded its automatic pre-roll too.
            # A late result from the previous segment must never win this race.
            self._followup = None
            self.abort(at_ms)
            if busy:
                self.pending.cancel()
            if kind == "ptt_down":
                return
        elif busy and kind == "start" and self.turn is None:
            # reset() already revoked the old token (e.g. mute/unmute).
            # Its worker may still be unwinding when the next turn opens.
            self.pending.cancel()
        elif busy and self.turn and self.mode in _CONTINUOUS:
            # A short pause after the wake word can start the next segment
            # before the local recognizer returns. Never replace that decode.
            queued = self._followup
            if kind == "start":
                if not 0 <= wire.now_ms() - at_ms <= 250:
                    self.report("stale")
                elif queued is None:
                    self._followup = _Followup(at_ms)
                else:
                    self.report("busy")
            elif queued and queued.end_ms is None:
                if kind in ("abort", "noise") or at_ms < queued.start_ms:
                    self._followup = None
                    if kind == "noise":
                        self.report("noise")
                elif kind == "quality":
                    if self.audio_stats:
                        queued.quality = data
                else:
                    queued.end_ms, queued.pcm = at_ms, data
            return
        if kind in ("noise", "quality"):
            if self.turn and self.turn[4].mode == "free":
                self._quality(data, at_ms)
                if kind == "noise":
                    turn = self.turn[0]
                    self.abort()
                    self.report("noise", turn=turn)
        elif kind == "abort":
            turn = self.turn
            self.abort()
            self.report("aborted", **({"turn": turn[0]} if turn else {}))
        elif kind in ("start", "ptt_start"):
            self.abort(at_ms)
            if not 0 <= wire.now_ms() - at_ms <= 250:
                self.report("stale")
                return
            self._begin(generation, at_ms, manual=kind == "ptt_start")
        elif self.turn:
            if busy:
                self.abort()
                self.report("busy")
                return
            self.pending = self.loop.create_task(self._decode(self.turn, data, at_ms))

    def _begin(self, generation, at_ms, *, manual=False):
        c = self.console
        if self.replies and (manual or self.mode != "free"):
            # An automatic free-mode onset is only a candidate. Playback and
            # the old model turn survive until the host accepts its final.
            c.barge_in(at_ms)
        c.input_turn += 1
        gate = Gate("ptt", self.cfg, explicit_sensevoice=self.explicit_sensevoice) if manual else self.gate
        token = (c.input_turn, c.host.epoch, at_ms, generation, gate)
        msg = wire.event("start", c.sid, *token[:2], source=gate.mode, at_ms=at_ms)
        if c.host.feed(msg):
            self.turn = token
            if gate.mode == "ptt" and not self.replies:
                c.interrupt()
            self.report("speech", turn=token[0])
        else:
            self.report("inactive")

    def abort(self, at_ms=None):
        if self.turn:
            token, self.turn = self.turn, None
            self.console.host.feed(wire.event("abort", self.console.sid, *token[:2], at_ms=at_ms))

    def reset(self, *, invalidate_queue=True, replacing_with_text=False):
        if self.player:
            self.player.clear()
        if invalidate_queue:
            self.revision += 1
        self._followup = None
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

    def suspend(self, state):
        """Stop capture across a lost connection without changing F2 or the selected input."""
        if self.suspended != state:
            self.suspended = state
            if self.pending:
                self.pending.cancel()
            self._apply_mute()

    def mute(self, state):
        if type(state) is not bool:
            raise ValueError("mute state")
        if self.mode == "text" and not state:
            self.report("unavailable")
            return
        if not state and self.key_fault:
            self.report("key_unavailable")
            return
        self.muted = state
        self._apply_mute()

    def _apply_mute(self):
        state = self.suspended or self.muted
        self.reset()
        if self.mode == "text" or self.status == "switching":
            return
        if self.mic:
            self.mic.set_muted(state)
        else:
            self.status = "muted" if state else "replay_ready"
            self.report(self.status)

    def _valid(self, token):
        return (not self.closed and not self.muted and not self.suspended and self.turn == token
                and not self.console.quit.is_set() and self.console.host.epoch == token[1]
                and (self.mic is None or self.mic.generation == token[3]))

    async def _recover(self, source, backend):
        # Never resubmit the failed utterance. Mode changes and close join this
        # task, including native process startup which cannot be cancelled.
        async with self._transition:
            if self.closed or source != self._source or self.backend is not backend:
                return
            self.report("restarting")
            self.backend = None
            try:
                await self.loop.run_in_executor(self.pool, backend.close)
                if self.closed or source != self._source:
                    return
                await self.load()
            except (ValueError, ImportError, OSError, RuntimeError):
                if not self.closed and source == self._source:
                    self.switch("text")
                    self.report("load_failed", engine=self.cfg.engine)
                return
            if not self.closed and source == self._source:
                self.report("recovered")

    async def _decode(self, token, pcm, end_ms):
        try:
            while await self._finish(token, pcm, end_ms):
                queued, self._followup = self._followup, None
                if queued is None:
                    return
                # Preserve the original onset for wake expiry, echo evidence
                # and target binding. Never retime an old command as fresh.
                if queued.start_ms < end_ms or not 0 <= wire.now_ms() - queued.start_ms < 1800:
                    self.report("stale")
                    return
                self._begin(token[3], queued.start_ms)
                if queued.quality is not None:
                    self._quality(queued.quality, queued.end_ms or wire.now_ms())
                if self.turn is None or queued.end_ms is None:
                    return
                token, pcm, end_ms = self.turn, queued.pcm, queued.end_ms
        finally:
            if self.pending is asyncio.current_task():
                self._followup = None

    async def _finish(self, token, pcm, end_ms):
        c = self.console
        if not self._valid(token):
            return
        backend = self.backend
        if backend is None:
            self.abort()
            self.report("busy", turn=token[0])
            return
        try:
            if self.context:
                rows = await self.loop.run_in_executor(self.pool, backend.recognize_candidates, pcm)
                raw, confidence = rows[0] if rows else ("", None)
            else:
                raw, confidence = await self.loop.run_in_executor(self.pool, backend.recognize, pcm)
        except Exception:
            # Backend errors cannot upload audio, reinterpret incomplete text or stop text input.
            if self.turn == token:
                self.abort()
                self.report("recognizer_error", turn=token[0])
                if self.cfg.engine == "sensevoice" and not self._retried:
                    self._retried = True
                    task = self.loop.create_task(self._recover(self._source, backend))
                    self._switches.add(task)
                    task.add_done_callback(self._switches.discard)
            return
        if not self._valid(token):
            return
        self._retried = False
        now = wire.now_ms()
        stats = dict(turn=token[0], asr_ms=now-end_ms, speech_ms=end_ms-token[2],
                     context=self.context)
        if self.diagnostics:
            stats["confidence"] = confidence
        if end_ms < token[2] or not 0 <= now - end_ms < 1800:
            self.abort()
            self.report("stale", **stats)
            return
        # Host input timestamps must be monotonic even when the next onset
        # precedes the ASR result. Use the actual endpoint in continuous modes.
        stamp = end_ms if self.mode in _CONTINUOUS else now
        if self.replies:
            # A lower-ranked echo candidate must never veto a distinct primary
            # instruction. Only the primary can pass the normal command gate.
            if raw and self.replies.is_echo(raw, token[2]):
                self.abort(stamp)
                self.report("echo", **stats)
                return True
        gate = token[4]
        previous_until = gate.until
        if self.context:
            text, reason, candidates = gate.hypotheses(rows, token[2], now)
        else:
            text, reason = gate.select(raw, confidence, token[2], now)
            candidates = ()
        uncertain = reason == "low_confidence"
        context = {}
        if (self.context and gate.sensevoice_ptt and not self.testing
                and not candidates and reason in ("accepted", "unclear_name")
                and getattr(c.args, "provider", None) == "console"):
            names = c.options.speech_context()
            if names is not None:
                if reason == "unclear_name":
                    # Defer a possible address to the role-aware host. Retain
                    # the whole phrase. No caller can execute the suffix alone.
                    text, _ = directed(raw, self.cfg.name)
                    context["uncertain_name"] = True
                    reason = "accepted"
                context["speech_names"] = names
        if text is None or (gate.mode == "free" and uncertain):
            # Alternate hypotheses for a low-scoring fragment cannot interrupt
            # the previous turn or request clarification in an open room.
            self.abort(stamp)
        else:
            message = wire.event("final", c.sid, *token[:2], text=text, at_ms=stamp)
            accepted = (c.host.feed(message, alternatives=candidates, uncertain=uncertain)
                        if candidates else c.host.feed(message, **context))
            if accepted:
                self.turn = None
                if not uncertain:
                    c.interrupt()
                    c.report("input", dict(turn=token[0], source=gate.mode))
            else:
                gate.until = previous_until
                self.abort(stamp)
                reason = "inactive"
        self.report(reason, **stats)
        # Raw text has one local display sink. Never add it to report(), TTS,
        # the game console protocol, or the typed-command input path.
        if (self.player and (gate.mode == "ptt" or reason in ("accepted", "awake"))
                and wire.printable(raw, 512)
                and reason != "inactive"):
            self.player.transcript(raw, reason, token[0])
        return reason != "inactive"

    def control(self, line):
        if line in ("/mute", "/unmute"):
            self.mute(line == "/mute")
        elif self.mode == "text" or self.status == "switching" or self.closed:
            return False
        elif self.mode == "free" and line in ("/audio-stats on", "/audio-stats off"):
            self.audio_stats = line.endswith(" on")
            self.report("stats_on" if self.audio_stats else "stats_off")
        elif self.mic and line == "/resume":
            self.reset()
            self.mic.resume()
        elif self.mic and re.fullmatch(r"/device (?:default|[0-9]{1,5})", line):
            self.reset()
            self.mic.switch(None if line.endswith("default") else int(line.split()[1]))
        elif self.waves and re.fullmatch(r"/replay(?: [1-9][0-9]{0,2})?", line):
            index = int(line.split()[1]) - 1 if " " in line else 0
            if self.muted or self.suspended or index >= len(self.waves) or self.playback and not self.playback.done():
                self.report("unavailable")
            else:
                self.playback = self.loop.create_task(self._replay(self.waves[index]))
        else:
            return False
        return True

    async def _replay(self, path):
        from .capture import Segmenter, FRAME_BYTES, FRAME_MS, _PttMeter, _rms
        try:
            pcm = await asyncio.to_thread(read_wave, path)
            detector = Segmenter(self.capture_mode, threshold=self.cfg.threshold,
                                 silence_ms=self.silence_ms, hands_free=self.mode in _CONTINUOUS,
                                 free=self.mode == "free")
            meter = _PttMeter(detector) if self.diagnostics and self.mode == "ptt" else None
            block = bytes(FRAME_BYTES)
            pad = (self.silence_ms // FRAME_MS + 4) * FRAME_BYTES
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
                raw_rms = _rms(frame) if held and meter and self.replies else None
                if self.replies and (held or self.mode != "ptt"):
                    frame = self.replies.filter_frame(frame, wire.now_ms())
                # Replay represents ordinary speech in a hands-free mode. The
                # WAV's duration represents a held key only in explicit PTT.
                events = detector.feed(frame, pressed=self.mode == "ptt" and held)
                if meter and (sample := meter.update(held, raw_rms, events)):
                    self.capture(self.generation, "ptt", sample, wire.now_ms())
                for kind, chunk in events:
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
        await asyncio.gather(*(t for t in (self.keys, self.playback, self.pending, *self._switches) if t),
                             return_exceptions=True)
        try:
            if self.mic:
                await asyncio.to_thread(self.mic.wait_closed, 2.0)
            if self.backend:
                await self.loop.run_in_executor(self.pool, self.backend.close)
        finally:
            self.pool.shutdown(wait=False, cancel_futures=True)
