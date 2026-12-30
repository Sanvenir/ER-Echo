"""Synthetic PCM and fake WinMM only. Never call the physical microphone."""
import ctypes as c
from queue import Empty, Queue
import struct
from threading import Event
import unittest
from unittest.mock import patch

from voice import capture as v


QUIET = bytes(v.FRAME_BYTES)
LOUD = struct.pack("<hh", 2000, -2000) * (v.FRAME_BYTES // 4)


def send(gate, *blocks, pressed=False):
    return [event for count, chunk in blocks for _ in range(count)
            for event in gate.feed(chunk, pressed=pressed)]


class Segmentation(unittest.TestCase):
    def test_20ms_pcm_and_config(self):
        self.assertEqual((v.RATE, v.FRAME_MS, v.FRAME_BYTES), (16_000, 20, 640))
        for config in ({"mode": "text"}, {"threshold": 0}, {"threshold": True},
                       {"silence_ms": 30}, {"max_ms": 80}, {"silence_ms": 300, "max_ms": 300}):
            with self.assertRaises(ValueError):
                v.Segmenter(**{"mode": "wake", **config})

    def test_open_and_wake_split_only_at_full_gap(self):
        for mode in ("open", "wake"):
            gate = v.Segmenter(mode)
            self.assertEqual(send(gate, (100, QUIET), (4, LOUD), (12, QUIET)), [("start", b"")])
            audio = QUIET * 5 + LOUD * 4 + QUIET * 12 + LOUD * 10 + QUIET * 13
            self.assertEqual(send(gate, (10, LOUD), (13, QUIET)), [("end", audio)])
            self.assertEqual(send(gate, (6, LOUD), (13, QUIET)),
                             [("start", b""), ("end", LOUD * 6 + QUIET * 13)])

    def test_click_and_short_noise_and_threshold(self):
        gate = v.Segmenter("open")
        self.assertEqual(send(gate, (2, LOUD), (30, QUIET)), [])
        self.assertEqual(send(gate, (3, LOUD), (30, QUIET)),
                         [("start", b""), ("abort", b"")])
        self.assertEqual(send(v.Segmenter("open", threshold=2001), (200, LOUD)), [])
        self.assertEqual(send(v.Segmenter("open", threshold=2000), (3, LOUD)), [("start", b"")])

    def test_ptt_keeps_internal_pause_and_excludes_unpressed_frames(self):
        gate = v.Segmenter("ptt")
        self.assertEqual(send(gate, (50, LOUD)), [])
        self.assertEqual(send(gate, (4, LOUD), (35, QUIET), (10, LOUD), pressed=True),
                         [("start", b"")])
        self.assertEqual(gate.feed(LOUD), [("end", LOUD * 4 + QUIET * 35 + LOUD * 10)])
        self.assertEqual(gate.feed(LOUD), [])
        self.assertEqual(send(gate, (300, QUIET), pressed=True), [])
        self.assertEqual(gate.feed(QUIET), [])

    def test_reset_overrun_and_damaged_frame_do_not_execute_prefix_or_tail(self):
        for mode in ("open", "ptt", "wake"):
            gate = v.Segmenter(mode, silence_ms=100, max_ms=300)
            for failure in ("reset", "overflow", "malformed"):
                self.assertEqual(send(gate, (10, LOUD), pressed=True), [("start", b"")])
                if failure == "reset":
                    self.assertEqual(gate.reset(), [("abort", b"")])
                elif failure == "overflow":
                    self.assertEqual(send(gate, (10, LOUD), pressed=True), [("abort", b"")])
                else:
                    with self.assertRaises(ValueError):
                        gate.feed(LOUD[:-1], pressed=True)
                self.assertEqual(send(gate, (40, LOUD), pressed=True), [])
                self.assertEqual(send(gate, (5, QUIET)), [])


class Keys(unittest.TestCase):
    def test_keyboard_and_mouse_read_only_high_bit(self):
        with patch.object(v, "_keyboard") as keyboard:
            for key, vk in ((" F3 ", 0x72), ("Mouse4", 5), ("j", 74), ("F24", 135)):
                keyboard.return_value.return_value = -32768
                self.assertTrue(v.pressed(key))
                keyboard.return_value.assert_called_with(vk)
                keyboard.return_value.return_value = 1
                self.assertFalse(v.pressed(key))

    def test_controller_disconnect_never_fakes_key_release(self):
        self.assertEqual(v.validate_key("xinput:lb"), v.validate_key("XINPUT:0:LB"))

        def state(index, output):
            struct.pack_into("<H", output, 4, 256)
            return 1167 if index == 3 else 0

        with patch.object(v, "_gamepad", return_value=state):
            self.assertTrue(v.pressed("XInput:LB"))
            self.assertFalse(v.pressed("xinput:2:rb"))
            with self.assertRaises(OSError):
                v.pressed("xinput:3:lb")

    def test_invalid_hotkeys(self):
        for invalid in ("", None, 122, "xinput:", "xinput:4:ls", "xinput::a",
                        "F0", "F25", "alt+z", "mouse6", "а"):
            with self.assertRaises(ValueError):
                v.validate_key(invalid)


class Driver:
    def __init__(self):
        self.calls = []
        self.buffers = []

    def waveInOpen(self, handle, index, fmt, event, unused, flags):
        self.calls.append(("open", index, event, flags))
        self.format = bytes(fmt._obj)
        handle._obj.value = 7
        return 0

    def waveInPrepareHeader(self, handle, ptr, size):
        self.calls.append("prepared")
        return 0

    def waveInAddBuffer(self, handle, ptr, size):
        self.buffers.append(ptr._obj)
        return 0

    def waveInUnprepareHeader(self, handle, ptr, size):
        self.calls.append("unprepared")
        return 0

    def waveInStart(self, handle):
        self.calls.append("started")
        return 0

    def waveInReset(self, handle):
        self.calls.append("reset")
        return 0

    def waveInClose(self, handle):
        self.calls.append("closed")
        return 0

    def complete(self, raw=LOUD):
        header = self.buffers.pop(0)
        c.memmove(header.data, raw, len(raw))
        header.recorded = len(raw)
        header.flags |= 1


class Stream(unittest.TestCase):
    def setUp(self):
        self.driver = Driver()
        self.enterContext(patch.object(v, "_winmm", return_value=self.driver))
        self.kernel = self.enterContext(patch.object(v, "_kernel")).return_value
        self.kernel.CreateEventW.return_value = 5

    def test_list_skips_disconnected_device_without_opening(self):
        self.driver.waveInGetNumDevs = lambda: 3
        with patch.object(v, "_name", side_effect=["耳机", OSError(), "USB"]):
            self.assertEqual(v.devices(), [{"id": 0, "name": "耳机"}, {"id": 2, "name": "USB"}])
        self.assertEqual(self.driver.calls, [])

    def test_pcm_round_trip_and_cleanup(self):
        with v.Microphone(2, key="F3") as mic, patch.object(v, "pressed", return_value=True):
            self.assertEqual(self.driver.calls[0], ("open", 2, 5, 0x50000))
            self.assertEqual(self.driver.format, struct.pack("<HHIIHHH", 1, 1, 16000, 32000, 2, 16, 0))
            self.assertEqual(c.sizeof(v._Header), 48 if c.sizeof(c.c_void_p) == 8 else 32)
            for i in range(32):
                raw = QUIET if i % 2 else LOUD
                self.driver.complete(raw)
                self.assertEqual(mic.read(), (raw, True))
            stop = Event()
            stop.set()
            self.driver.complete()
            with self.assertRaises(InterruptedError):
                mic.read(stop)
        mic.close()
        self.assertEqual(self.driver.calls.count("prepared"), self.driver.calls.count("unprepared"))
        self.assertEqual(self.driver.calls.count("reset"), 1)
        self.assertEqual(self.driver.calls[-1], "closed")
        self.kernel.CloseHandle.assert_called_once_with(5)

    def test_partial_header_or_stale_frames_fail_closed(self):
        with v.Microphone() as mic:
            self.driver.complete(LOUD[:100])
            with self.assertRaises(OSError):
                mic.read()
        self.driver.buffers.clear()
        with v.Microphone() as mic:
            for _ in range(8):
                self.driver.complete()
            with self.assertRaises(OSError):
                mic.read()

    def test_start_failure_releases_all_buffers(self):
        self.driver.waveInStart = lambda _: 3
        with self.assertRaises(OSError):
            with v.Microphone():
                self.fail("opened after failure")
        self.assertEqual(self.driver.calls[-1], "closed")
        self.assertEqual(self.driver.calls.count("prepared"), self.driver.calls.count("unprepared"))
        self.kernel.CloseHandle.assert_called_once_with(5)

    def test_driver_timeout_does_not_return_zero_padded_frame(self):
        with v.Microphone() as mic, patch.object(v, "perf_counter", side_effect=[1, 1.2, 2.1]):
            self.kernel.WaitForSingleObject.return_value = 258
            with self.assertRaises(TimeoutError):
                mic.read()
            self.kernel.WaitForSingleObject.assert_called_once_with(5, 40)


class MockMic:
    def __init__(self, device, key):
        self.device, self.key = device, key
        self.frames = Queue()
        self.closed = Event()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed.set()

    def read(self, cancel):
        while not cancel.is_set():
            try:
                frame = self.frames.get(timeout=.01)
            except Empty:
                continue
            if frame is None:
                raise OSError("unplugged")
            return frame
        raise InterruptedError

    def send(self, count, pcm, key=False):
        for _ in range(count):
            self.frames.put((pcm, key))


class Controls(unittest.TestCase):
    def setUp(self):
        self.names = {1: "mic1", 2: "mic2"}
        self.opened = []
        self.events = Queue()
        self.enterContext(patch.object(v, "_name", side_effect=self.names.__getitem__))
        self.enterContext(patch.object(v, "Microphone", side_effect=self.open))
        self.capture = v.Capture("ptt", self.event, device=1)
        self.addCleanup(self.stop)

    def open(self, device, key):
        mic = MockMic(device, key)
        self.opened.append(mic)
        return mic

    def event(self, *row):
        self.events.put(row)

    def stop(self):
        self.capture.close()
        self.assertTrue(self.capture.wait_closed(2))

    def consume(self, *kinds):
        for kind in kinds:
            gen, ev, data, stamp = self.events.get(timeout=2)
            self.assertEqual((gen, ev), (self.capture.generation, kind))
            self.assertIs(type(stamp), int)
            self.assertEqual(bool(data), ev == "end")
        return data

    def test_mute_switch_unmute_and_close_drop_incomplete_audio(self):
        cap = self.capture
        cap.start()
        self.consume("opening", "recording")
        self.assertEqual(cap.status, "recording")
        mic = self.opened[-1]
        self.assertEqual(mic.key, "f3")
        mic.send(5, LOUD, True)
        self.consume("start")
        previous = cap.generation
        cap.set_muted(True)
        self.assertGreater(cap.generation, previous)
        self.consume("muted")
        self.assertTrue(mic.closed.is_set())
        cap.switch(2)
        self.consume("muted")
        self.assertEqual(len(self.opened), 1)
        self.assertTrue(cap.muted)
        cap.set_muted(False)
        self.consume("opening", "recording")
        mic = self.opened[-1]
        self.assertEqual(mic.device, 2)
        mic.send(5, LOUD, True)  # Key still held after reopening.
        mic.send(1, QUIET)
        mic.send(7, LOUD, True)
        mic.send(1, QUIET)
        self.assertEqual(self.consume("start", "end"), LOUD * 7)
        mic.send(4, LOUD, True)
        self.consume("start")
        self.stop()
        self.consume("closed")
        self.assertTrue(mic.closed.is_set())
        cap.resume()
        cap.switch(1)
        self.assertEqual(cap.status, "closed")

    def test_disconnect_manual_recovery_and_changed_device(self):
        cap = self.capture
        cap.start()
        self.consume("opening", "recording")
        mic = self.opened[-1]
        mic.send(7, LOUD, True)
        self.consume("start")
        mic.frames.put(None)
        self.consume("offline")
        self.assertTrue(mic.closed.is_set())
        cap.set_muted(True)
        self.consume("muted")
        cap.set_muted(False)
        self.consume("offline")
        self.names[1] = "new device"
        attempted = cap.generation + 1
        cap.resume()
        # Opening failed before the event loop drained the callback queue.
        self.assertEqual(self.events.get(timeout=2)[:2], (attempted, "opening"))
        self.consume("offline")
        self.assertGreater(cap.generation, attempted)
        self.assertEqual(len(self.opened), 1)
        cap.switch(1)
        self.consume("opening", "recording")
        self.assertEqual(len(self.opened), 2)
        self.opened[-1].frames.put(None)
        self.consume("offline")
        cap.resume()
        self.consume("opening", "recording")

    def test_controls_do_not_wait_for_blocked_io_or_deliver_old_frame(self):
        entered, unblock = Event(), Event()

        def blocked(mic, cancel):
            entered.set()
            unblock.wait(timeout=2)
            return LOUD, True

        with patch.object(MockMic, "read", blocked):
            self.capture.start()
            self.consume("opening", "recording")
            self.assertTrue(entered.wait(timeout=2))
            self.capture.close()
            try:
                self.assertFalse(self.capture.wait_closed(.01))
            finally:
                unblock.set()
            self.consume("closed")

    def test_switch_active_open_mic_requires_a_fresh_speech_onset(self):
        self.capture = v.Capture("open", self.event)
        self.capture.start()
        self.consume("opening", "recording")
        old = self.opened[-1]
        old.send(4, LOUD)
        self.consume("start")
        self.capture.switch(2)
        self.consume("opening", "recording")
        self.assertTrue(old.closed.is_set())
        fresh = self.opened[-1]
        self.assertIsNone(fresh.key)
        fresh.send(4, LOUD)
        fresh.send(13, QUIET)
        fresh.send(7, LOUD)
        fresh.send(13, QUIET)
        self.assertEqual(self.consume("start", "end"), LOUD * 7 + QUIET * 13)

    def test_start_muted_and_invalid_devices(self):
        for device in (True, -1, "1", 0xffffffff):
            with self.assertRaises(ValueError):
                self.capture.switch(device)
        self.capture.set_muted(True)
        self.capture.start()
        self.consume("muted")
        self.assertEqual(self.opened, [])
        with self.assertRaises(RuntimeError):
            self.capture.start()
