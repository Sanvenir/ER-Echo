"""Build and validate a frozen, synthetic 16 kHz PTT corpus, without a device."""
from array import array
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
from random import Random
import sys
import wave

from voice.capture import FRAME_BYTES, RATE, Segmenter
from voice.live import read_wave

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/voice"
LIMIT = 72
SECONDS = 300
EXTRA = {
    "follow": "二号跟着我",
    "right": "去右边一点",
    "hold": "在我右边等我",
    "lure": "我去引怪，你绕到右边等我",
    "left": "三号去我左侧三米",
    "back": "四号在我右后方跟着我",
    "heal_two": "二号治疗我",
    "review": "你刚才为什么没奶我",
    "named": "小岚二号回来",
    "named_stop": "小岚，二号别回来",
    "deny": "三号不要跟着我",
    "deny_heal": "五号先别给我加血",
    "deny_attack": "六号不要打这个",
    "deny_hold": "七号不要去右边",
    "false_quote": "他说八号回来，我没让你回来",
    "change_late": "九号回来，不对，十号回来",
    "change_attack": "二号打这个，不对，回来",
    "change_left": "先去左边，算了，去右边",
    "two_slots": "一号和三号保护我",
    "rest": "我们去前面的赐福休息一下吧",
    "ash": "这个战灰和骨灰有什么区别",
    "code": "你还记得桂花糕代表什么吗",
    "path": "你觉得这条路安全吗",
    "long": "我先去前面看看，如果桥上有人，你就留在这里等我，别跟过来",
}
PAIRS = ("recall", "negative", "group", "right", "heal_two", "corrected", "deny_attack", "path")
CONTROLS = ("silence", "fan", "wind", "taps")
QUIET = {"negative", "other", "quoted_stop", "negated_stop", "conditional", "named_stop",
         "deny", "deny_heal", "deny_attack", "deny_hold", "false_quote", "review", "long"}


