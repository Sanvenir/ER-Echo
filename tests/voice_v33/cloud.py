"""One opt-in batch of frozen synthetic audio to the Beijing ASR endpoint only."""
from base64 import b64encode
import json
import logging
import os
from pathlib import Path
import re
from time import perf_counter, sleep, time

from .corpus import LIMIT, SECONDS, manifest
from .local import elapsed, response
from .win_meter import Meter

MODEL = "qwen3-asr-flash-realtime"
FROZEN = "79cb94f62697b209d608780fbb28abc43e765d441572ddb81cac40a6151653b9"
FINAL = "conversation.item.input_audio_transcription.completed"
SESSION = dict(modalities=["text"], input_audio_format="pcm", sample_rate=16000,
               input_audio_transcription={"language": "zh"}, turn_detection=None)


def validate(cfg, clips):
    info = manifest(clips)
    if (info["digest"] != FROZEN or len(clips) != LIMIT or info["ms"] > SECONDS*1000 or
            cfg.get("max_clips") != LIMIT or cfg.get("max_audio_seconds") != SECONDS or
            cfg.get("model") != MODEL or cfg.get("region") != "cn-beijing"):
        raise ValueError("refuse unexpected corpus, budget, model or region")
    key = cfg["api_key"].strip()
    space = cfg["workspace_id"].strip()
    if not re.fullmatch(r"ws-[a-z0-9]{1,60}", space) or not re.fullmatch(r"sk-[-A-Za-z0-9._~+/]+=*", key):
        raise ValueError("check local credentials")
    url = f"wss://{space}.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model={MODEL}"
    return url, {"Authorization": "Bearer " + key, "OpenAI-Beta": "realtime=v1"}


class ServiceError(Exception):
    pass


def receive(ws, deadline):
    remaining = deadline - perf_counter()
    if remaining <= 0:
        raise TimeoutError
    msg = json.loads(ws.recv(timeout=remaining))
    if msg.get("type") in ("error", "conversation.item.input_audio_transcription.failed"):
        raise ServiceError
    return msg


def wait_type(ws, event):
    deadline = perf_counter() + 12
    while receive(ws, deadline).get("type") != event:
        pass


def stream(ws, clip, marker, start):
    """Send each PCM chunk only after its duration has elapsed, including the last."""
    counter = 0
    def send(event, **kwargs):
        nonlocal counter
        counter += 1
        ws.send(json.dumps(dict(type=event, event_id=f"event_{counter}", **kwargs)))

    wait_type(ws, "session.created")
    send("session.update", session=SESSION)
    wait_type(ws, "session.updated")
    setup = elapsed(start)
    # Atomic reservation before the first byte. A crash must never lead to a resend.
    with marker.open("x", encoding="ascii") as f:
        f.write(str(len(clip.pcm)))
    begin = perf_counter()
    for offset in range(0, len(clip.pcm), 3200):
        block = clip.pcm[offset:offset+3200]
        due = begin + (offset + len(block)) / 32000
        sleep(max(0, due - perf_counter()))
        send("input_audio_buffer.append", audio=b64encode(block).decode("ascii"))
    commit = perf_counter()
    send("input_audio_buffer.commit")
    send("session.finish")
    data = None
    while True:
        try:
            msg = receive(ws, commit + 15)
        except Exception:
            if data is None:
                raise
            return dict(**data, finished=False)
        kind = msg.get("type")
        if kind == FINAL:
            if data is not None:
                raise ServiceError
            data = response(msg.get("transcript"), elapsed(commit), open_ms=setup,
                            send_ms=round(1000*(commit-begin), 2), total_ms=elapsed(start))
            # Never store raw service data, metadata, headers, or credential values.
            seconds = (msg.get("usage") or {}).get("seconds")
            if isinstance(seconds, (int, float)):
                data["usage_seconds"] = seconds
        if kind == "session.finished":
            if data is None:
                raise ServiceError
            return dict(**data, finished=True)


def reason(exc):
    # No raw exceptions. Connection errors can include the signed request or hostname.
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if type(status) is int and 100 <= status <= 599:
        return "HTTP-" + str(status)
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, OSError):
        return "network"
    return "service" if isinstance(exc, ServiceError) else "protocol"


def run_cloud(work, clips):
    from websockets.sync.client import connect
    logging.getLogger("websockets").disabled = True
    logging.getLogger("websockets.client").disabled = True
    root = Path(os.environ["LOCALAPPDATA"]) / "ER-Echo"
    try:
        cfg = json.loads((root / "asr-v33.json").read_text("utf-8-sig"))
        url, headers = validate(cfg, clips)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        raise SystemExit("Local config or frozen corpus check failed. No upload.") from None
    ledger = root / ("asr-v33-sent-" + FROZEN[:16])
    ledger.mkdir(exist_ok=True)
    meter = Meter()
    def sample():
        return meter.sample([os.getpid()])
    run = dict(start=sample(), rows=[])
    output = work / "qwen.json"
    payload = dict(engine="qwen", digest=FROZEN, rounds=[run])
    try:
        failures = 0
        for clip in clips:
            marker = ledger / (clip.key + ".sent")
            receipt = marker.with_suffix(".json")
            if receipt.is_file():
                row = json.loads(receipt.read_text("utf8"))
                if row["key"] != clip.key:
                    raise ValueError("invalid receipt")
            elif marker.exists():
                row = dict(key=clip.key, status="reserved", ms=None, text="")
            else:
                start = perf_counter()
                ts = time()
                before = sample()
                try:
                    with connect(url, additional_headers=headers, proxy=None, compression=None,
                                 open_timeout=12, close_timeout=2, max_size=1048576) as ws:
                        result = stream(ws, clip, marker, start)
                    failures = 0
                except Exception as exc:
                    code = reason(exc)
                    if not marker.exists() or isinstance(exc, FileExistsError):
                        raise SystemExit(f"Stopped before upload of {clip.key} ({code}).") from None
                    result = dict(status=code, ms=None, text="")
                    failures += 1
                after = sample()
                row = dict(key=clip.key, ts=ts, cpu_s=round(after["cpu_s"]-before["cpu_s"], 5),
                           rss_mib=after["rss_mib"], **result)
                with receipt.open("x", encoding="utf8") as f:
                    json.dump(row, f, ensure_ascii=False)
            run["rows"].append(row)
            run["end"] = sample()
            stage = output.with_suffix(".tmp")
            stage.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf8")
            stage.replace(output)
            i = len(run["rows"])
            if i == 1 or i % 6 == 0 or row["ms"] is None:
                print(f'{i}/{LIMIT}  {row["status"]}  {row["ms"]} ms', flush=True)
            if failures >= 2:
                raise SystemExit("Stopped after two consecutive failures. No automatic resend.")
    finally:
        meter.close()
