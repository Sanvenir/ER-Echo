"""Local PCM synthesis and interruptible audio sinks. No devices opened on import."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import ctypes as c
from functools import cache
import json
import os
from pathlib import Path
import subprocess

from voice_contract import now_ms
from .capture import (RATE, _Caps, _Format, _Header, _PTR, _U32, _WORD,
                      _check, _device_id, _signature, _system)


MAX_PCM = RATE * 2 * 45

# Only this fixed script reaches -Command. Plain text, including any XML-like
# characters, is data on stdin. SpeechSynthesizer never owns a playback device.
_SAPI = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$tts = [System.Speech.Synthesis.SpeechSynthesizer]::new()
try {
    $tts.SetOutputToNull()
    $fmt = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(
        16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
        [System.Speech.AudioFormat.AudioChannel]::Mono)
    $installed = @($tts.GetInstalledVoices() | Where-Object Enabled |
                   ForEach-Object { $_.VoiceInfo })
    $zh = $installed | Where-Object { $_.Culture.Name -eq 'zh-CN' } |
          Select-Object -First 1
    while ($null -ne ($line = [Console]::ReadLine())) {
        $item = $line | ConvertFrom-Json
        if ($item.list) {
            $names = @($installed | ForEach-Object { $_.Name })
            $json = ConvertTo-Json -Compress -InputObject $names
            [Console]::WriteLine([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)))
            continue
        }
        $name = if ($item.voice) { $item.voice } else { $zh.Name }
        if (-not $name -or $name -cnotin $installed.Name) { throw 'voice unavailable' }
        $tts.SelectVoice([string]$name)
        $tts.Rate = [int]$item.rate
        $tts.Volume = [int]$item.volume
        $out = [IO.MemoryStream]::new()
        try {
            $tts.SetOutputToAudioStream($out, $fmt)
            $tts.Speak([string]$item.text)
            $tts.SetOutputToNull()
            [Console]::WriteLine([Convert]::ToBase64String($out.ToArray()))
        } finally { $out.Dispose() }
    }
} finally { $tts.Dispose() }
"""


class SapiSynth:
    """One serialized in-memory synthesizer per Playback. Restart after a fault."""

    def __init__(self):
        self._process = None
        self._lock = asyncio.Lock()
        self._warming = None
        self._requests = set()

    def prewarm(self):
        if self._warming is None:
            self._warming = asyncio.create_task(self._prepare())

    async def _prepare(self):
        try:
            await asyncio.wait_for(self._request(list=True), 6)
        except Exception:
            # Startup is opportunistic. A real request can retry and report a
            # missing engine through the usual text fallback.
            pass

    async def _request(self, *, sent=None, **data):
        if os.name != "nt":
            raise OSError("SAPI requires Windows")
        async with self._lock:
            try:
                if self._process is None:
                    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
                    self._process = await asyncio.create_subprocess_exec(
                        str(exe), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _SAPI,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW, limit=2 * MAX_PCM)
                p = self._process
                p.stdin.write(json.dumps(data, ensure_ascii=True).encode("ascii") + b"\n")
                if sent is not None:
                    sent.set()
                await p.stdin.drain()
                line = await p.stdout.readline()
                if not line.endswith(b"\n"):
                    raise OSError("SAPI unavailable")
                return base64.b64decode(line.rstrip(), validate=True)
            except BaseException:
                # No subsequent request may consume an interrupted reply.
                await self._terminate()
                raise

    async def synthesize(self, text, *, voice, rate, volume, mood):
        if self._warming is not None:
            # A superseded phrase must not tear down the shared cold start.
            await asyncio.shield(self._warming)
            self._warming = None
        offset = {"calm": -1, "sad": -2, "happy": 1, "urgent": 2}.get(mood, 0)
        sent = asyncio.Event()
        request = asyncio.create_task(self._request(
            sent=sent, text=text, voice=voice, volume=volume,
            rate=max(-10, min(10, rate + offset))))
        self._requests.add(request)
        request.add_done_callback(self._finished)
        try:
            return await asyncio.shield(request)
        except asyncio.CancelledError:
            # Return immediately. If SAPI has already accepted this line, let
            # it drain just this one reply in the background. Unsent work is
            # dropped at once; a hung process cannot hold the lock indefinitely.
            if not request.done() and sent.is_set():
                timer = asyncio.get_running_loop().call_later(.12, request.cancel)
                request.add_done_callback(lambda _: timer.cancel())
            else:
                request.cancel()
            raise

    def _finished(self, request):
        self._requests.discard(request)
        if not request.cancelled():
            request.exception()  # Discard errors from cancelled phrases.

    async def close(self):
        tasks = list(self._requests)
        if self._warming is not None:
            tasks.append(self._warming)
            self._warming = None
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self._terminate()

    async def _terminate(self):
        p, self._process = self._process, None
        if p is not None:
            p.stdin.close()
            if p.returncode is None:
                try:
                    p.kill()
                except ProcessLookupError:
                    pass
            await p.wait()


