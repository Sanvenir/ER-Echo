"""One current response across speech, terminal and the optional game overlay."""
import asyncio
import re

import voice_contract as wire


def sentences(line):
    # Never truncate a validated line. Keep closing punctuation with its sentence.
    return re.split(r"(?<=[。！？!?])(?=[^。！？!?」』”’])", line, maxsplit=15)


def mood_for(text):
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
        self.quiet = self.closed = False
        self.barges = {}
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
        if epoch != self.epoch:
            self.interrupt()
            self.epoch = epoch
            if self.player:
                self.player.set_epoch(epoch)

    def describe(self):
        return dict(tts=self.tts, quiet=self.quiet, mood=self.mood,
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

    def interrupt(self, at_ms=None):
        if self.parts:
            if at_ms is not None:
                self.barges[self.epoch, self.turn, self.part] = at_ms
                if len(self.barges) > 16:
                    self.barges.pop(next(iter(self.barges)))
            self.parts = []
            if self.player:
                self.player.interrupt()
        if self.overlay:
            self.overlay.clear()

    def say(self, text, epoch):
        if self.closed or epoch != self.epoch:
            return
        self.interrupt()
        self.turn += 1
        self.part = 1
        self.created = wire.now_ms()
        self.shown = 0
        if not self.player or self.quiet:
            self.show(text)
            return
        self.parts = sentences(text)
        self.submit(self.turn)

    def submit(self, turn):
        if not self.parts or self.turn != turn:
            return
        text = self.parts[self.part-1].strip()
        mood = self.mood if self.mood != "auto" else mood_for(text)
        message = wire.event("play", self.sid, self.turn, self.epoch, text=text, part=self.part)
        if not self.player.receive(message, mood=mood) and self.parts:
            self.fallback()

    def show(self, line, duration_ms=0):
        self.display(line)
        self.shown = self.part
        if self.overlay:
            self.overlay.show(line, self.turn, self.part,
                              max(2100, duration_ms + 450, min(9000, 165 * len(line))))

    def fallback(self):
        line = "".join(self.parts[max(self.part - 1, self.shown):]).strip()
        self.parts = []
        if line:
            self.show(line)

    def current(self, data):
        return (self.parts and data["turn"] == self.turn and data["epoch"] == self.epoch
                and data["part"] == self.part)

    def state(self, kind, data):
        info = dict(data, state=kind)
        if kind == "playing":
            if not self.current(data):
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
        if message["kind"] != "played" or message["sid"] != self.sid:
            return
        self.report("played", {k: message[k] for k in ("turn", "epoch", "part", "status")})
        if not self.current(message):
            return
        if message["status"] == "failed":
            self.fallback()
        elif message["status"] == "done" and self.part < len(self.parts):
            self.part += 1
            self.loop.call_soon(self.submit, self.turn)
        else:
            self.parts = []

    async def close(self):
        self.closed = True
        self.interrupt()
        if self.overlay:
            self.overlay.close()
        if self.player:
            await self.player.close()
