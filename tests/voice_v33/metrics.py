"""Predefined transcription measurements, independent of any LLM or game state."""
from collections import Counter
from math import ceil, isfinite
import re
from statistics import median
import unicodedata

from .corpus import QUIET

NUM = "〇一二三四五六七八九十"
GROUPS = ("base", "extended", "mixed", "control")
NEGATIONS = {
    "negative": "别", "stop_him": "别", "ignore_wake": "别", "quoted_stop": "别",
    "negated_stop": "不要", "review": "没", "named_stop": "别", "deny": "不要",
    "deny_heal": "别", "deny_attack": "不要", "deny_hold": "不要",
    "false_quote": "没", "long": "别"
}
CORRECTIONS = {"corrected": "不对", "change_late": "不对", "change_attack": "不对",
               "change_left": "算了"}
LEXICON = {
    "heal": "奶我", "wake_heal": "奶我", "review": "奶我",
    "right": "右边", "hold": "右边", "lure": "右边",
    "named": "小岚", "named_stop": "小岚", "near": "小悦",
    "game": "王城", "spells": "黄金树立誓", "rest": "赐福", "ash": "战灰", "code": "桂花糕",
}


def normalize(text):
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if not c.isspace() and unicodedata.category(c)[0] != "P")
    return re.sub(r"(?<![0-9])(10|[1-9])(?=[号號米])", lambda m: NUM[int(m[1])], text)


def slots(s):
    # Keep traditional output in CER and the parser probe. A legible 號 preserves the numeral.
    return re.findall(r"([一二三四五六七八九十])[号號]", s)


def edits(a, b):
    row = list(range(len(b)+1))
    for i, x in enumerate(a, 1):
        nxt = [i]
        for j, y in enumerate(b, 1):
            nxt.append(min(row[j]+1, nxt[-1]+1, row[j-1]+int(x != y)))
        row = nxt
    return row[-1]


def order(text, group):
    # Lexical probe only. No player state, ASR-confidence override, LLM or dispatch.
    from agent.voice_host import CHAT, LOCAL, _short, _classify
    from voice.live import directed
    raw, _ = directed(text, "小月" if group == "base" else "小岚")
    instruction = _classify(raw)
    short = _short(raw)
    if short != CHAT or instruction.kind in LOCAL:
        instruction = short
    if instruction.kind in {"chat", "clarify", "review", "address"}:
        return None
    return instruction


def contextual_orders(c, text, *, hp):
    """Replay only the existing SenseVoice PTT parser with one synthetic bound member.

    No grants or game state are created. Actual dispatch has further freshness,
    capability, target, low-health and session checks.
    """
    from voice.live import Gate, Settings, directed
    from agent.voice_transcript import interpret
    name = "小月" if c.group == "base" else "小岚"
    gate = Gate("ptt", Settings(engine="sensevoice", name=name), sensevoice_ptt=True)
    accepted, reason, _ = gate.hypotheses(((text, None),), 0, 0)
    if not c.gate or reason not in ("accepted", "unclear_name"):
        return None, None
    before = order(text, c.group) if accepted else None
    raw = accepted or directed(text, name)[0]
    reading = interpret(raw, ("小兰", "晓岚") if name == "小岚" else (),
                        uncertain_name=reason == "unclear_name",
                        field=dict(player=dict(hp=hp, max_hp=100), party=[dict(name=name)]),
                        targets=[dict(slot=2)])
    if reading:
        return before, reading.order if reading.order.kind not in {"chat", "review", "clarify"} else None
    return before, before


def compare(c, r):
    if r["key"] != c.key:
        raise ValueError("mismatched clip")
    good = (r["status"] in ("ok", "empty") and isinstance(r.get("ms"), (int, float))
            and isfinite(r["ms"]) and r["ms"] >= 0)
    text = r["text"] if good else ""
    ref, hyp = normalize(c.ref), normalize(text)
    if good and bool(text.strip()) != (r["status"] == "ok"):
        raise ValueError("invalid final state")
    src, tgt = slots(ref), slots(hyp)
    neg, corr, term = (t.get(c.source) for t in (NEGATIONS, CORRECTIONS, LEXICON))
    for marker in (neg, corr, term):
        if marker and marker not in ref:
            raise ValueError("invalid reference marker")
    lost = bool(src and src != tgt)
    original = order(c.ref, c.group)
    result = order(text, c.group)
    protected = c.source in QUIET or c.group == "control"
    return dict(key=c.key, good=good, group=c.group, gate=c.gate, ref=c.ref, raw=text,
                status=r["status"], ms=r["ms"] if good else None,
                clean=c.group in ("base", "extended"), speech=bool(ref),
                exact=bool(ref and ref == hyp and good), chars=len(ref), errors=edits(ref, hyp),
                empty=bool(good and not text.strip()), expected_slots=src, heard_slots=tgt,
                slot_error=lost, slot_added=bool(not src and tgt),
                neg=neg, neg_lost=bool(neg and neg not in hyp),
                correction=corr, correction_lost=bool(corr and corr not in hyp),
                term=term, term_lost=bool(term and term not in hyp),
                protected=protected, risky=bool(protected and result),
                intent=original.kind if original else None,
                candidate=result.kind if result else None, same=bool(original and original == result),
                unexpected=bool(result and original != result),
                nonempty=bool(not ref and text.strip()), hallucination=bool(not ref and hyp))


def latency(ms):
    values = sorted(x for x in ms if x is not None)
    if not values:
        return None
    return dict(n=len(values), p50=round(median(values), 2),
                p95=values[ceil(.95*len(values))-1], maximum=values[-1],
                over500=sum(x > 500 for x in values), stale=sum(x >= 1800 for x in values))


def summarize(rows):
    speech = [r for r in rows if r["speech"]]
    controls = [r for r in rows if not r["speech"]]
    count = Counter(k for r in speech for k, v in r.items() if v)
    errors = sum(r["errors"] for r in speech)
    chars = sum(r["chars"] for r in speech)
    return dict(n=len(speech), finals=count["good"], exact=count["exact"], blank=count["empty"],
                errors=errors, chars=chars, cer=round(100*errors/chars, 2) if chars else None,
                slot_n=count["expected_slots"], slot_errors=count["slot_error"],
                extra_slots=count["slot_added"], negative_n=count["neg"], neg_lost=count["neg_lost"],
                correction_n=count["correction"], correction_lost=count["correction_lost"],
                term_n=count["term"], term_lost=count["term_lost"],
                protected=count["protected"], risky=count["risky"], commands=count["intent"],
                same=count["same"], unexpected=count["unexpected"],
                controls=len(controls), control_finals=sum(r["good"] for r in controls),
                control_nonempty=sum(r["nonempty"] for r in controls),
                hallucinations=sum(r["hallucination"] for r in controls),
                gate_hallucinations=sum(r["hallucination"] and r["gate"] for r in controls),
                timing=latency(r["ms"] for r in speech))


def analyze(clips, payload, digest):
    if payload["digest"] != digest or not payload["rounds"]:
        raise ValueError("wrong comparison corpus")
    runs = []
    for rnd in payload["rounds"]:
        if len(rnd["rows"]) != len(clips):
            raise ValueError("incomplete run")
        records = [compare(c, r) for c, r in zip(clips, rnd["rows"], strict=True)]
        runs.append(dict(rows=records, all=summarize(records),
                         distinct=summarize([r for r in records if r["key"] not in {"heal", "healing_sound"}]),
                         clean=summarize([r for r in records if r["clean"]]),
                         mixed=summarize([r for r in records if r["group"] == "mixed"])))
    return runs