async def voices():
    synth = SapiSynth()
    try:
        names = json.loads(await asyncio.wait_for(synth._request(list=True), timeout=6))
        if type(names) is not list or not all(isinstance(n, str) for n in names):
            raise OSError("SAPI voice list unavailable")
        return names
    finally:
        await synth.close()


class _OutCaps(_Caps):
    _fields_ = [("support", _U32)]


@cache
def _winmm():
    mm = _system("winmm")
    _signature(mm, "waveOutGetNumDevs", _U32)
    _signature(mm, "waveOutGetDevCapsW", _U32, _WORD, c.POINTER(_OutCaps), _U32)
    _signature(mm, "waveOutOpen", _U32, c.POINTER(_PTR), _U32, c.POINTER(_Format),
               _WORD, _WORD, _U32)
    for method in ("waveOutPrepareHeader", "waveOutWrite", "waveOutUnprepareHeader"):
        _signature(mm, method, _U32, _PTR, c.POINTER(_Header), _U32)
    for method in ("waveOutReset", "waveOutClose"):
        _signature(mm, method, _U32, _PTR)
    return mm


def _outputs():
    mm, caps = _winmm(), _OutCaps()
    result = []
    for i in range(mm.waveOutGetNumDevs()):
        if not mm.waveOutGetDevCapsW(i, c.byref(caps), c.sizeof(caps)):
            result.append(dict(id=i, name=caps.name))
    return result


async def output_devices():
    """List output IDs without sending anything to the speakers."""
    return await asyncio.to_thread(_outputs)


class SilentSink:
    """Use PCM duration and the real stop path without accessing a device."""

    async def play(self, pcm, *, device, started, cancel, deadline_ms):
        if cancel.is_set():
            return
        start = now_ms()
        if start >= deadline_ms:
            raise TimeoutError
        started(start)
        end = start + len(pcm) * 500 / RATE
        while not cancel.is_set() and now_ms() < end:
            await asyncio.sleep(.005)


class WaveOut:
    """One owner thread. Reuse a warm device across consecutive phrases."""

    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice-output")
        self._idle = self._handle = self._mm = self._device = None

    def release(self):
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
            self._pool.submit(self._release)

    async def close(self):
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        try:
            await asyncio.get_running_loop().run_in_executor(self._pool, self._release)
        finally:
            self._pool.shutdown(wait=False)

    async def play(self, pcm, *, device, started, cancel, deadline_ms, reset=None):
        loop = asyncio.get_running_loop()
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        try:
            await loop.run_in_executor(self._pool, self._play, pcm, device, loop,
                                       started, cancel, deadline_ms, reset)
        finally:
            self._idle = loop.call_later(2, self.release)
            if cancel.is_set():
                self.release()

    def _release(self):
        if self._handle is not None:
            h = self._handle
            rc = self._mm.waveOutClose(h)
            if rc == 33:  # WAVERR_STILLPLAYING
                _check(self._mm.waveOutReset(h), "waveOutReset")
                rc = self._mm.waveOutClose(h)
            _check(rc, "waveOutClose")
            self._handle = None

    def _play(self, pcm, device, loop, started, cancel, deadline_ms, reset):
        if cancel.is_set():
            self._release()
            return
        if self._handle is not None and self._device != device:
            self._release()
        if self._handle is None:
            self._mm, handle = _winmm(), _PTR()
            fmt = _Format(1, 1, RATE, 2 * RATE, 2, 16, 0)
            index = 0xffffffff if device is None else _device_id(device)
            _check(self._mm.waveOutOpen(c.byref(handle), index, c.byref(fmt), 0, 0, 0), "waveOutOpen")
            self._handle, self._device = handle, device
        mm, handle = self._mm, self._handle
        buf = c.create_string_buffer(pcm)
        header = _Header(c.addressof(buf), len(pcm))
        args = (handle, c.byref(header), c.sizeof(header))
        done = False
        try:
            _check(mm.waveOutPrepareHeader(*args), "waveOutPrepareHeader")
            try:
                if cancel.is_set():
                    return
                if now_ms() >= deadline_ms:
                    raise TimeoutError
                _check(mm.waveOutWrite(*args), "waveOutWrite")
                try:
                    start = now_ms()
                    loop.call_soon_threadsafe(started, start)
                    limit = start + len(pcm) * 500 // RATE + 2000
                    while not header.flags & 1 and not cancel.wait(.005):
                        if now_ms() >= limit:
                            raise TimeoutError
                finally:
                    if not header.flags & 1:
                        _check(mm.waveOutReset(handle), "waveOutReset")
                        # Drop the echo reference and notify the loop as soon
                        # as the queue is reset. Device close can take longer.
                        if reset is not None:
                            loop.call_soon_threadsafe(reset, now_ms())
            finally:
                _check(mm.waveOutUnprepareHeader(*args), "waveOutUnprepareHeader")
            done = True
        finally:
            if not done or cancel.is_set():
                self._release()
