"""Voice 0.1 phrase queue. All methods except filter_frame run on one asyncio loop."""
import asyncio
from collections import deque
from dataclasses import dataclass, field
import threading

import voice_contract as wire
from .capture import RATE, _device_id
from .echo import EchoGuard
from .render import MAX_PCM, SapiSynth, SilentSink, WaveOut, output_devices, voices


_KEEP = object()
_MOODS = ("neutral", "calm", "urgent", "happy", "sad")


@dataclass
class _Part:
    message: dict
    mood: str
    deadline: int
    cancel: threading.Event = field(default_factory=threading.Event)
    started: bool = False
    interrupted: int | None = None


class Playback:
    """One sid, one voice, one output buffer. Wire callbacks carry no PCM."""

    def __init__(self, sid, on_played, *, on_state=None, voice=None, volume=70, rate=0,
                 device=None, synth=None, sink=None):
        wire.event("stop", sid, 1, 0)
        self._sid = sid
        self._loop = asyncio.get_running_loop()
        self._played = on_played
        self._state = on_state
        self._synth = SapiSynth() if synth is None else synth
        self._sink = WaveOut() if sink is None else sink
        self._echo = EchoGuard()
        self._closed = False
        self._epoch = self._turn = self._stopped = self._stamp = 0
        self._next = None
        self._queue = deque()
        self._worker = self._active = self._synthesis = None
        self._status = "idle"
        self._options = {}
        self.configure(voice=voice, volume=volume, rate=rate, device=device)
        if synth is None:
            self._synth.prewarm()

    def describe(self):
        return dict(self._options, state=self._status, queued=len(self._queue))

    def configure(self, *, voice=_KEEP, volume=_KEEP, rate=_KEEP, device=_KEEP):
        options = self._options.copy()
        for key, value in dict(voice=voice, volume=volume, rate=rate, device=device).items():
            if value is not _KEEP:
                options[key] = value
        wire.require(options["voice"] is None or wire.printable(options["voice"], 128))
        wire.require(wire.integer(options["volume"], 0, 100) and wire.integer(options["rate"], -10, 10))
        _device_id(options["device"])
        if self._options and self._options != options:
            self.interrupt()
            if type(self._sink) is WaveOut:
                self._sink.release()
            self._stamp = wire.now_ms()
        self._options = options

    def filter_frame(self, pcm, at_ms):
        return self._echo.filter_frame(pcm, at_ms)

    def reset_role(self, *, voice, rate):
        self.configure(voice=voice, rate=rate)
        self.interrupt()
        # A frame in flight in the capture thread can only update its old
        # instance. No PCM or lexical evidence crosses this role boundary.
        self._echo = EchoGuard()
        self._status = "idle"

    def is_echo(self, text, started_ms):
        return self._echo.is_echo(text, started_ms)

    def echo_stats(self, start_ms, end_ms):
        return self._echo.stats(start_ms, end_ms)

    def _notify(self, part, state, *, at_ms=None, **extra):
        if state not in ("stopped", "released"):
            self._status = state
        if self._state is not None:
            m = part.message
            data = dict(turn=m["turn"], epoch=m["epoch"], part=m["part"], mood=part.mood,
                        at_ms=wire.now_ms() if at_ms is None else at_ms, **extra)
            self._loop.call_soon(self._state, state, data)

    def _report(self, part, status):
        m = part.message
        event = wire.event("played", self._sid, m["turn"], m["epoch"], part=m["part"], status=status)
        self._loop.call_soon(self._played, event)

    def _seal(self, status):
        self._next = None
        part, self._active = self._active, None
        if part is not None:
            part.interrupted = wire.now_ms()
            part.cancel.set()
            if self._synthesis is not None:
                self._synthesis.cancel()
            self._report(part, status)
        while self._queue:
            queued = self._queue.popleft()
            self._report(queued, status)
            part = part or queued
        if part is not None:
            self._notify(part, "failed" if status == "failed" else "idle")

    def interrupt(self):
        """Fence late audio and report logical interruption before driver cleanup."""
        self._seal("interrupted")

    def set_epoch(self, epoch):
        wire.require(wire.integer(epoch))
        if epoch > self._epoch:
            self.interrupt()
            self._epoch = epoch

    def receive(self, message, *, mood="neutral", ttl_ms=6000):
        wire.validate(message)
        wire.require(message["kind"] in ("play", "stop") and wire.integer(ttl_ms, 1, 30000))
        wire.require(wire.printable(mood, 32))
        sid, epoch, turn = wire.identity(message)
        now, stamp = wire.now_ms(), message["at_ms"]
        if self._closed or sid != self._sid or epoch < self._epoch or stamp > now:
            return False
        self.set_epoch(epoch)
        if message["kind"] == "stop":
            self._stopped = max(self._stopped, turn)
            if turn == self._turn:
                self.interrupt()
            return True
        if stamp < self._stamp or stamp + ttl_ms <= now:
            return False
        index = message["part"]
        if turn > max(self._turn, self._stopped) and index == 1:
            self.interrupt()
            self._turn, self._next = turn, 1
        if turn != self._turn or index != self._next:
            return False
        self._stamp = stamp
        self._next += 1
        self._queue.append(_Part(message.copy(), mood if mood in _MOODS else "neutral", stamp + ttl_ms))
        if self._worker is None or self._worker.done():
            self._worker = self._loop.create_task(self._run())
        return True

    async def _play(self, part):
        remaining = part.deadline - wire.now_ms()
        if remaining <= 0:
            self.interrupt()
            return
        self._notify(part, "synthesizing")
        opts = self._options.copy()
        device = opts.pop("device")
        self._synthesis = self._loop.create_task(
            self._synth.synthesize(part.message["text"], mood=part.mood, **opts))
        try:
            pcm = await asyncio.wait_for(self._synthesis, remaining / 1000)
        finally:
            self._synthesis = None
        if part.cancel.is_set():
            return
        if wire.now_ms() >= part.deadline:
            raise TimeoutError
        if type(pcm) is not bytes or not pcm or len(pcm) % 2 or len(pcm) > MAX_PCM:
            raise ValueError("invalid synthesis result")

        def started(at_ms):
            if part.started or part.cancel.is_set() or self._active is not part:
                return
            part.started = True
            if type(self._sink) is not SilentSink:
                self._echo.begin(pcm, part.message["text"], at_ms)
            self._notify(part, "playing", at_ms=at_ms, duration_ms=len(pcm) * 500 // RATE)

        reset_ms = None

        def reset(at_ms):
            nonlocal reset_ms
            if not part.started or reset_ms is not None:
                return
            reset_ms = at_ms
            if type(self._sink) is not SilentSink:
                self._echo.end(at_ms)
            if part.interrupted is not None:
                self._notify(part, "stopped", at_ms=at_ms, interrupted_ms=part.interrupted,
                             stop_ms=max(0, at_ms - part.interrupted))

        native = type(self._sink) is WaveOut
        returned = False
        try:
            await asyncio.wait_for(
                self._sink.play(pcm, device=device, started=started,
                                cancel=part.cancel, deadline_ms=part.deadline,
                                **({"reset": reset} if native else {})),
                timeout=len(pcm) / (2 * RATE) + 3)
            returned = True
            if not part.started and not part.cancel.is_set():
                raise OSError("audio output did not start")
        finally:
            if part.started:
                end = wire.now_ms()
                if reset_ms is None and returned:
                    reset(end)
                elif reset_ms is None and type(self._sink) is not SilentSink:
                    self._echo.end(end)
                if native and returned and part.interrupted is not None:
                    self._notify(part, "released", at_ms=end, cleanup_ms=end - reset_ms,
                                 release_ms=end - part.interrupted)

    async def _run(self):
        while self._queue:
            part = self._active = self._queue.popleft()
            try:
                await self._play(part)
            except asyncio.CancelledError:
                if not part.cancel.is_set():
                    self.interrupt()
                    raise
            except Exception:
                if self._active is part:
                    self._seal("failed")
            else:
                if self._active is part:
                    self._active = None
                    self._report(part, "done")
                    if not self._queue:
                        self._notify(part, "idle")

    async def close(self):
        if self._closed:
            return
        self._closed = True
        self.interrupt()
        if self._worker is not None:
            await self._worker
        self._echo.clear()
        try:
            close = getattr(self._sink, "close", None)
            if close is not None:
                await close()
        finally:
            close = getattr(self._synth, "close", None)
            if close is not None:
                await close()
        # Drain the last call_soon notifications before returning to the host.
        await asyncio.sleep(0)
