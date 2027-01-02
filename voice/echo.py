"""Short, in-memory playback references for the 20 ms microphone gate."""
from collections import deque
from dataclasses import dataclass
import math
import threading
from time import perf_counter

from .capture import FRAME_BYTES, FRAME_MS, RATE, _PCM
from .echo_gate import suppress_tones


_N = FRAME_BYTES // 2
_TAIL_MS = 320
_EARLY = RATE * 60 // 1000
_SILENCE = bytes(FRAME_BYTES)
_MASK = (1 << _N) - 1


def _fold(text):
    return "".join(ch for ch in text.casefold() if ch.isalnum())


@dataclass
class _Clip:
    signal: memoryview
    text: str
    start: int
    end: int
    next_sample: int = -1  # Only the capture thread updates the alignment.
    paths: tuple = ()
    delay_ms: int | None = None
    ceiling: int = 0


@dataclass(frozen=True)
class _Evidence:
    at: int
    spoken: str
    score: float
    residual: float
    start: int = 0
    delay: int = 0
    reference: float = 0.


def _tracks_reference(key, frames):
    """Confirm a loud leaked echo only when its envelope follows playback.

    A real speaker saying the same words can also exceed the VAD threshold.
    Require a single clip, consistent delay and an independently varying
    reference envelope. Unmatched or additional words are never discarded.
    """
    loud = [f for f in frames if f.residual >= 360]
    if len(loud) < 3 or any(f.spoken != key for f in loud):
        return False
    start = loud[0].start
    matches = [f for f in frames if f.start == start and f.spoken == key]
    if len(matches) < 5 or any(f.start != start for f in loud):
        return False
    delays = [f.delay for f in matches]
    if max(delays) - min(delays) > 28:
        return False
    x = [f.reference for f in matches]
    y = [f.residual for f in matches]
    if max(x) < 1.8 * min(x):
        return False
    # Compare the residual with reference energy, not microphone energy,
    # which could be dominated by the overlapping speaker.
    mx, my = sum(x) / len(x), sum(y) / len(y)
    x = [v - mx for v in x]
    y = [v - my for v in y]
    return _dot(x, y) > .85 * math.sqrt(_dot(x, x) * _dot(y, y))


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _project(frame, power, signal, pos):
    segment = signal[pos:pos + _N]
    energy = sum(x * x for x in segment)
    # Do not let a similar-shaped but practically silent part of the
    # reference outrank the real delay and then fail the gain check.
    if not energy or power > 25*energy:
        return 0, -1
    return abs(_dot(frame, segment)) / math.sqrt(power * energy), pos


def _signs(values):
    return int("".join("1" if x >= 0 else "0" for x in values), 2)