@dataclass(frozen=True)
class Clip:
    key: str
    ref: str
    group: str
    pcm: bytes
    gate: bool = True

    @property
    def source(self):
        return self.key.removeprefix("mix_")

    def info(self):
        return dict(key=self.key, ref=self.ref, group=self.group, gate=self.gate,
                    ms=len(self.pcm) * 1000 // (RATE * 2), sha256=sha(self.pcm))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def definitions():
    for part in ("samples", "context"):
        for k, v in json.loads((FIXTURES / (part + ".json")).read_text("utf8")).items():
            yield k, v, "base"
    for k, v in EXTRA.items():
        yield k, v, "extended"
    for k in PAIRS:
        yield "mix_" + k, "", "mixed"
    for k in CONTROLS:
        yield k, "", "control"


def trailing_cut(pcm):
    """Byte offset just after the last 20 ms frame at or above the default energy threshold."""
    return max(i + FRAME_BYTES for i in range(0, len(pcm), FRAME_BYTES)
               if sum(x*x for x in array("h", pcm[i:i+FRAME_BYTES])) >= (FRAME_BYTES // 2) * 400**2)


def segment(pcm, *, quick=False):
    frames = [pcm[i:i+FRAME_BYTES].ljust(FRAME_BYTES, b"\0") for i in range(0, len(pcm), FRAME_BYTES)]
    if quick:
        end = trailing_cut(pcm) // FRAME_BYTES
        frames = (frames + [bytes(FRAME_BYTES)] * 4)[:end+4]
    gate = Segmenter("ptt")
    events = []
    for frame in frames:
        events.extend(gate.feed(frame, pressed=True))
    events.extend(gate.feed(bytes(FRAME_BYTES)))
    return events[1][1] if [k for k, _ in events] == ["start", "end"] else None


def release_pairs(clips):
    """Local sensitivity check. Preserve the waveform through the first 80 ms of tail."""
    for i, c in enumerate(clips):
        if c.group not in ("base", "extended"):
            continue
        end = trailing_cut(c.pcm) + 4*FRAME_BYTES
        retained = c.pcm[:end].ljust(end, b"\0")
        # Alternate presentation order to balance transient load.
        for tail in ((80, 720) if i % 2 == 0 else (720, 80)):
            yield Clip(f"{c.key}-{tail}", c.ref, c.group, retained + bytes(32*(tail-80)))


def noise(kind, size=2 * RATE):
    rng = Random(3321)
    samples = array("h")
    prev = 0
    for n in range(size):
        t = n / RATE
        prev = .92 * prev + rng.uniform(-1, 1)
        if kind == "fan":
            value = 710 * math.sin(2 * math.pi * 115*t) + prev * 170
        elif kind == "wind":
            value = prev * (530 + 240 * math.sin(7*t))
        elif kind == "taps":
            value = 5400 * math.exp(-115 * (t % .25)) * rng.uniform(-1, 1)
        elif kind == "silence":
            value = 0
        else:
            raise ValueError("unknown control")
        samples.append(round(value))
    return samples.tobytes()


def mix(primary, background, snr_db):
    """RMS ratio over the entire paired utterance. Scale both if needed to avoid clipping."""
    a, b = array("h", primary), array("h", background)
    b = (b * (len(a)//len(b) + 1))[:len(a)]
    level = math.sqrt(sum(x*x for x in a) / sum(y*y for y in b)) * 10**(-snr_db/20)
    samples = [x + y*level for x, y in zip(a, b)]
    scale = min(1, 32000 / max(1, max(map(abs, samples))))
    return array("h", (round(scale*x) for x in samples)).tobytes()


async def generate():
    from voice.render import SapiSynth
    if sys.byteorder != "little":
        raise RuntimeError("little endian PCM required")
    synth = SapiSynth()
    clips = {}
    try:
        for k, ref, group in definitions():
            gate = True
            if group == "control":
                pcm = noise(k)
                gate = segment(pcm) is not None
            elif group == "mixed":
                source = clips[k.removeprefix("mix_")]
                ref = source.ref
                # Mix after segmentation to hold the start and end frames constant.
                bg = noise("wind") if source.key in PAIRS[:4] else clips["game"].pcm
                pcm = mix(source.pcm, bg, 6)
                gate = segment(pcm) is not None
            else:
                raw = await synth.synthesize(ref, voice=None, rate=1, volume=100, mood="neutral")
                pcm = segment(raw, quick=group == "extended")
                if not pcm:
                    raise ValueError("gate rejected synthetic sample " + k)
            clips[k] = Clip(k, ref, group, pcm, gate)
    finally:
        await synth.close()
    return list(clips.values())


def manifest(clips):
    rows = [c.info() for c in clips]
    digest = sha(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("ascii"))
    return dict(version=1, digest=digest, clips=rows, ms=sum(c["ms"] for c in rows))


def write(folder, clips):
    folder.mkdir(parents=True, exist_ok=False)
    for clip in clips:
        with wave.open(str(folder / (clip.key + ".wav")), "wb") as fp:
            fp.setparams((1, 2, RATE, 0, "NONE", "NONE"))
            fp.writeframes(clip.pcm)
    (folder / "manifest.json").write_text(json.dumps(manifest(clips), ensure_ascii=False, indent=2), "utf8")


def read(folder):
    """Never enumerate arbitrary files for inference. Read exactly the named cases."""
    info = json.loads((folder / "manifest.json").read_text("utf8"))
    clips = {}
    for k, ref, group in definitions():
        if group == "mixed":
            ref = clips[k.removeprefix("mix_")].ref
        pcm = read_wave(folder / (k + ".wav"))
        if len(pcm) % FRAME_BYTES:
            raise ValueError("incomplete PCM frame")
        gate = segment(pcm) is not None if group in ("control", "mixed") else True
        clips[k] = Clip(k, ref, group, pcm, gate)
    items = list(clips.values())
    if len(items) != LIMIT or manifest(items) != info or info["ms"] > SECONDS * 1000:
        raise ValueError("corpus changed or exceeds test limits")
    return items
