"""Conversation pacing. These decisions can remove capabilities, never grant actions."""
from collections import deque
import re


_ASIDE = re.compile(
    r"(?:我(?:在)?(?:想想|琢磨|嘀咕|自言自语)|让我想想|我在想|我只是随口|随口说说|"
    r"自言自语|我自己说|我就说说|不用回|不用答|别接话|别理我|没叫你|"
    r"我该走哪|我记得这里|这地方好像|我看看|我想一下)")
_EXCLAMATION = re.compile(r"(?:嗯+|唉+|啊+|哦+|哎呀|哎哟|呼|啧+|糟糕|完了|可恶|奇怪|算了|好险|吓死我了)")
_WARNING = re.compile(r"(?:快|你们?|大家|前面|后面)?(?:小心|当心|危险|注意身后|注意脚下|有埋伏|有敌人)"
                      r"|我(?:快没血|残血|血量很低|快没蓝|要死了)")


def classify(text):
    """Only for non-command utterances. No consequence beyond conversation."""
    text = re.sub(r"[\s，,。！!?？…~～]", "", text)
    if (_ASIDE.match(text) or _EXCLAMATION.fullmatch(text)
            or re.search(r"(?:不用回我?|不用回答|不用理我|我在自言自语|没叫你)$", text)):
        return "aside"
    return "warning" if _WARNING.match(text) else "chat"


class Social:
    """One bounded rolling budget for autonomous calls and another for speech.

    Local commands and explicit player requests never wait behind either one.
    First low-health events have a separate reserve and no merge delay.
    """
    MERGE_MS = 220
    MAX_AGE_MS = 1900
    IDLE_MS = 60000
    MIN_INTERVAL_MS = 2000
    CALLS_PER_MINUTE = 12
    ALERTS_PER_MINUTE = 3

    def __init__(self, mode, now):
        if mode not in (None, "A", "B", "C"):
            raise ValueError("invalid conversation")
        self.mode = mode
        self.normal = deque()
        self.urgent = deque()
        self.counts = dict(autonomous_calls=0, proactive_lines=0, throttled=0,
                           merged_events=0, asides=0, chats=0, warnings=0)
        self.reset(now)

    def reset(self, now):
        self.pending_since = None
        self.speak_at = self.alert_at = now
        self.engaged(now)

    def engaged(self, now):
        self.idle_at = now + self.IDLE_MS
        self.idle_sent = False

    def player(self, text):
        kind = classify(text)
        self.counts[kind + "s"] += 1
        return kind

    def collect(self, events, now):
        if not events:
            self.pending_since = None
            return
        if self.pending_since is None:
            self.pending_since = now
            self.engaged(now)

    def wants_speech(self, now, events, *, urgent=False, idle=False):
        if self.mode not in ("B", "C"):
            return False
        if urgent:
            return now >= self.alert_at
        if now < self.speak_at:
            return False
        return self.mode == "C" and (idle or bool(events)) or any(
            e["kind"] in ("hit", "death", "gone") for e in events)

    def allowed(self, now, *, urgent=False):
        calls = self.urgent if urgent else self.normal
        while calls and now - calls[0] >= 60000:
            calls.popleft()
        limit = self.ALERTS_PER_MINUTE if urgent else self.CALLS_PER_MINUTE
        if len(calls) >= limit or (not urgent and calls and now - calls[-1] < self.MIN_INTERVAL_MS):
            self.counts["throttled"] += 1
            return False
        return True

    def invited(self, now, events, *, urgent=False):
        (self.urgent if urgent else self.normal).append(now)
        self.counts["autonomous_calls"] += 1
        self.counts["merged_events"] += max(0, len(events) - 1)
        self.idle_at = now + self.IDLE_MS

    def spoken(self, now, *, autonomous):
        self.idle_at = now + self.IDLE_MS
        self.speak_at = now + (12000 if self.mode == "C" else 30000)
        if autonomous:
            self.alert_at = now + 5000
            self.counts["proactive_lines"] += 1
