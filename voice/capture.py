"""WinMM microphone, push-to-talk and a reusable 16 kHz energy gate.

All input is local. Importing this module never opens a device. Only the
capture thread owns WinMM buffers. The consumer must check generation again
when an event is delivered and when an asynchronous recognition completes.
"""
from collections import deque
import ctypes as c
from functools import cache
from math import isqrt
import struct
import threading
from time import perf_counter


RATE = 16_000
FRAME_MS = 20
FRAME_BYTES = RATE * FRAME_MS // 1000 * 2
_PCM = struct.Struct(f"<{FRAME_BYTES // 2}h")


def _rms(pcm):
    return isqrt(sum(n * n for n in _PCM.unpack(pcm)) // (FRAME_BYTES // 2))


def _single_tone(samples):
    """A sine satisfies x[t-k] + x[t+k] = 2 cos(w k) x[t].

    A lag of 11 samples also separates bass harmonics at 16 kHz. Keep
    degenerate fits and plausible mixtures. Only very small residuals
    (under 0.1% of the energy) indicate a single electrical tone.
    """
    center = samples[11:-11]
    sides = [a + b for a, b in zip(samples, samples[22:])]
    power = sum(x * x for x in center)
    cross = sum(x * y for x, y in zip(center, sides))
    residual = power * sum(y * y for y in sides) - cross * cross
    return abs(cross) < 2 * power and 1000 * residual < power * power


def _periodic(pcm):
    """Look for repeating detail in a 20 ms frame, not just a loud low hum.

    Average triples, then difference adjacent groups to de-emphasize bass.
    Search the equivalent of 76–444 Hz at this lower rate. Only the detector
    uses the reduced signal. Never filter or resample the recognizer's input.
    """
    samples = _PCM.unpack(pcm)
    groups = [a + b + c for a, b, c in zip(samples[::3], samples[1::3], samples[2::3])]
    detail = [b - a for a, b in zip(groups, groups[1:])]
    energy = [0]
    for x in detail:
        energy.append(energy[-1] + x * x)
    for lag in range(12, 71):
        cross = sum(a * b for a, b in zip(detail, detail[lag:]))
        # Normalized autocorrelation > .60, using only the overlapping samples.
        if cross > 0 and 25 * cross * cross > 9 * energy[-1 - lag] * (energy[-1] - energy[lag]):
            return not _single_tone(samples)
    return False


class _FreeGate:
    """Track local background energy separately from the current speech clip."""

    def __init__(self, base):
        self.base = base
        self.floor = 0
        self.recent = deque(maxlen=15)
        self.clear()

    def clear(self):
        self.peak = self.periodic = 0
        self.weakest = 32768
        self.threshold = self.base
        self.background = self.floor

    def feed(self, pcm, level):
        # A quiet but periodic syllable may be well below the normal onset
        # level. Require additional headroom when the room is already loud.
        soft = max(1, self.base // 4)
        periodic = level >= soft and _periodic(pcm)
        self.recent.append((level, periodic))
        if len(self.recent) == self.recent.maxlen:
            levels = sorted(n for n, _ in self.recent)
            # Learn from the last 300 ms even *during* a false start or
            # overrun, otherwise a continuous fan can pin the gate forever.
            steady = levels[0] * 6 >= levels[-1] * 5
            if steady or sum(v for _, v in self.recent) <= 1 or levels[7] < self.floor:
                self.floor = levels[7]

        threshold = max(self.base, self.floor * 3 // 2)
        if periodic:
            # Once a syllable rises above the floor keep a little hysteresis
            # for its softer ending, without relaxing the onset criterion.
            margin = 11 if self.periodic else 12
            threshold = min(threshold, max(soft, self.floor * margin // 10))
        self.background = max(self.background, self.floor)
        if level < threshold:
            return False
        if level > self.peak:
            self.peak = level
            self.threshold = threshold
        self.weakest = min(self.weakest, level)
        self.periodic += periodic
        return True

    def result(self, active):
        # Don't send a string of aperiodic impacts or broadband noise for
        # transcription. A brief vowel gets the same test as a whole sentence.
        # A fixed-pitch hum can carry several harmonics. Require an envelope
        # change too, particularly for clips entirely below the normal gate.
        if self.peak < self.base:
            speech = self.periodic >= 4 and self.peak * 2 > self.weakest * 3
        else:
            speech = self.periodic >= 2 and self.peak * 5 > self.weakest * 6
        kind = "quality" if speech else "noise"
        return kind, dict(active_ms=active * FRAME_MS, periodic_ms=self.periodic * FRAME_MS,
                          floor_rms=self.background, peak_rms=self.peak, threshold=self.threshold)


class Segmenter:
    """Feed one 20 ms signed little-endian mono frame at a time.

    Only an end event carries audio. An overlong utterance must never be
    split into an apparently valid command and an unrelated tail.
    """

    def __init__(self, mode, *, threshold=400, silence_ms=260, max_ms=8000,
                 hands_free=False, free=False):
        if (mode not in ("ptt", "open", "wake") or type(hands_free) is not bool
                or hands_free and mode == "ptt" or type(free) is not bool
                or free and (mode != "open" or not hands_free)):
            raise ValueError("capture mode")
        if (type(threshold) is not int or not 1 <= threshold <= 32767
                or type(silence_ms) is not int or not 60 <= silence_ms <= 2000
                or type(max_ms) is not int or not 200 <= max_ms <= 30000
                or silence_ms >= max_ms):
            raise ValueError("capture settings")
        self.ptt = mode == "ptt"
        # Automatic starts can interrupt a spoken reply. Require 100 ms of
        # consecutive activity and 120 ms total before sending a hands-free clip.
        self._onset = 5 if hands_free else 3
        self._minimum = 6 if hands_free else 4
        self.threshold = threshold
        self.frame_rms = 0
        self._gap = (silence_ms + FRAME_MS - 1) // FRAME_MS
        self._limit = max_ms // FRAME_MS
        self._free = _FreeGate(threshold) if free else None
        # A faint first word (in particular a negation) can fail the onset
        # test. Retain it across a pause shorter than the endpoint interval.
        self._pre = deque(maxlen=min(self._limit, self._gap + 8) if free else 8)
        self._audio = bytearray()
        self._blocked = False
        self._silence = 0
        self._loud = self._quiet = 0

    def _clear(self):
        self._audio.clear()
        self._pre.clear()
        self._silence = 0
        self._loud = self._quiet = 0
        if self._free:
            self._free.clear()

    def reset(self):
        """Discard even a valid prefix. Wait for release or silence to rearm."""
        events = [("abort", b"")] if self._audio else []
        self._clear()
        if self._free:
            self._free = _FreeGate(self.threshold)
        self._blocked = True
        return events

    def _finish(self):
        events = []
        if self._audio:
            if self._loud < self._minimum:
                events.append(("abort", b""))
            else:
                if self._free:
                    events.append(self._free.result(self._loud))
                if not events or events[-1][0] != "noise":
                    events.append(("end", bytes(self._audio)))
        self._clear()
        return events

    def feed(self, pcm, *, pressed=False):
        if type(pcm) is not bytes or len(pcm) != FRAME_BYTES or type(pressed) is not bool:
            self.reset()
            raise ValueError("expected a 20 ms PCM16 frame and a boolean key state")
        if self.ptt and not pressed:
            self.frame_rms = 0
            self._blocked = False
            return self._finish()

        # Integer RMS has exactly the same cutoff as comparing squared energy
        # with an integer threshold. Reuse this measurement for the PTT meter.
        self.frame_rms = _rms(pcm)
        loud = (self._free.feed(pcm, self.frame_rms) if self._free
                else self.frame_rms >= self.threshold)
        self._quiet = 0 if loud else self._quiet + 1
        if self._blocked:
            if not self.ptt and self._quiet >= self._gap:
                self._blocked = False
                self._clear()
            return []

        if not self._audio:
            # Keep earlier consonants, but never pre-roll before a PTT press.
            self._pre.append(pcm)
            if self._free:
                if not loud:
                    self._free.clear()
                self._silence = self._silence + 1 if self.frame_rms < max(1, self.threshold // 4) else 0
                if self._silence >= self._gap:
                    while len(self._pre) > 3:
                        self._pre.popleft()
            self._loud = self._loud + 1 if loud else 0
            if self._loud < self._onset:
                return []
            self._audio.extend(b"".join(self._pre))
            self._pre.clear()
            return [("start", b"")]

        if len(self._audio) >= self._limit * FRAME_BYTES:
            return self.reset()
        self._audio.extend(pcm)
        self._loud += loud
        if not self.ptt and self._quiet >= self._gap:
            return self._finish()
        return []


class _PttMeter:
    """Aggregate only held frames. A cancelled stream discards the entire meter."""

    def __init__(self, gate):
        self.gate = gate
        self.held_ms = self.active_ms = 0
        self.peak = self.raw_peak = 0
        self.overrun = False

    def update(self, held, raw_rms, events):
        outcome = ""
        if held:
            if self.gate._blocked and not self.held_ms:
                # An old press surviving a restart cannot start a new utterance.
                return None
            if self.held_ms % 100 == 0:
                self.peak = self.raw_peak = 0
            level = self.gate.frame_rms
            self.peak = max(self.peak, level)
            self.raw_peak = max(self.raw_peak, level if raw_rms is None else raw_rms)
            self.held_ms += FRAME_MS
            if level >= self.gate.threshold:
                self.active_ms += FRAME_MS
            if events and events[0][0] == "abort":
                self.overrun = True
            if self.held_ms != FRAME_MS and self.held_ms % 100:
                return None
            phase = "pressed" if self.held_ms == FRAME_MS else "held"
        elif self.held_ms:
            phase = "released"
            if self.overrun:
                outcome = "too_long"
            elif events:
                outcome = "submitted" if events[0][0] == "end" else "short"
            else:
                outcome = "quiet"
        else:
            return None
        data = dict(phase=phase, peak=self.peak, raw_peak=self.raw_peak,
                    threshold=self.gate.threshold, held_ms=self.held_ms,
                    active_ms=self.active_ms, outcome=outcome)
        if not held:
            self.held_ms = self.active_ms = 0
            self.overrun = False
        return data


_VK = {f"f{i}": 0x6f + i for i in range(1, 25)}
_VK.update({ch.lower(): ord(ch) for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"})
_VK.update(space=32, tab=9, shift=16, ctrl=17, alt=18,
           mouse1=1, mouse2=2, mouse3=4, mouse4=5, mouse5=6)
_PAD = {"up": 1, "down": 2, "left": 4, "right": 8, "start": 16, "back": 32,
        "ls": 64, "rs": 128, "lb": 256, "rb": 512, "a": 4096, "b": 8192,
        "x": 16384, "y": 32768}


def validate_key(key):
    if isinstance(key, str) and key.isascii():
        key = key.strip().lower()
        if key in _VK:
            return key
        parts = key.split(":")
        if (parts[0] == "xinput" and parts[-1] in _PAD
                and (len(parts) == 2 or len(parts) == 3 and parts[1] in ("0", "1", "2", "3"))):
            # Normalize aliases when comparing the talk and mute keys.
            return f"xinput:{parts[-1]}" if parts[1] == "0" else key
    raise ValueError("invalid key")


def _system(name):
    if not hasattr(c, "WinDLL"):
        raise OSError("Windows required")
    # Never search arbitrary DLLs in the installation or current directory.
    return c.WinDLL(name, winmode=0x800, use_last_error=True)


def _signature(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes = args
    fn.restype = result
    return fn


@cache
def _keyboard():
    return _signature(_system("user32"), "GetAsyncKeyState", c.c_short, c.c_int)


@cache
def _gamepad():
    try:
        dll = _system("xinput1_4")
    except OSError:
        dll = _system("xinput9_1_0")
    return _signature(dll, "XInputGetState", c.c_uint32, c.c_uint32, c.c_void_p)


def pressed(key):
    key = validate_key(key)
    if key in _VK:
        return bool(_keyboard()(_VK[key]) & 0x8000)
    parts = key.split(":")
    # XINPUT_STATE is a DWORD sequence number followed by XINPUT_GAMEPAD.
    state = c.create_string_buffer(16)
    rc = _gamepad()(int(parts[1]) if len(parts) == 3 else 0, state)
    if rc:
        # A controller disconnect must not finalize a half-spoken order.
        raise OSError(rc, "XInput controller unavailable")
    return bool(struct.unpack_from("<H", state, 4)[0] & _PAD[parts[-1]])


_U16, _U32, _PTR, _WORD = c.c_uint16, c.c_uint32, c.c_void_p, c.c_size_t


class _Caps(c.Structure):
    _fields_ = [("manufacturer", _U16), ("product", _U16), ("version", _U32),
                ("name", c.c_wchar * 32), ("formats", _U32), ("channels", _U16),
                ("reserved", _U16)]


class _Format(c.Structure):
    _pack_ = 1
    _fields_ = [("tag", _U16), ("channels", _U16), ("rate", _U32),
                ("byte_rate", _U32), ("alignment", _U16), ("bits", _U16),
                ("extra", _U16)]


class _Header(c.Structure):
    _fields_ = [("data", _PTR), ("size", _U32), ("recorded", _U32),
                ("user", _WORD), ("flags", _U32), ("loops", _U32),
                ("next", _PTR), ("reserved", _WORD)]


@cache
def _winmm():
    mm = _system("winmm")
    _signature(mm, "waveInGetNumDevs", _U32)
    _signature(mm, "waveInGetDevCapsW", _U32, _WORD, c.POINTER(_Caps), _U32)
    _signature(mm, "waveInOpen", _U32, c.POINTER(_PTR), _U32, c.POINTER(_Format),
               _WORD, _WORD, _U32)
    for method in ("waveInPrepareHeader", "waveInAddBuffer", "waveInUnprepareHeader"):
        _signature(mm, method, _U32, _PTR, c.POINTER(_Header), _U32)
    for method in ("waveInStart", "waveInReset", "waveInClose"):
        _signature(mm, method, _U32, _PTR)
    return mm


@cache
def _kernel():
    k = _system("kernel32")
    _signature(k, "CreateEventW", _PTR, _PTR, c.c_int, c.c_int, c.c_wchar_p)
    _signature(k, "WaitForSingleObject", _U32, _PTR, _U32)
    _signature(k, "CloseHandle", c.c_int, _PTR)
    return k


def _check(rc, method):
    if rc:
        raise OSError(rc, method)


def _device_id(value):
    if value is not None and (type(value) is not int or not 0 <= value < 0xffffffff):
        raise ValueError("device id")
    return value


def _name(index):
    caps = _Caps()
    _check(_winmm().waveInGetDevCapsW(index, c.byref(caps), c.sizeof(caps)),
           "waveInGetDevCapsW")
    return caps.name


def devices():
    """List WinMM hardware IDs without opening or recording from them."""
    result = []
    for i in range(_winmm().waveInGetNumDevs()):
        try:
            result.append({"id": i, "name": _name(i)})
        except OSError:
            # Hot unplug between enumeration and capability query.
            continue
    return result


class Microphone:
    """Blocking WinMM stream. One owner must perform open, read and close."""
    _COUNT = 10
    _DONE = 1

    def __init__(self, device=None, *, key=None):
        self.device = _device_id(device)
        self.key = validate_key(key) if key is not None else None
        self._handle = _PTR()
        self._event = None
        self._buffers = []
        self._cursor = 0

    def _queue(self, h):
        h.flags &= ~self._DONE
        h.recorded = 0
        _check(_winmm().waveInAddBuffer(self._handle, c.byref(h), c.sizeof(h)), "waveInAddBuffer")

    def __enter__(self):
        if self._event:
            raise RuntimeError("already open")
        mm = _winmm()
        kernel = _kernel()
        self._event = kernel.CreateEventW(None, False, False, None)
        if not self._event:
            raise c.WinError(c.get_last_error())
        try:
            fmt = _Format(1, 1, RATE, RATE * 2, 2, 16, 0)
            index = 0xffffffff if self.device is None else self.device
            _check(mm.waveInOpen(c.byref(self._handle), index, c.byref(fmt),
                                 self._event, 0, 0x50000), "waveInOpen")  # CALLBACK_EVENT
            for _ in range(self._COUNT):
                data = c.create_string_buffer(FRAME_BYTES)
                h = _Header(c.addressof(data), FRAME_BYTES)
                _check(mm.waveInPrepareHeader(self._handle, c.byref(h), c.sizeof(h)),
                       "waveInPrepareHeader")
                self._buffers.append((h, data))
                self._queue(h)
            self._cursor = 0
            _check(mm.waveInStart(self._handle), "waveInStart")
            return self
        except BaseException:
            self.close()
            raise

    def read(self, cancel=None):
        if not self._handle:
            raise OSError("microphone closed")
        h, data = self._buffers[self._cursor]
        deadline = perf_counter() + 1.0
        while True:
            if cancel is not None and cancel.is_set():
                raise InterruptedError("capture stopped")
            if h.flags & self._DONE:
                break
            if perf_counter() >= deadline:
                raise TimeoutError("no audio frames")
            if _kernel().WaitForSingleObject(self._event, 40) not in (0, 258):
                raise OSError("capture wait failed")
        # Do not issue commands from a partial buffer or a delayed backlog.
        ahead = self._buffers[(self._cursor + 6) % self._COUNT][0]
        if h.recorded != FRAME_BYTES or ahead.flags & self._DONE:
            raise OSError("audio discontinuity")
        held = self.key is not None and pressed(self.key)
        pcm = data.raw
        self._queue(h)
        self._cursor = (self._cursor + 1) % self._COUNT
        return pcm, held

    def close(self):
        if not self._event:
            return
        mm = _winmm()
        if self._handle:
            mm.waveInReset(self._handle)
            for h, _ in self._buffers:
                mm.waveInUnprepareHeader(self._handle, c.byref(h), c.sizeof(h))
            mm.waveInClose(self._handle)
            self._handle = _PTR()
        _kernel().CloseHandle(self._event)
        self._event = None
        self._buffers.clear()

    def __exit__(self, *args):
        self.close()


class Capture:
    """One worker thread, no ASR or file I/O.

    callback(generation, kind, data, at_ms) must return promptly. Use a
    thread-safe loop handoff. Control methods only request changes; never
    wait for native calls or callbacks on the event loop. Opt-in PTT
    diagnostics carry only levels, durations, the threshold and segment status.
    """
    def __init__(self, mode, callback, *, device=None, key="F3", threshold=400,
                 silence_ms=260, max_ms=8000, frame_filter=None, fresh_start=False,
                 diagnostics=False, hands_free=False, free=False):
        if type(diagnostics) is not bool:
            raise ValueError("diagnostics")
        settings = dict(threshold=threshold, silence_ms=silence_ms, max_ms=max_ms)
        self._segmenter = Segmenter(mode, **settings, hands_free=hands_free, free=free)
        self._manual = Segmenter("ptt", **settings) if hands_free else None
        self._diagnostics = diagnostics and (self._segmenter.ptt or hands_free)
        if fresh_start:
            # A mode/role switch cannot turn the tail of an earlier utterance
            # into a new order. Wait for silence or release before rearming.
            self._segmenter.reset()
        self._callback = callback
        self._filter = frame_filter
        self._key = validate_key(key) if mode == "ptt" or hands_free else None
        self._cv = threading.Condition()
        self._cancel = threading.Event()
        self._worker = threading.Thread(target=self._run, name="echo-mic", daemon=True)
        self._generation = 0
        self._status = "idle"
        self._muted = self._offline = False
        self._device = _device_id(device)
        self._name = None

    @property
    def status(self):
        return self._status

    @property
    def generation(self):
        return self._generation

    @property
    def muted(self):
        return self._muted

    @property
    def device(self):
        return self._device

    def _change(self, status=None):
        self._generation += 1
        self._cancel.set()
        self._cancel = threading.Event()
        self._status = status or ("muted" if self._muted else "offline" if self._offline else "opening")
        self._cv.notify_all()

    def start(self):
        with self._cv:
            if self._status != "idle":
                raise RuntimeError("capture already started or closed")
            self._change()
            self._worker.start()

    def set_muted(self, muted):
        if type(muted) is not bool:
            raise ValueError("mute state")
        with self._cv:
            if self._status != "closed" and self._muted != muted:
                self._muted = muted
                if self._status != "idle":
                    self._change()

    def switch(self, device):
        with self._cv:
            if self._status == "closed":
                return
            self._device = _device_id(device)
            self._name = None
            self._offline = False
            if self._status != "idle":
                self._change()

    def resume(self):
        with self._cv:
            if self._offline and self._status != "closed":
                self._offline = False
                self._change()

    def close(self):
        with self._cv:
            if self._status != "closed":
                self._change("closed")

    def wait_closed(self, timeout=None):
        if self._worker.ident is not None:
            self._worker.join(timeout)
        return not self._worker.is_alive()

    def _emit(self, generation, kind, data=b""):
        if generation == self._generation:
            self._callback(generation, kind, data, int(perf_counter() * 1000))

    def _stream(self, gen, device, cancel):
        name = _name(device) if device is not None else None
        with self._cv:
            if cancel.is_set():
                return
            if self._name is not None and self._name != name:
                # Numbered devices can be reassigned on unplug. Require switch().
                raise OSError("device changed")
            self._name = name
        if gen != 1:
            self._segmenter.reset()
        manual = self._manual
        was_held = False
        if manual:
            manual.reset()  # A press already held across a mode/device change is not fresh.
        meter = _PttMeter(manual or self._segmenter) if self._diagnostics else None
        with Microphone(device, key=self._key) as mic:
            with self._cv:
                if cancel.is_set():
                    return
                self._status = "recording"
            self._emit(gen, "recording")
            check_at = perf_counter() + 0.5
            while not cancel.is_set():
                pcm, held = mic.read(cancel)
                if cancel.is_set():
                    return
                if device is not None and perf_counter() >= check_at:
                    if _name(device) != name:
                        raise OSError("device changed")
                    check_at = perf_counter() + 0.5
                raw_rms = None
                if self._filter and (not self._segmenter.ptt or held):
                    if meter and held:
                        raw_rms = _rms(pcm)
                    pcm = self._filter(pcm, int(perf_counter() * 1000))
                override = manual is not None and (held or was_held)
                if manual:
                    if held and not was_held:
                        # Discard a partial automatic turn and block its tail
                        # until a full gap after release. Only held PCM is PTT.
                        self._segmenter.reset()
                        self._emit(gen, "ptt_down")
                    was_held = held
                    pressed_events = manual.feed(pcm, pressed=held)
                events = pressed_events if override else self._segmenter.feed(pcm, pressed=held)
                if meter and (sample := meter.update(held, raw_rms, events)):
                    self._emit(gen, "ptt", sample)
                for kind, data in events:
                    self._emit(gen, "ptt_start" if override and kind == "start" else kind, data)

    def _run(self):
        gen = 0
        try:
            while True:
                with self._cv:
                    self._cv.wait_for(lambda: gen != self._generation)
                    gen, state = self._generation, self._status
                    device, cancel = self._device, self._cancel
                self._emit(gen, state)
                if state == "closed":
                    return
                if state != "opening":
                    continue
                try:
                    self._stream(gen, device, cancel)
                except OSError:
                    with self._cv:
                        if gen == self._generation:
                            self._offline = True
                            self._change()
                finally:
                    self._segmenter.reset()
                    if self._manual:
                        self._manual.reset()
        finally:
            self.close()
