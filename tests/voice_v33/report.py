"""Render a self-contained report from confirmed finals. Never load cloud credentials."""
from base64 import b64encode
from collections import defaultdict
import csv
from io import BytesIO
import json
from pathlib import Path
import wave

from . import corpus, metrics
from .interference import analyze_stress, variants

NAMES = {"sensevoice": "SenseVoice", "qwen": "Qwen3-ASR", "minicpm": "MiniCPM-o 4.5"}
TITLES = {"base": "旧版样本", "extended": "扩展语句", "mixed": "混合干扰", "control": "无语音"}


def read(path):
    return json.loads(path.read_text("utf8"))


def audio(c):
    # Re-encode only the verified PCM. Never copy arbitrary WAV headers or extra chunks.
    out = BytesIO()
    with wave.open(out, "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        f.writeframes(c.pcm)
    return "data:audio/wav;base64," + b64encode(out.getvalue()).decode("ascii")


def safe_json(data):
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")


def cell(s):
    # Guard against formula execution when opening untrusted provider text in a spreadsheet.
    if isinstance(s, str) and s.lstrip().startswith(("=", "@", "+", "-")):
        return "'" + s
    return s


def summary(runs, source):
    first = runs[0]
    speech = [r for r in source["rounds"][0]["rows"] if r["key"] not in corpus.CONTROLS]
    varying = sum(values[0]["speech"] and len({metrics.normalize(r["raw"]) for r in values}) > 1
                  for values in zip(*(run["rows"] for run in runs), strict=True))
    item = {k: v for k, v in first.items() if k != "rows"}
    item.update(repeats=[run["all"] for run in runs], varying=varying if len(runs) > 1 else None)
    if source["engine"] == "qwen":
        item["setup"] = metrics.latency(r.get("open_ms") for r in speech)
        item["setup_plus_final"] = metrics.latency(r["open_ms"] + r["ms"] for r in speech if r["ms"] is not None)
    return item


def evaluate(work, clips):
    digest = corpus.manifest(clips)["digest"]
    stats = {}
    trials = {}
    samples = defaultdict(list)
    for engine in NAMES:
        path = work / (engine + ".json")
        if not path.exists():
            continue
        payload = read(path)
        if payload["engine"] != engine:
            raise ValueError("unexpected engine")
        runs = metrics.analyze(clips, payload, digest)
        stats[engine] = summary(runs, payload)
        trials[engine] = runs
        for rnd in payload["rounds"]:
            for row in rnd["rows"]:
                samples[engine, row["key"]].append({k: row.get(k) for k in ("open_ms", "first_ms")})
    if not stats:
        raise ValueError("no measurements")
    return stats, trials, samples


def secondary(work, clips):
    result = {}
    challenge = None
    for engine in ("sensevoice", "minicpm"):
        path = work / (engine + "-stress.json")
        if not path.exists():
            continue
        if challenge is None:
            challenge = corpus.manifest([trial for *_, trial in variants(clips)])["digest"]
        data = read(path)
        if data["digest"] != challenge or data["engine"] != engine + "-stress":
            raise ValueError("different interference comparison")
        raw = data["rounds"][0]["rows"]
        grouped, events = analyze_stress(clips, raw)
        result[engine] = dict(by_level=grouped, changes=events,
                              failed=[r["key"] for r in raw if r["ms"] is None])
    return result


def contextual(clips, first):
    summary = {}
    for hp in (90, 25):
        before = after = 0
        extra = []
        for c, r in zip(clips, first["rows"], strict=True):
            ref = metrics.order(c.ref, c.group)
            pre, post = metrics.contextual_orders(c, r["raw"], hp=hp)
            before += bool(ref and ref == pre)
            after += bool(ref and ref == post)
            if post and post != ref:
                extra.append(c.key)
        summary[hp] = dict(before=before, after=after, extra=extra)
    return summary


def release_summary(clips, data):
    pairs = list(corpus.release_pairs(clips))
    if data["engine"] != "sensevoice-tail" or data["digest"] != corpus.manifest(pairs)["digest"]:
        raise ValueError("wrong release timing comparison")
    by_key = {c.key: c for c in clips}
    cohorts = {80: [], 720: []}
    for c, row in zip(pairs, data["rounds"][0]["rows"], strict=True):
        if row["key"] != c.key:
            raise ValueError("incompatible timing row")
        key, tail = c.key.rsplit("-", 1)
        cohorts[int(tail)].append(metrics.compare(by_key[key], dict(row, key=key)))
    stats = {}
    for tail, rows in cohorts.items():
        directly = [r for r in rows if r["intent"]]
        def from_voice(items):
            return metrics.latency(tail+r["ms"] for r in items if r["ms"] is not None)
        stats[tail] = dict(totals=metrics.summarize(rows), voice_to_final=from_voice(rows),
                           actionable=from_voice(directly))
    stats["different"] = [a["key"] for a, b in zip(cohorts[80], cohorts[720], strict=True)
                          if metrics.normalize(a["raw"]) != metrics.normalize(b["raw"])]
    return stats


def generate(work, clips):
    stats, trials, samples = evaluate(work, clips)
    data = dict(stats=stats, names={k: NAMES[k] for k in trials}, cases=[],
                corpus=corpus.manifest(clips)["digest"], duration=sum(len(c.pcm) for c in clips)/32000,
                stress=secondary(work, clips))
    if "sensevoice" in trials:
        data["context"] = contextual(clips, trials["sensevoice"][0])
    if (work / "sensevoice-tail.json").is_file():
        data["tail"] = release_summary(clips, read(work / "sensevoice-tail.json"))
    output = work / "report"
    output.mkdir(exist_ok=True)
    (output / "metrics.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf8")
    with (output / "transcripts.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["样本", "分组", "通过拾音门限", "毫秒", "合成原文", "引擎", "轮次",
                         "状态", "原始转写", "定稿毫秒", "连接准备毫秒", "逐句匹配", "字符编辑数",
                         "漏否定标记", "号位序列变化", "漏改口标记", "无语音出字", "原句动作", "转写动作", "PCM SHA256"])
        for i, c in enumerate(clips):
            item = c.info() | dict(audio=audio(c), label=TITLES[c.group], results={})
            if c.group == "mixed":
                item.update(pair=c.source, label="风噪 +6 dB" if c.source in corpus.PAIRS[:4] else "叠人声 +6 dB")
            for engine, runs in trials.items():
                results = []
                for j, run in enumerate(runs):
                    r = run["rows"][i]
                    extra = samples[engine, c.key][j]
                    writer.writerow(map(cell, [c.key, item["label"], c.gate, item["ms"], c.ref, NAMES[engine],
                                               j+1, r["status"], r["raw"], r["ms"], extra["open_ms"],
                                               r["exact"] if c.ref else None, r["errors"] if c.ref else None,
                                               r["neg_lost"], r["slot_error"] or r["slot_added"],
                                               r["correction_lost"], r["hallucination"], r["intent"], r["candidate"],
                                               item["sha256"]]))
                    result = {k: r[k] for k in ("status", "raw", "ms", "exact", "neg_lost", "slot_error",
                                                 "slot_added", "correction_lost", "hallucination", "term_lost",
                                                 "risky", "candidate", "intent", "same", "good")}
                    results.append(result | extra)
                item["results"][engine] = results
            data["cases"].append(item)
    template = Path(__file__).with_name("report.html").read_text("utf8")
    path = output / "ER-Echo-V3.3-ASR.html"
    path.write_text(template.replace("/*DATA*/", safe_json(data)), "utf8")
    print(path)
