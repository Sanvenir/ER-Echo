"""Optional offline Mandarin recognition of one 16 kHz mono s16le utterance.

The caller owns capture, authorization and command matching. Use one recognizer
per worker and always close it. No decoder receives a device or a network URL.
"""
import base64
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import struct
import subprocess
import sys
import threading


RATE = 16000
MAX_BYTES = RATE * 2 * 15


def load(engine: str, model: str | None = None, *, hotwords=(), context_enabled=False,
         feedback=False):
    """Load a local decoder. hotwords are optional *names*, not commands."""
    if type(context_enabled) is not bool or type(feedback) is not bool:
        raise ValueError("expected a boolean context switch")
    if engine == "sapi":
        if model is not None:
            raise ValueError("sapi uses the installed zh-CN speech recognizer")
        if (not isinstance(hotwords, (list, tuple)) or len(hotwords) > 16
                or any(not isinstance(w, str) or not re.fullmatch(
                    r"[A-Za-z0-9\u3400-\u9fff]{1,24}", w) for w in hotwords)):
            raise ValueError("invalid SAPI wake names")
        if os.name != "nt":
            raise OSError("SAPI requires Windows")
        exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        return _Decoder(engine, [str(exe), "-NoProfile", "-NonInteractive", "-Command", _SAPI],
                        dict(names=tuple(dict.fromkeys(hotwords)), context=context_enabled,
                             feedback=feedback))
    if engine in ("sensevoice", "paraformer"):
        if not model or not isinstance(model, (str, Path)):
            raise ValueError("missing local speech model directory")
        root = Path(model)
        if not root.is_absolute() or str(root).startswith(("//", "\\\\")):
            raise ValueError("expected an absolute local model directory")
        for file in (root / "model.int8.onnx", root / "tokens.txt"):
            if not file.is_file() or not file.stat().st_size:
                raise ValueError("expected model.int8.onnx and tokens.txt")
        # Native sherpa-onnx loaders sometimes call exit() on model mismatch.
        # Keep even initialization outside the controlling Python process.
        deps = None
        if engine == "sensevoice":
            from .sensevoice import paired_dependencies
            deps = paired_dependencies(root)
        if deps is not None:
            libraries = [str(deps)]
        else:
            # Keep explicitly installed decoders and custom models working.
            libraries = []
            for module in ("sherpa_onnx", "numpy"):
                pkg = importlib.util.find_spec(module)
                if pkg is None or not pkg.origin:
                    raise OSError("missing local speech dependencies")
                libraries.append(str(Path(pkg.origin).resolve().parent.parent))
        return _Decoder(engine, [sys.executable, "-I", "-S", "-B", "-u", str(Path(__file__).resolve())],
                        (engine, str(root), libraries))
    raise ValueError("unknown local speech engine")


def _validate(pcm):
    if not isinstance(pcm, bytes) or len(pcm) % 2 or len(pcm) > MAX_BYTES:
        raise ValueError("expected at most 15 s of mono 16-bit PCM")


def _sherpa_worker():
    engine, model, libraries = json.loads(sys.stdin.buffer.readline())
    sys.path.extend(libraries)
    import numpy
    from sherpa_onnx import OfflineRecognizer
    net = str(Path(model) / "model.int8.onnx")
    options = dict(tokens=str(Path(model) / "tokens.txt"), num_threads=2, sample_rate=RATE,
                   provider="cpu")
    if engine == "sensevoice":
        reader = OfflineRecognizer.from_sense_voice(model=net, language="zh", use_itn=False,
                                                   **options)
    elif engine == "paraformer":
        reader = OfflineRecognizer.from_paraformer(paraformer=net, **options)
    else:
        raise ValueError("unknown model")
    print("ready", flush=True)
    for data in sys.stdin.buffer:
        pcm = base64.b64decode(data.strip(), validate=True)
        samples = numpy.frombuffer(pcm, dtype="<i2").astype(numpy.float32) / 32768
        stream = reader.create_stream()
        stream.accept_waveform(RATE, samples)
        reader.decode_stream(stream)
        print(json.dumps(stream.result.text), flush=True)
        del data, pcm, samples, stream