def _search(frame, power, signal, low, high, expected):
    """Track a known path or use one-bit correlations to shortlist new lags.

    Comparing signs with bit_count is insensitive to gain, saturation and
    polarity. Only the signed PCM projections decide which samples to remove.
    """
    best = (0, -1)
    if low > high or power < 1:
        return best
    if low <= expected <= high:
        best = _project(frame, power, signal, expected)
        if best[0] < .98:
            for i in range(max(low, expected - 2), min(high, expected + 2) + 1):
                if i != expected:
                    best = max(best, _project(frame, power, signal, i))
        if best[0] >= .60:
            return best

    target = _signs(frame)
    bits = _signs(signal[low:high + _N])
    # A few disjoint windows avoid shortlisting only adjacent samples of
    # the same vowel. Verify the full frame around the strongest peaks.
    peaks = []
    step = max(128, (high - low + 4) // 4)
    for stop in range(high, low - 1, -step):
        peak, index = 0, stop
        for i in range(stop, max(low - 1, stop - step), -1):
            value = abs(((bits & _MASK) ^ target).bit_count() - _N // 2)
            if value > peak:
                peak, index = value, i
            bits >>= 1
        peaks.append((peak, index))
    for peak, index in sorted(peaks, reverse=True):
        if peak < 30:
            break
        for i in range(max(low, index - 1), min(high, index + 1) + 1):
            best = max(best, _project(frame, power, signal, i))
        if best[0] >= .75:
            break
    return best


def _nonlinear(frame, residual, energy):
    """Test a saturating gain curve on the component explained by playback.

    Only accept a strong improvement over the linear model. This avoids
    applying compression or a noise gate to unrelated speech.
    """
    prediction = [x - r for x, r in zip(frame, residual)]
    maximum = max(map(abs, prediction))
    if not maximum:
        return residual, energy
    scale = 31 / maximum
    bins = [int(abs(x) * scale) for x in prediction]
    weights = [0.] * 32
    sums = [0.] * 32
    for group, x, y in zip(bins, prediction, frame):
        weights[group] += x * x
        sums[group] += x * y
    ratios = [min(20., max(.01, s / w)) if w else 1. for s, w in zip(sums, weights)]
    corrected = [x - y * ratios[i] for i, y, x in zip(bins, prediction, frame)]
    after = _dot(corrected, corrected)
    return (corrected, after) if after < .55 * energy else (residual, energy)


def _whiten(source, frame):
    """Apply the same short linear predictor to reference and microphone.

    A vowel has peaks a pitch period apart. Its prediction error is a better
    guide to the actual reflection delays. Never use it as output speech.
    """
    order = 5
    raw = list(source)
    covariance = [_dot(raw[k:], raw) for k in range(order + 1)]
    coeff, error = [1.], covariance[0] * 1.0005
    for k in range(1, order + 1):
        ratio = -_dot(coeff, covariance[1:k + 1][::-1]) / error
        coeff = [a + ratio * b for a, b in zip(coeff + [0.], [0.] + coeff[::-1])]
        error *= 1 - ratio * ratio

    def apply(samples):
        out = list(samples)
        for i, a in enumerate(coeff[1:], 1):
            out[i:] = [v + a * u for v, u in zip(out[i:], samples)]
        out[:order] = [0.] * order
        return out

    return apply(raw), apply(frame)


def _cancel(frame, power, clip, at_ms, deadline):
    """Fit a direct path and sparse early reflections, retaining new voices."""
    signal = clip.signal
    elapsed = at_ms - clip.start
    low = max(0, (elapsed - _TAIL_MS - FRAME_MS) * RATE // 1000)
    high = min(len(signal) - _N, (elapsed + 2 * FRAME_MS) * RATE // 1000,
               (clip.end - clip.start) * RATE // 1000 - _N)
    corr, pos = _search(frame, power, signal, low, high, clip.next_sample)
    if corr < .35:
        return None
    lo, hi = max(low, pos - _EARLY), min(high, pos + _EARLY)
    whitened = None
    if (corr < .97 and power >= _N * 1100 ** 2 and _dot(frame[1:], frame) > .70 * power):
        source, changes = _whiten(signal[lo:hi + _N], frame)
        quality, offset = _search(changes, _dot(changes, changes), source, 0, hi - lo, pos - lo)
        if quality >= .5 and abs(offset + lo - pos) <= 4:
            pos = offset + lo
            whitened = source
    basis = []
    residual, energy = frame, power
    paths = []
    index = pos
    for k in range(8):
        if k:
            # Leave time for tonal leakage after resolving the strongest
            # reflections. Another path search can cost a full millisecond.
            if perf_counter() + .0045 >= deadline:
                break
            expected = pos + clip.paths[k - 1] if k <= len(clip.paths) else -1
            if whitened is not None:
                match, offset = _search(changes, _dot(changes, changes), whitened,
                                        0, hi - lo, expected - lo)
                index = offset + lo
                # Whitening also boosts uncorrelated device noise. Finish
                # fitting on the original samples if the predictor stalls.
                if (match < .35 and power >= _N * 3000 ** 2 and energy >= _N * 400 ** 2
                        and perf_counter() + .003 < deadline):
                    whitened = None
            if whitened is None:
                match, index = _search(residual, energy, signal, lo, hi, expected)
            if match < .35:
                break
        if whitened is not None:
            column = whitened[index - lo:index - lo + _N]
            weight = _dot(column, changes) / _dot(column, column)
            changes = [x - weight * y for x, y in zip(changes, column)]
        # Gram-Schmidt gives a joint fit, including neighboring taps when
        # the two sample clocks drift by a fraction of a sample per frame.
        column = signal[index:index + _N]
        for prev, norm in basis:
            factor = _dot(column, prev) / norm
            column = [x - factor * y for x, y in zip(column, prev)]
        norm = _dot(column, column)
        if norm <= 1:
            break
        gain = _dot(column, residual) / norm
        if abs(gain) > 5:
            break
        basis.append((column, norm))
        if k:
            paths.append(index - pos)
        residual = [x - gain * y for x, y in zip(residual, column)]
        energy = _dot(residual, residual)
        if energy < _N * 180 ** 2:
            break
        if not k and energy >= _N * 240 ** 2:
            cleaned, after = _nonlinear(frame, residual, energy)
            if after < _N * 260 ** 2 and after < .3 * energy:
                residual, energy = cleaned, after
                break
    if not basis:
        return None
    if energy > _N * 240 ** 2:
        residual, energy = _nonlinear(frame, residual, energy)
    corr = math.sqrt(max(0, 1 - energy / power))
    if corr < .58:
        return None
    # During overlap a different voice can fit a remote vowel by chance.
    # Don't discard that voice or move the tracker on a weak, abrupt jump.
    delay = elapsed - (pos + _N) * 1000 // RATE
    stable = clip.delay_ms is not None and abs(delay - clip.delay_ms) <= 3
    if corr >= .85:
        clip.delay_ms = delay
    elif clip.delay_ms is not None and abs(delay - clip.delay_ms) > 60:
        return None
    if energy >= _N * 300 ** 2 and perf_counter() + .001 < deadline:
        residual, energy = suppress_tones(signal[pos:pos + _N], residual, energy)
        corr = math.sqrt(max(0, 1 - energy / power))
    if stable and corr > .8 and energy >= _N * 350 ** 2:
        # Symmetric saturation creates harmonics absent from the clean
        # reference. Require broad plateaus on *both* rails at a previously
        # confirmed lag. A second uncorrelated source breaks the plateaus.
        peak = max(map(abs, frame))
        rail = .99 * peak
        plateau = min(sum(x >= rail for x in frame), sum(x <= -rail for x in frame))
        if plateau >= _N // 16:
            clip.ceiling = peak
        if plateau >= _N // 64 and abs(peak - clip.ceiling) <= .01 * peak:
            residual = [x*.25 for x in residual]
            energy *= .0625
            corr = math.sqrt(max(0, 1 - energy / power))
    clip.next_sample, clip.paths = pos + _N, tuple(paths)
    return residual, energy, corr


class EchoGuard:
    """Loop owns begin/end. One capture thread calls filter_frame before VAD."""

    def __init__(self):
        self._lock = threading.Lock()
        self._clips = deque(maxlen=3)
        self._evidence = deque(maxlen=600)
        # Audio references expire before a long end-of-sentence pause. Keep
        # only playback timing for the local, opt-in segment summary.
        self._spans = deque(maxlen=16)

    def begin(self, pcm, text, at_ms):
        # A leading zero pad permits a reflected path to predate sample zero.
        signal = memoryview(bytes(2 * _EARLY) + pcm).cast("h")
        clip = _Clip(signal, _fold(text), at_ms - 60, at_ms + math.ceil(len(pcm) * 500 / RATE))
        with self._lock:
            self._clips.append(clip)
            self._spans.append((at_ms, clip.end))

    def end(self, at_ms):
        with self._lock:
            if self._spans:
                start, end = self._spans[-1]
                self._spans[-1] = (start, min(end, at_ms))
            if self._clips:
                clip = self._clips[-1]
                clip.end = min(clip.end, at_ms)

    def clear(self):
        with self._lock:
            self._clips.clear()
            self._evidence.clear()
            self._spans.clear()

    def stats(self, start_ms, end_ms):
        """Timing and acoustic matches only. Overlap is not an echo verdict."""
        with self._lock:
            overlap = sum(max(0, min(end_ms, b) - max(start_ms, a)) for a, b in self._spans)
            matches = sum(f.score > .8 for f in self._evidence if start_ms <= f.at <= end_ms)
        return dict(tts_ms=overlap, echo_frames=matches)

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
        deadline = perf_counter() + .013
        for clip in clips:
            if perf_counter() >= deadline:
                break
            result = _cancel(frame, power, clip, at_ms, deadline)
            if result is None:
                continue
            remainder, residual, corr = result
            delay = at_ms - clip.start - clip.next_sample * 1000 // RATE
            segment = clip.signal[clip.next_sample - _N:clip.next_sample]
            evidence = _Evidence(at_ms, clip.text, corr, math.sqrt(residual / _N),
                                 clip.start, delay, math.sqrt(_dot(segment, segment) / _N))
            with self._lock:
                self._evidence.append(evidence)
            if corr >= .9 and residual < _N * 300 ** 2:
                return _SILENCE
            return _PCM.pack(*(max(-32768, min(32767, round(x))) for x in remainder))
        if power >= _N * 360 ** 2:
            with self._lock:
                self._evidence.append(_Evidence(at_ms, "", 0, math.sqrt(power / _N)))
        return pcm

    def is_echo(self, text, started_ms):
        """A lexical match alone must never veto a player's command."""
        key = _fold(text)
        if not key:
            return False
        with self._lock:
            frames = [f for f in self._evidence if -140 <= f.at - started_ms <= 200]
        onset = [f for f in frames if -60 <= f.at - started_ms <= 100]
        if sum(f.residual >= 360 for f in onset) >= 2:
            return _tracks_reference(key, frames)
        return sum(f.score > .8 and key in f.spoken for f in onset) >= 3
