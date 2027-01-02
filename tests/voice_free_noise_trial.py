"""Offline comparison of free-listening segmentation. No ASR, devices or game.

python -I -B -X utf8 tests/voice_free_noise_trial.py
python -I -B -X utf8 tests/voice_free_noise_trial.py --corpus build/v33-qa/corpus

The default positive controls are modulated tones. --corpus uses the
synthetic Mandarin set from tests/voice_compare_v33.py prepare instead.
No other WAVs are scanned. "complete" counts cases with exactly the
expected segments and intact reference spans (zero ends for noise).
"starts" counts detections independently of delivery. This measures
neither transcription accuracy nor command execution.
"""
import argparse
from array import array
from collections import Counter, defaultdict
import json
from math import cos, pi, sin
from pathlib import Path
from random import Random
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from voice.capture import FRAME_BYTES, FRAME_MS, RATE, Segmenter, _rms
from voice_v33 import corpus


def quiet(ms):
    return bytes(FRAME_BYTES * (ms // FRAME_MS))


def gain(pcm, factor):
    return array("h", (round(x * factor) for x in array("h", pcm))).tobytes()


def active(pcm):
    """Fix the reference before lowering its level or adding interference."""
    above = [i for i in range(0, len(pcm), FRAME_BYTES)
             if _rms(pcm[i:i + FRAME_BYTES]) >= 400]
    return pcm[above[0]:above[-1] + FRAME_BYTES]


def pulse(ms):
    # A changing pitch and envelope exercise the gate even without a corpus.
    samples = array("h")
    for n in range(ms * RATE // 1000):
        t = n / RATE
        phase = 2 * pi * (185 * t + 45 * t * t)
        samples.append(round((2000 - 850 * cos(10 * pi * t)) *
                             (sin(phase) + .35 * sin(3 * phase))))
    return samples.tobytes()


def tone(hz, peak, harmonic=0):
    angles = (2 * pi * hz * n / RATE for n in range(RATE))
    return array("h", (round(peak * (sin(a) + harmonic * sin(2 * a))) for a in angles)).tobytes()


def random_tones():
    rng = Random(3321)
    tones = [(rng.uniform(80, 2200), rng.uniform(0, 2 * pi)) for _ in range(8)]
    return array("h", (round(250 * sum(sin(2 * pi * f * n / RATE + phase) for f, phase in tones))
                       for n in range(RATE))).tobytes()


def cases(clips):
    """Yield group, continuous input, and required spans in separate end events."""
    for name in corpus.CONTROLS:
        pcm = corpus.noise(name)
        for scale in ((1,) if name == "silence" else (.7, 1, 1.5)):
            yield name, gain(pcm, scale) + quiet(1000), ()

    # Stable hum or a beep also has a pitch. Test both sides of the old
    # threshold, including a burst as short as one spoken syllable.
    for hz in (50, 115, 1000):
        for peak in (290, 900):
            pcm = tone(hz, peak)
            for ms in (160, 1000):
                yield f"tone_{ms}ms", pcm[:ms * RATE * 2 // 1000] + quiet(1000), ()
    for hz in (115, 240):
        for harmonic in (.06, .15, .30):
            yield "second_harmonic", tone(hz, 290, harmonic) + quiet(1000), ()
    yield "random_tones", random_tones() + quiet(1000), ()

    for c in clips:
        if c.group in ("base", "extended", "mixed"):
            group = "mixed" if c.group == "mixed" else "clean"
            yield group, c.pcm + quiet(1000), (active(c.pcm),)

    if clips:
        by_key = {c.key: c.pcm for c in clips}
        short = [by_key[k] for k in ("stop", "lock", "heal", "recall", "negative")]
    else:
        short = [pulse(ms) for ms in (160, 240, 360, 480, 600)]
        for pcm in short:
            yield "pulse", pcm + quiet(1000), (active(pcm),)

    # Keep background noise before, during and after speech. Never force an end
    # with silence. Nine seconds exceeds the segmenter's eight-second limit.
    backgrounds = {"fan": corpus.noise("fan", 13 * RATE), "hum": tone(115, 290) * 13}
    for pcm in short:
        span = active(pcm)
        for db in (-1, -6, -12):
            scale = 10 ** (db / 20)
            yield f"quiet_{db}dB", gain(pcm, scale) + quiet(1000), (gain(span, scale),)
        start = 9 * RATE * 2
        end = start + len(span)
        for name, bg in backgrounds.items():
            samples = zip(array("h", span), array("h", bg[start:end]), strict=True)
            target = array("h", (max(-32768, min(32767, x + y)) for x, y in samples)).tobytes()
            yield f"continuous_{name}", bg[:start] + target + bg[end:], (target,)

    # Both parts must survive. A single late segment containing only the
    # second part does not count as successful joining.
    for a, b in zip(short, short[1:]):
        first, second = active(a), active(b)
        for gap in (420, 660, 1000):
            pair = first + quiet(gap) + second
            want = (pair,) if gap < 800 else (first, second)
            yield f"pause_{gap}ms", pair + quiet(1000), want


def replay(pcm, expected, *, free, silence_ms):
    gate = Segmenter("open", hands_free=True, silence_ms=silence_ms, free=free)
    events = Counter()
    chunks = []
    for i in range(0, len(pcm), FRAME_BYTES):
        for kind, data in gate.feed(pcm[i:i + FRAME_BYTES]):
            events[kind] += 1
            if kind == "end":
                chunks.append(data)
    complete = len(chunks) == len(expected) and all(
        span in data for span, data in zip(expected, chunks))
    return dict(cases=1, complete=int(complete), starts=events["start"], ends=len(chunks),
                rejected=events["noise"], aborted=events["abort"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--corpus", type=Path, help="validated synthetic V3.3 corpus directory")
    args = parser.parse_args()
    if sys.byteorder != "little":
        parser.error("little-endian PCM required")
    clips = corpus.read(args.corpus) if args.corpus else []
    summary = defaultdict(lambda: defaultdict(Counter))
    for group, pcm, expected in cases(clips):
        # Isolate the effect of the longer endpoint from the noise filter.
        for free, ms in ((False, 560), (True, 560), (True, 800)):
            mode = ("free" if free else "old") + f"_{ms}"
            summary[group][mode].update(replay(pcm, expected, free=free, silence_ms=ms))
    source = corpus.manifest(clips)["digest"] if clips else "tones"
    print(json.dumps(dict(source=source, groups=summary)))


if __name__ == "__main__":
    main()