# Only fixed code runs. Wake names arrive as JSON, audio as Base64. Never pass
# transcriptions, names, paths or samples to the command parser. Keep dictation
# alongside the grammar so ordinary conversation can remain ordinary text.
_SAPI = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$culture = [cultureinfo]'zh-CN'
[Threading.Thread]::CurrentThread.CurrentUICulture = $culture
function New-PhraseBuilder([string[]]$words) {
    $options = [System.Speech.Recognition.Choices]::new($words)
    $phrase = [System.Speech.Recognition.GrammarBuilder]::new($options)
    $phrase.Culture = $culture
    return $phrase
}
$settings = [Console]::ReadLine() | ConvertFrom-Json
$names = [string[]]$settings.names
$r = [System.Speech.Recognition.SpeechRecognitionEngine]::new($culture)
try {
    $r.EndSilenceTimeout = [TimeSpan]::FromMilliseconds(900)
    $r.EndSilenceTimeoutAmbiguous = [TimeSpan]::FromMilliseconds(1200)
    $r.LoadGrammar([System.Speech.Recognition.DictationGrammar]::new())
    $g = [System.Speech.Recognition.GrammarBuilder]::new()
    $g.Culture = $culture
    if ($names.Count -gt 0) {
        $wake = New-PhraseBuilder $names
        $r.LoadGrammar([System.Speech.Recognition.Grammar]::new($wake))
        $g.Append($wake, 0, 1)
    }
    $tag = New-PhraseBuilder @('一号','二号','三号','四号','五号','六号','七号','八号','九号','十号')
    $other = [System.Speech.Recognition.GrammarBuilder]::new()
    $other.Culture = $culture
    $other.Append('和')
    $other.Append($tag)
    $group = [System.Speech.Recognition.GrammarBuilder]::new()
    $group.Culture = $culture
    $group.Append($tag)
    $group.Append($other, 0, 1)
    $scope = [System.Speech.Recognition.Choices]::new([string[]]@('全体','大家','你们'))
    $scope.Add([System.Speech.Recognition.GrammarBuilder[]]@($group))
    $prefix = [System.Speech.Recognition.GrammarBuilder]::new($scope)
    $prefix.Culture = $culture
    $g.Append($prefix, 0, 1)
    $g.Append((New-PhraseBuilder @('回来','归队','停','停下','奶我','保护我','打这个',
                                   '攻击这个','集火','给我加血','治疗我','招手','跟着我')))
    $grammar = [System.Speech.Recognition.Grammar]::new($g)
    $grammar.Priority = 5
    $r.LoadGrammar($grammar)
    if ($settings.feedback) {
        $review = [System.Speech.Recognition.GrammarBuilder]::new()
        $review.Culture = $culture
        if ($names.Count -gt 0) { $review.Append((New-PhraseBuilder $names), 0, 1) }
        $review.Append((New-PhraseBuilder @('一号','二号','三号','四号','五号','六号','七号','八号','九号','十号')), 0, 1)
        $review.Append((New-PhraseBuilder @('刚才你做了什么','刚才做了什么','执行了吗','完成了吗',
                                            '任务怎么样了','结果怎么样','成功了吗','为什么没奶上')))
        $r.LoadGrammar([System.Speech.Recognition.Grammar]::new($review))
    }
    if ($settings.context) {
        # A separate, lower-priority grammar for elliptical references. It
        # does not remove prefixes from dictation or replace the command grammar.
        $phrases = [System.Speech.Recognition.Choices]::new([string[]]@(
            '先别管他','别管他','刚才那个','就是我现在锁定的那个','我现在锁定的那个','锁定的那个'))
        $redirect = [System.Speech.Recognition.GrammarBuilder]::new()
        $redirect.Culture = $culture
        $redirect.Append('还是让')
        $redirect.Append($tag)
        $redirect.Append('去')
        $named = [System.Speech.Recognition.GrammarBuilder]::new()
        $named.Culture = $culture
        $named.Append($tag)
        $named.Append('去打那个骑士')
        $phrases.Add([System.Speech.Recognition.GrammarBuilder[]]@($redirect, $named))
        $references = [System.Speech.Recognition.GrammarBuilder]::new()
        $references.Culture = $culture
        if ($names.Count -gt 0) { $references.Append($wake, 0, 1) }
        $references.Append($phrases)
        $r.LoadGrammar([System.Speech.Recognition.Grammar]::new($references))
    }
    $format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(
        16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
        [System.Speech.AudioFormat.AudioChannel]::Mono)
    [Console]::WriteLine('ready')
    while ($null -ne ($line = [Console]::ReadLine())) {
        # '?' cannot occur in a Base64 payload. Only the opt-in caller pays
        # for copying alternatives out of a low-confidence recognition.
        $candidates = $line[0] -eq '?'
        if ($candidates) { $line = $line.Substring(1) }
        $pcm = [Convert]::FromBase64String($line)
        $inputStream = [IO.MemoryStream]::new($pcm, $false)
        try {
            $r.SetInputToAudioStream($inputStream, $format)
            $result = $r.Recognize()
            if ($null -eq $result) {
                [Console]::WriteLine('-')
            } else {
                $text = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($result.Text))
                $score = $result.Confidence.ToString([cultureinfo]::InvariantCulture)
                $start = [int]$result.Audio.AudioPosition.TotalMilliseconds
                $duration = [int]$result.Audio.Duration.TotalMilliseconds
                $reply = "$score $start $duration $text"
                if ($candidates -and $result.Confidence -lt 0.75) {
                    $seen = [Collections.Generic.HashSet[string]]::new()
                    [void]$seen.Add($result.Text)
                    foreach ($alt in $result.Alternates) {
                        if ([string]::IsNullOrWhiteSpace($alt.Text) -or !$seen.Add($alt.Text)) { continue }
                        $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($alt.Text))
                        $extra = '|' + $alt.Confidence.ToString([cultureinfo]::InvariantCulture) + ' ' + $encoded
                        if ($reply.Length + $extra.Length -gt 8190) { break }
                        $reply += $extra
                        if ($seen.Count -ge 5) { break }
                    }
                    $alt = $seen = $encoded = $extra = $null
                }
                [Console]::WriteLine($reply)
            }
        } finally {
            $r.SetInputToNull()
            $inputStream.Dispose()
            $line = $pcm = $inputStream = $result = $reply = $text = $null
        }
    }
} finally {
    $r.Dispose()
}
"""


def _extra_speech(pcm, start_ms, duration_ms):
    # SAPI may stop at the first pause, even for a single PTT utterance. A
    # high-confidence prefix must never turn a later correction into a command.
    # Allow 40 ms for imprecise phrase boundaries, then reject any loud frame
    # outside the decoded span. Keep this independent of the user's VAD level.
    if start_ms < 0 or duration_ms <= 0 or start_ms * 32 >= len(pcm):
        return True
    for tail in (pcm[:max(0, start_ms - 40) * 32],
                 pcm[(start_ms + duration_ms + 40) * 32:]):
        for i in range(0, len(tail), 640):
            block = tail[i:i + 640]
            if sum(x*x for (x,) in struct.iter_unpack("<h", block)) >= 180**2 * (len(block) // 2):
                return True
    return False


class _Decoder:
    def __init__(self, engine, args, config):
        self.engine = engine
        self.child = subprocess.Popen(
            args,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.requests = queue.Queue()
        self.responses = queue.Queue()
        self.thread = threading.Thread(target=self._serve, name="echo-asr", daemon=True)
        try:
            self.thread.start()
            if self._request(json.dumps(config).encode("ascii"), 12) != b"ready":
                raise OSError("local speech engine unavailable")
        except BaseException:
            self.close()
            raise

    def _serve(self):
        # Time-bound both writing the utterance and reading the recognizer.
        try:
            with self.child.stdin, self.child.stdout:
                while (payload := self.requests.get()) is not None:
                    self.child.stdin.write(payload + b"\n")
                    self.child.stdin.flush()
                    del payload
                    line = self.child.stdout.readline(8192)
                    if not line.endswith(b"\n"):
                        break
                    self.responses.put(line.rstrip(b"\r\n"))
        except OSError:
            pass
        finally:
            self.responses.put(None)

    def _request(self, data, timeout):
        self.requests.put(data)
        try:
            response = self.responses.get(timeout=timeout)
        except queue.Empty:
            self.close()
            raise TimeoutError("local recognition timed out") from None
        if response is None:
            self.close()
            raise OSError("local speech engine unavailable or disconnected")
        return response

    def recognize(self, pcm: bytes) -> tuple[str, float | None]:
        rows = self._decode(pcm, candidates=False)
        return rows[0] if rows else ("", None)

    def recognize_candidates(self, pcm: bytes) -> tuple[tuple[str, float | None], ...]:
        """One recognition, primary result first. Empty for silence or truncation."""
        return self._decode(pcm, candidates=True)

    def _decode(self, pcm, *, candidates):
        _validate(pcm)
        if self.child.poll() is not None:
            raise OSError("recognizer closed")
        if not pcm:
            return ()
        data = base64.b64encode(pcm)
        if candidates and self.engine == "sapi":
            data = b"?" + data
        response = self._request(data, 5)
        try:
            if self.engine != "sapi":
                word = json.loads(response)
                if not isinstance(word, str):
                    raise ValueError
                # The selected sherpa-onnx decoders provide no utterance score.
                return ((word.strip(), None),) if word.strip() else ()
            if response == b"-":
                return ()
            first, *others = response.split(b"|")
            score, start, duration, data = first.split(b" ", 3)
            if _extra_speech(pcm, int(start), int(duration)):
                return ()
            primary = _phrase(data, score)
            if not primary[0]:
                return ()
            if not others:
                return (primary,)
            if not candidates or len(others) > 4:
                raise ValueError
            rows = [primary]
            for extra in others:
                score, data = extra.split(b" ", 1)
                row = _phrase(data, score)
                if row[0] and all(row[0] != text for text, _ in rows):
                    rows.append(row)
            return tuple(rows)
        except ValueError:
            self.close()
            raise OSError("invalid local recognition response") from None

    def close(self):
        self.requests.put(None)
        try:
            self.child.wait(timeout=.4)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait(timeout=2)
        if self.thread.ident is not None:
            self.thread.join(timeout=1)


def _phrase(data, score):
    confidence = float(score)
    if not 0 <= confidence <= 1:
        raise ValueError
    return base64.b64decode(data, validate=True).decode("utf8").strip(), confidence


if __name__ == "__main__":
    _sherpa_worker()
