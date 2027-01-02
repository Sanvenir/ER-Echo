"""One current response across speech, terminal and the optional game overlay."""
import asyncio
import re

import voice_contract as wire


_END = re.compile(r"""(?:[。！？!?…]+|\.{3,})[」』”’）)"']*""")
_MOODS = ("auto", "neutral", "calm", "urgent", "happy", "sad")


def sentences(line):
    # Never truncate a validated line. Keep closing punctuation with its sentence.
    parts, start = [], 0
    for match in _END.finditer(line):
        if len(parts) == 15 or not line[match.end():].strip():
            break
        parts.append(line[start:match.end()])
        start = match.end()
    return parts + [line[start:]]


def mood_for(text):
    text = text.rstrip("""」』”’）)"'""")
    if any(word in text for word in ("快撤", "危险", "小心", "先退")):
        return "urgent"
    if any(word in text for word in ("没能", "不足", "失败", "抱歉")):
        return "sad"
    if text.endswith(("！", "!")):
        return "happy"
    if text.endswith(("?", "？")):
        return "calm"
    return "neutral"


class Replies:
    def __init__(self, sid, args, display, report):
        self.sid, self.display, self.report = sid, display, report
        self.tts, self.mood = args.tts, args.mood
        self.loop = asyncio.get_running_loop()
        self.overlay = self.player = None
        self.turn = self.epoch = self.part = 0
        self.parts = []
        self._acknowledging = False
        self._receipt = None
        self.quiet = self.closed = False
        self.barges = {}
        self.pause_ms = 0
        self._base_voice = getattr(args, "voice", None)
        self._base_rate = getattr(args, "rate", 0)
        self._role_start = 1
        self._pause = self._expiry = None
        if self.tts != "off":
            from .playback import Playback
            from .render import SilentSink
            self.player = Playback(sid, self.played, on_state=self.state,
                                   volume=args.volume, rate=args.rate,
                                   device=args.output_device, voice=args.voice,
                                   sink=SilentSink() if self.tts == "silent" else None)
        if args.subtitles == "overlay":
            from .subtitles import Overlay
            self.overlay = Overlay(lambda data: self.loop.call_soon_threadsafe(
                self.report, "caption", data))

    def set_epoch(self, epoch):
        wire.require(wire.integer(epoch))
        if epoch > self.epoch:
            self.interrupt()
            self.epoch = epoch
            if self.player:
                self.player.set_epoch(epoch)

    def set_role(self, *, voice=None, mood="auto", rate=None, pause_ms=0):
        """Replace presentation preferences without unmuting or enabling TTS."""
        wire.require(voice is None or wire.printable(voice, 128))
        wire.require(rate is None or wire.integer(rate, -10, 10))
        wire.require(mood in _MOODS and wire.integer(pause_ms, 0, 3000))
        self.interrupt()
        self._role_start = self.turn + 1
        self.barges.clear()
        self.mood, self.pause_ms = mood, pause_ms
        if self.player:
            self.player.reset_role(voice=self._base_voice if voice is None else voice,
                                   rate=self._base_rate if rate is None else rate)

    def describe(self):
        return dict(tts=self.tts, quiet=self.quiet, mood=self.mood, pause_ms=self.pause_ms,
                    current=dict(turn=self.turn, part=self.part, epoch=self.epoch) if self.parts else None,
                    subtitles="overlay" if self.overlay and self.overlay.available else "console",
                    playback=self.player.describe() if self.player else "off")

    def control(self, command, barge_in):
        if command == "/skip":
            barge_in()
            return True
        if command in ("/quiet", "/speak"):
            if not self.player:
                raise ValueError("speech disabled")
            barge_in()
            self.quiet = command == "/quiet"
            return True
        m = re.fullmatch(r"/(volume|speaker|rate) (default|-?[0-9]{1,10})", command)
        if not m or not self.player:
            return False
        key, raw = m.groups()
        if key == "speaker":
            key = "device"
            value = None if raw == "default" else int(raw)
        else:
            value = int(raw)
        bounds = {"volume": (0, 100), "device": (0, 0xfffffffe), "rate": (-10, 10)}
        low, high = bounds[key]
        if value is not None and not low <= value <= high:
            raise ValueError("output range")
        barge_in()
        self.player.configure(**{key: value})
        return True

    def filter_frame(self, pcm, at_ms):
        return self.player.filter_frame(pcm, at_ms) if self.player else pcm

    def is_echo(self, text, started_ms):
        return bool(self.player and self.player.is_echo(text, started_ms))

    def echo_stats(self, start_ms, end_ms):
        return self.player.echo_stats(start_ms, end_ms) if self.player else {}

    def interrupt(self, at_ms=None):
        if self.parts:
            if at_ms is not None:
                self.barges[self.epoch, self.turn, self.part] = at_ms
                if len(self.barges) > 16:
                    self.barges.pop(next(iter(self.barges)))
            self._finish()
            if self.player:
                self.player.interrupt()
        if self.overlay:
            self.overlay.clear()

    def _finish(self):
        self.parts = []
        self._acknowledging = False
        self._receipt = None
        for timer in (self._pause, self._expiry):
            if timer:
                timer.cancel()
        self._pause = self._expiry = None

    def _expire(self, turn):
        if self.turn == turn and self.parts:
            self.interrupt()
            self.report("playback", dict(state="expired", turn=turn, part=self.part, epoch=self.epoch))

    def say(self, text, epoch, *, mood=None, pause_ms=None, ttl_ms=30000,
            acknowledgement=False, follow_up=False):
        if self.closed or epoch != self.epoch:
            return
        wire.require(wire.printable(text, 160))
        wire.require(mood is None or mood in _MOODS)
        wire.require(pause_ms is None or wire.integer(pause_ms, 0, 3000))
        wire.require(wire.integer(ttl_ms, 1, 30000))
        if follow_up and self._acknowledging:
            # Preserve the start of this order, but never queue a backlog of
            # intermediate progress. Any interruption clears both lines.
            self._receipt = text
            return
        self.interrupt()
        self.turn += 1
        self.part = 1
        self.created = wire.now_ms()
        self._deadline = self.created + ttl_ms
        self._delay_ms = self.pause_ms if pause_ms is None else pause_ms
        self._mood = self.mood if mood is None else mood
        self.shown = 0
        if (not self.player or self.quiet) and not self._delay_ms:
            self.show(text)
            return
        self.parts = sentences(text)
        self._acknowledging = acknowledgement
        self._expiry = self.loop.call_later(ttl_ms / 1000, self._expire, self.turn)
        self.submit(self.turn)

    def submit(self, turn):
        if not self.parts or self.turn != turn:
            return
        self._pause = None
        now = wire.now_ms()
        if now >= self._deadline:
            self._expire(turn)
            return
        text = self.parts[self.part-1].strip()
        if not self.player or self.quiet:
            self.show(text)
            self._advance()
            return
        mood = self._mood if self._mood != "auto" else mood_for(text)
        message = wire.event("play", self.sid, turn, self.epoch, at_ms=now, text=text, part=self.part)
        if not self.player.receive(message, mood=mood, ttl_ms=min(6000, self._deadline - now)):
            self.fallback()

    def _advance(self):
        if self.part >= len(self.parts):
            receipt = self._receipt
            self._finish()
            if receipt:
                self.say(receipt, self.epoch)
            return
        self.part += 1
        self._pause = self.loop.call_later(self._delay_ms / 1000, self.submit, self.turn)

    def show(self, line, duration_ms=0):
        self.display(line)
        self.shown = self.part
        if self.overlay:
            self.overlay.show(line, self.turn, self.part,
                              max(2100, duration_ms + 450, min(9000, 165 * len(line))))

    def fallback(self):
        line = "".join(self.parts[max(self.part - 1, self.shown):]).strip()
        receipt = self._receipt
        self._finish()
        if line and wire.now_ms() < self._deadline:
            self.show(line)
        if receipt and wire.now_ms() < self._deadline:
            self.show(receipt)

    def current(self, data):
        return (self.parts and data["turn"] == self.turn and data["epoch"] == self.epoch
                and data["part"] == self.part)

    def state(self, kind, data):
        if data["turn"] < self._role_start:
            return
        info = dict(data, state=kind)
        if kind == "playing":
            if not self.current(data):
                return
            if wire.now_ms() >= self._deadline:
                self._expire(self.turn)
                return
            info["elapsed_ms"] = data["at_ms"] - self.created
            self.show(self.parts[self.part-1].strip(), data["duration_ms"])
        if kind == "stopped":
            at = self.barges.pop((data["epoch"], data["turn"], data["part"]), None)
            if at is not None:
                info["barge_ms"] = data["at_ms"] - at
        self.report("playback", info)

    def played(self, message):
        wire.validate(message)
        if (message["kind"] != "played" or message["sid"] != self.sid
                or message["turn"] < self._role_start):
            return
        self.report("played", {k: message[k] for k in ("turn", "epoch", "part", "status")})
        if not self.current(message):
            return
        if message["status"] == "failed":
            self.fallback()
        elif message["status"] == "done":
            self._advance()
        else:
            self._finish()

    async def close(self):
        self.closed = True
        self.interrupt()
        if self.overlay:
            self.overlay.close()
        if self.player:
            await self.player.close()
