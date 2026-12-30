"""Voice 0.1 synchronous simulation. No device, process or game access."""
from collections import deque
from time import perf_counter
from typing import Protocol

from voice_contract import event, identity, integer, require, validate


Token = tuple[str, int, int]  # identity(start): sid, epoch, input turn


class RecognitionSink(Protocol):
    """A local recognizer posts results to this sink on the owning event loop."""

    def partial(self, token: Token, text: str) -> list[dict]: ...
    def final(self, token: Token, text: str) -> list[dict]: ...
    def abort(self, token: Token) -> list[dict]: ...


class FakeAudio:
    """One local session. All times on the wire are monotonic milliseconds."""

    PART_MS = 210  # Synthetic duration, as in the shared play/played example.
    FOLLOWUP_MS = 3000

    def __init__(self, sid, *, clock=perf_counter):
        self._sid = sid
        self._clock = clock
        self._last_ms = 0
        self._epoch = 0
        self._closed = False

        self._mic = self._speaker = True
        self._muted = False
        self._wake_until = 0
        self._input_turn = 0
        self._source = None

        self._output_turn = 0
        self._next_part = None
        self._stopped = 0
        self._play_since = 0
        self._queue = deque()  # (due_ms, part), only one output, at most 16 parts
        self._reports = []  # capture/begin must only return input events

    def _now(self):
        ms = int(self._clock() * 1000)
        require(integer(ms, self._last_ms))
        self._last_ms = ms
        return ms

    def _change_epoch(self, epoch, now):
        if epoch > self._epoch:
            self._end_output(now)
            self._source = None
            self._wake_until = 0
            self._epoch = epoch

    def set_epoch(self, epoch):
        """Invalidate speech immediately, even if there is no new input or play."""
        require(integer(epoch))
        now = self._now()
        self._change_epoch(epoch, now)
        return self._drain(now)

    def capture(self, text, *, turn, epoch, source="text"):
        """Inject one already triggered, finalized utterance atomically."""
        now = self._now()
        start = event("start", self._sid, turn, epoch, at_ms=now, source=source)
        final = event("final", self._sid, turn, epoch, at_ms=now, text=text)
        if not self._start(start):
            return []
        self._finish(now)
        return [start, final]

    def begin(self, *, turn, epoch, source, pressed=False, woken=False,
              speech=True, echo=False):
        """Simulate a mic trigger. Echo is a provenance flag, never a text match."""
        now = self._now()
        start = event("start", self._sid, turn, epoch, at_ms=now, source=source)
        require(source != "text")
        require(all(type(flag) is bool for flag in (pressed, woken, speech, echo)))
        if echo or not speech or (source == "ptt" and not pressed):
            return []
        if source == "wake" and not woken and (epoch != self._epoch or now >= self._wake_until):
            return []
        return [start] if self._start(start) else []

    def _start(self, start):
        _, epoch, turn = identity(start)
        if self._closed or epoch < self._epoch or turn <= self._input_turn:
            return False
        if start["source"] != "text" and (self._muted or not self._mic):
            return False
        now = start["at_ms"]
        self._change_epoch(epoch, now)
        if self._source is not None:
            return False
        self._end_output(now)
        self._play_since = now
        self._input_turn = turn
        self._source = start["source"]
        return True

    def _finish(self, now):
        if self._source == "wake":
            self._wake_until = now + self.FOLLOWUP_MS
        self._source = None

    def _matches(self, token):
        return (self._source is not None and type(token) is tuple and len(token) == 3
                and integer(token[1]) and integer(token[2], 1)
                and token == (self._sid, self._epoch, self._input_turn))

    def partial(self, token, text):
        return self._transcript(token, "partial", text)

    def final(self, token, text):
        return self._transcript(token, "final", text)

    def _transcript(self, token, kind, text):
        if not self._matches(token):
            return []
        now = self._now()
        try:
            result = event(kind, self._sid, self._input_turn, self._epoch, at_ms=now, text=text)
        except ValueError:
            # Never truncate faulty ASR output into a plausible command.
            return self.abort(token)
        if kind == "final":
            self._finish(now)
        return [result]

    def abort(self, token):
        if not self._matches(token):
            return []
        self._source = None
        return [event("abort", self._sid, self._input_turn, self._epoch, at_ms=self._now())]

    def _disable_input(self):
        self._wake_until = 0
        return self.abort((self._sid, self._epoch, self._input_turn))

    def set_microphone(self, online):
        require(type(online) is bool)
        self._mic = online
        return [] if online else self._disable_input()

    def set_muted(self, muted):
        """Mute the simulated microphone. Explicit text input remains available."""
        require(type(muted) is bool)
        self._muted = muted
        return self._disable_input() if muted else []

    def _report(self, part, status, at_ms):
        self._reports.append(event("played", self._sid, self._output_turn, self._epoch,
                                   at_ms=at_ms, part=part, status=status))

    def _complete(self, now):
        while self._queue and self._queue[0][0] <= now:
            due, part = self._queue.popleft()
            self._report(part, "done", due)

    def _end_output(self, now, status="interrupted"):
        # An empty queue after a done is still open for the next part until here.
        self._complete(now)
        while self._queue:
            _, part = self._queue.popleft()
            self._report(part, status, now)
        self._next_part = None

    def _drain(self, now):
        self._complete(now)
        reports, self._reports = self._reports, []
        return reports

    def advance(self):
        """Poll completions and interruptions, including those caused by input."""
        return self._drain(self._now())

    def receive(self, message):
        """Process one play or stop and drain local playback reports."""
        validate(message)
        require(message["kind"] in ("play", "stop"))
        sid, epoch, turn = identity(message)
        now = self._now()
        stamp = message["at_ms"]
        if self._closed or sid != self._sid or epoch < self._epoch or stamp > now:
            return []
        self._change_epoch(epoch, now)
        if message["kind"] == "stop":
            self._stopped = max(self._stopped, turn)
            if turn == self._output_turn:
                self._end_output(now)
        elif stamp >= self._play_since:
            self._play(turn, message["part"], stamp, now)
        return self._drain(now)

    def _play(self, turn, part, stamp, now):
        if turn > max(self._output_turn, self._stopped) and part == 1:
            self._end_output(now)
            self._output_turn = turn
            self._next_part = 1
        if turn != self._output_turn or part != self._next_part:
            return
        self._play_since = stamp
        self._next_part += 1
        if not self._speaker:
            self._report(part, "failed", now)
            self._next_part = None
            return
        start = max(now, self._queue[-1][0]) if self._queue else now
        self._queue.append((start + self.PART_MS, part))

    def set_speaker(self, online):
        """Fail pending synthesis/playback once. Reconnection never retries it."""
        require(type(online) is bool)
        now = self._now()
        if not online:
            self._end_output(now, "failed")
        elif not self._speaker:
            self._play_since = now
        self._speaker = online
        return self._drain(now)

    def close(self):
        """Discard unfinished recognition and seal this session permanently."""
        now = self._now()
        self._closed = True
        self._source = None
        self._wake_until = 0
        self._end_output(now)
        return self._drain(now)
