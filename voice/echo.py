"""Short, in-memory playback references for the 20 ms microphone gate."""
from collections import deque
from dataclasses import dataclass
import math
import threading

from .capture import FRAME_BYTES, FRAME_MS, RATE, _PCM


_N = FRAME_BYTES // 2
_TAIL_MS = 320
_SILENCE = bytes(FRAME_BYTES)


def _fold(text):
    return "".join(ch for ch in text.casefold() if ch.isalnum())


@dataclass
class _Clip:
    signal: memoryview
    text: str
    start: int
    end: int
    next_sample: int = -1  # Only the capture thread updates the alignment.
    reflection_delay: int = 0


def _project(frame, power, signal, pos):
    segment = signal[pos:pos + _N]
    energy = sum(x * x for x in segment)
    if not energy:
        return 0, 0
    dot = sum(x * y for x, y in zip(frame, segment))
    return abs(dot) / math.sqrt(power * energy), dot / energy


def _align(frame, power, clip, at_ms):
    """Estimate gain and sample delay, including phase inversion.

    Usually we only need to test the next 320 samples. On acquisition, use
    local extrema and a sparse correlation to shortlist full projections.
    """
    signal = clip.signal
    elapsed = at_ms - clip.start
    low = max(0, (elapsed - _TAIL_MS - FRAME_MS) * RATE // 1000)
    high = min(len(signal) - _N, (elapsed + 2 * FRAME_MS) * RATE // 1000,
               (clip.end - clip.start) * RATE // 1000 - _N)
    match = _search(frame, power, signal, low, high, clip.next_sample)
    if match[0] >= .65:
        return match
    # At onset a strong reflection can move the peak away from the extrema
    # used by the sparse search. Check the frame-aligned delays explicitly.
    for pos in range(low + (-low % _N), high + 1, _N):
        corr, gain = _project(frame, power, signal, pos)
        if corr >= .65:
            return corr, gain, pos
    return match


def _search(frame, power, signal, low, high, pos):
    if low > high:
        return 0, 0, -1
    if low <= pos <= high:
        corr, gain = _project(frame, power, signal, pos)
        if corr >= .70:
            return corr, gain, pos

    peak = max(range(1, _N - 1), key=lambda i: abs(frame[i]))
    probes = [(i, frame[i]) for i in range(0, _N, 19)] + [(peak, frame[peak])]
    best, pos = 0, -1
    for i in range(low + peak, high + peak + 1):
        value = abs(signal[i])
        if value < 64 or value < abs(signal[i - 1]) or value < abs(signal[i + 1]):
            continue
        if i != low + peak and value == abs(signal[i - 1]) == abs(signal[i + 1]):
            continue
        candidate = i - peak
        energy = dot = 0
        for j, sample in probes:
            x = signal[candidate + j]
            energy += x * x
            dot += sample * x
        score = dot * dot / energy
        if score > best:
            best, pos = score, candidate
    if pos < 0:
        return 0, 0, -1
    return max((*_project(frame, power, signal, i), i)
               for i in range(max(low, pos - 2), min(high, pos + 2) + 1))


def _remove_reflection(clip, pos, direct, remainder, energy):
    """Fit one early reflection jointly with the direct path.

    Only remove energy that is independently explained by the delayed
    reference. An unrelated voice in the remainder must still reach VAD.
    """
    corr, _, reflected = _search(remainder, energy, clip.signal,
                                  max(0, pos - RATE // 20), pos - 1,
                                  pos - clip.reflection_delay)
    if corr < .65:
        return remainder, energy
    delayed = clip.signal[reflected:reflected + _N]
    # Orthogonalize the new reference against the signal already removed.
    scale = sum(x * y for x, y in zip(direct, delayed)) / sum(x * x for x in direct)
    basis = [y - scale * x for x, y in zip(direct, delayed)]
    norm = sum(x * x for x in basis)
    if not norm:
        return remainder, energy
    gain = sum(x * y for x, y in zip(remainder, basis)) / norm
    if abs(gain) > 5:
        return remainder, energy
    clip.reflection_delay = pos - reflected
    cleaned = [x - gain * y for x, y in zip(remainder, basis)]
    return cleaned, sum(x * x for x in cleaned)


class EchoGuard:
    """Loop owns begin/end. One capture thread calls filter_frame before VAD."""

    def __init__(self):
        self._lock = threading.Lock()
        self._clips = deque(maxlen=3)
        self._evidence = deque(maxlen=600)

    def begin(self, pcm, text, at_ms):
        signal = memoryview(pcm).cast("h")
        clip = _Clip(signal, _fold(text), at_ms, at_ms + math.ceil(len(signal) * 1000 / RATE))
        with self._lock:
            self._clips.append(clip)

    def end(self, at_ms):
        with self._lock:
            if self._clips:
                clip = self._clips[-1]
                clip.end = min(clip.end, at_ms)

    def clear(self):
        with self._lock:
            self._clips.clear()
            self._evidence.clear()

    def filter_frame(self, pcm, at_ms):
        if type(pcm) is not bytes or len(pcm) != FRAME_BYTES:
            raise ValueError("expected a 20 ms PCM16 frame")
        with self._lock:
            while self._clips and self._clips[0].end + _TAIL_MS < at_ms:
                self._clips.popleft()
            if not self._clips:
                return pcm
            clips = tuple(reversed(self._clips))
        frame = _PCM.unpack(pcm)
        power = sum(x * x for x in frame)
        if power < _N * 40 ** 2:
            return pcm
        for clip in clips:
            corr, gain, pos = _align(frame, power, clip, at_ms)
            if corr < .65 or abs(gain) > 5:
                continue
            clip.next_sample = pos + _N
            # Preserve the uncorrelated component when a player talks over us.
            residual = power * (1 - corr ** 2)
            remainder = None
            if residual >= _N * 100 ** 2:
                ref = clip.signal[pos:pos + _N]
                remainder = [x - gain * y for x, y in zip(frame, ref)]
                remainder, residual = _remove_reflection(clip, pos, ref, remainder, residual)
                corr = math.sqrt(max(0, 1 - residual / power))
            with self._lock:
                self._evidence.append((at_ms, clip.text, corr, residual))
            if corr >= .9 and residual < _N * 300 ** 2:
                return _SILENCE
            if remainder is None:
                ref = clip.signal[pos:pos + _N]
                remainder = [x - gain * y for x, y in zip(frame, ref)]
            return _PCM.pack(*(max(-32768, min(32767, round(x))) for x in remainder))
        if power >= _N * 600 ** 2:
            with self._lock:
                self._evidence.append((at_ms, "", 0, power))
        return pcm

    def is_echo(self, text, started_ms):
        """A lexical match alone must never veto a player's command."""
        key = _fold(text)
        if not key:
            return False
        # The microphone gate opens on its third active frame. Do not use
        # evidence from before that onset to suppress an overlapping player.
        with self._lock:
            frames = [(spoken, corr, residual) for at, spoken, corr, residual in self._evidence
                      if -60 <= at - started_ms <= 100]
        if sum(residual >= _N * 600 ** 2 for _, _, residual in frames) >= 2:
            return False
        return sum(corr > .8 and key in spoken for spoken, corr, _ in frames) >= 3
