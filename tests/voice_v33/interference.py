"""Secondary local-only replay. The cloud runner accepts none of these mixtures."""
from dataclasses import replace

from .corpus import mix
from .metrics import compare, summarize


GUARDS = ("negative", "other", "quoted_stop", "negated_stop", "conditional", "named_stop",
          "deny", "deny_heal", "deny_attack", "deny_hold", "false_quote", "review")
ORDERS = ("corrected", "change_late", "group", "heal_two")
LEVELS = (0, 6, 12, 18)
PHASES = (0, 400, 800)


def variants(clips):
    by_key = {c.key: c for c in clips}
    bg = by_key["game"].pcm
    for level in LEVELS:
        for phase in PHASES:
            j = phase * 32
            shifted = bg[j:] + bg[:j]
            for key in GUARDS + ORDERS:
                c = by_key[key]
                yield level, phase, c, replace(c, key=f"{key}-{level}-{phase}",
                                               pcm=mix(c.pcm, shifted, level))


def analyze_stress(clips, raw):
    """Keep the original reference and role configuration for parser probes."""
    result = {}
    events = []
    for (level, phase, original, trial), row in zip(variants(clips), raw, strict=True):
        if trial.key != row["key"]:
            raise ValueError("unexpected interference comparison order")
        score = compare(original, dict(row, key=original.key))
        result.setdefault(level, []).append(score)
        if score["unexpected"] or score["risky"]:
            events.append(dict(score, db=level, phase=phase))
    return {level: summarize(rows) for level, rows in result.items()}, events
