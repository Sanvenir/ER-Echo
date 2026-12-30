"""Remove narrow residuals at the dominant frequencies of matched playback.

A room can change the phase and relative gain of a vowel's harmonics. Only
project tones strongly present in both signals after waveform cancellation.
Leave diffuse noise and energy at new frequencies available to the VAD.
"""
from cmath import exp
from math import pi, cos
from functools import lru_cache

from .capture import FRAME_BYTES

_N = FRAME_BYTES // 2
_SIZE = 512
_BINS = range(3, 219)  # 94 Hz to 6.8 kHz at 16 kHz
_WINDOW = tuple(.5 - .5*cos(2*pi*i/(_N-1)) for i in range(_N))
_BIT_REVERSE = tuple(int(f"{n:09b}"[::-1], 2) for n in range(_SIZE))
_ROTATE = tuple(exp(-2j*pi*i/_SIZE) for i in range(_SIZE))


def _fft(samples):
    # Small fixed-size radix-2 FFT. No runtime DSP dependency.
    values = [0j] * _SIZE
    for i, x in zip(_BIT_REVERSE, samples):
        values[i] = x
    size = 2
    while size <= _SIZE:
        half = size//2
        step = _SIZE//size
        for i in range(half):
            root = _ROTATE[i*step]
            for j in range(i, _SIZE, size):
                a, b = values[j], values[j+half]*root
                values[j], values[j+half] = a+b, a-b
        size *= 2
    return values


@lru_cache(maxsize=48)
def _pair(index):
    # The frame is shorter than the transform. Orthogonalize the quadrature
    # pair over the actual mic window so a projection cannot add energy.
    samples = [_ROTATE[i*index % _SIZE] for i in range(_N)]
    c = tuple(z.real for z in samples)
    norm = sum(x*x for x in c)
    slope = sum(z.real*z.imag for z in samples)/norm
    s = tuple(z.imag-slope*z.real for z in samples)
    return c, s, norm, sum(x*x for x in s)


def suppress_tones(reference, residual, energy):
    """Return the residual and its squared norm. Never gate on loudness alone."""
    # Two real transforms in one FFT. Use the same window for both signals
    # so a frame boundary cannot make a vowel look like unrelated energy.
    spectrum = _fft(complex(x*w, y*w) for x, y, w in zip(reference, residual, _WINDOW))
    mirror = [spectrum[-k].conjugate() for k in range(_SIZE//2)]
    powers = [abs(x+y)**2 for x, y in zip(spectrum, mirror)]
    total = sum(powers)
    if total < 1:
        return residual, energy
    peaks = sorted(((powers[i], i) for i in _BINS if powers[i] > .025*total
                    and powers[i-1] <= powers[i] > powers[i+1]), reverse=True)[:7]
    if not peaks:
        return residual, energy
    current, remaining = residual, energy
    for _, index in peaks:
        c, s, cc, ss = _pair(index)
        a = sum(x*y for x, y in zip(current, c))/cc
        b = sum(x*y for x, y in zip(current, s))/ss
        explained = a*a*cc + b*b*ss
        if explained < .07*remaining:
            continue
        current = [x - a*u - b*v for x, u, v in zip(current, c, s)]
        remaining = max(0., remaining-explained)
    if remaining < _N * 300 ** 2:
        return current, remaining
    # Multiple paths can spread a vowel across neighboring frequencies.
    # Preserve the residual if the energy outside those bands would account
    # for a significant part of it *after* the narrow projections above.
    if sum(p for p, _ in peaks) > .15*total:
        other = [abs(x-y)**2 for x, y in zip(spectrum, mirror)]
        shared = sum(other[i] for i in _BINS if powers[i] > .001*peaks[0][0])
        total_other = sum(other)
        if (total_other - shared)*energy < .18*total_other*remaining:
            return [x*.25 for x in current], remaining*.0625
    if remaining < .57*energy:
        return current, remaining
    return residual, energy
