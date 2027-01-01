"""Small local, game-bound action journal. Only allowlisted values reach the writer."""
import json
import queue
import re
import threading
import time

from agent.stdio import DEFS


MAX_BYTES = 1024 * 1024
KEEP = 3
MAX_AGE = 72 * 3600
_ACTIONS = {"focus", "cast", "set_rule", "recall", "move", "gesture", "position", "cancel",
            "orders", "silent", "say", "review", "invalid", "retreat", "resume"}
_MODES = {"once", "follow", "hold", "cease", "resume", "retreat", "force", "weights",
          "self", "player", "enemy", "rescue"}
_COMMANDS = _ACTIONS | {"lock", "heal", "protect", "interpret", "clarify", "chat",
                        "beckon", "follow", "switch", "stop_focus", "redirect"}
_SOURCES = {"text", "ptt", "free", "wake", "open", "player", "event", "review", "local", "provider"}
_OUTCOMES = {s["properties"]["state"]["const"]: s["properties"]["code"]["enum"]
             for s in DEFS["outcome"]["oneOf"]}
_REASONS = {"expired input", "provider changed", "speech_local_only", "transfer interrupted",
            "stop interrupted", "not_granted or unsupported", "pending", "invalid voice observation",
            "invalidated", "model_error", "stale speech", "stale", "unavailable", "ambiguous address",
            "wrong direction", "missing lock preference", "player order expired or unavailable",
            "interrupted", "pact changed", "unsafe_speech", "group unavailable", "recovered",
            "session_changed", "unknown_result", "not_found", "disconnected", "actor lifecycle",
            "waiting for game frame", "game frame restored", "session lost", "control or binding changed",
            "idle", "active", "ready", "paused", "not_granted", "lost_reference", "possible_heal",
            "uncertain", "unclear_name", "ambiguous_name", "no_fp", "unclear_direction",
            "stale_control", "stale_context", "TimeoutError", "ValueError", "OSError", "warmup",
            "ambiguous", "group_blocked", "no_lock", "lock_changed", "identify_target", "ask_action",
            "unverified_task", "transfer_failed", "position_reference", "position_range", "unclear_review",
            "memory changed", "speech stopped", "low hp", "target changed", "timeout", "preempted",
            "new result", "possible_slot"} | set(_OUTCOMES["failed"])
_AUDIO = {"speech", "accepted", "echo", "inactive", "busy", "stale", "aborted", "recognizer_error",
          "low_confidence", "unclear_name", "awake", "not_awake", "unrecognized", "unscored",
          "unavailable", "not_addressed", "load_failed", "key_unavailable"}


def _label(value, allowed):
    return value if type(value) is str and value in allowed else "other"


def _slots(values):
    return [n for n in values if type(n) is int and 1 <= n <= 10][:10]


def _action(item):
    action = _label(item.get("action", item.get("tool")), _ACTIONS)
    if action == "set_rule" and "rule" in item:
        rule = item["rule"]
        if rule.get("standing") is False:
            return "set_rule:clear"
        pct = rule.get("hp_pct")
        if type(pct) is int and 10 <= pct <= 90:
            return f"set_rule:{'standing' if rule.get('standing') is True else 'timed'}:{pct}"
    for key, field in (("spell", "aim"), ("policy", "mode"), ("plan", "mode")):
        if key in item:
            return action + ":" + _label(item[key].get(field), _MODES)
    return action


def _numbers(data, *names):
    return {k: data[k] for k in names if type(data.get(k)) is int and 0 <= data[k] < 2**53}


class ActionLog:
    """One instance per watched console, spanning Bridge reconnects."""

    def __init__(self, folder):
        self.folder = folder
        self._orders = {}
        self._counter = 0
        self.started = time.time_ns() // 1_000_000
        self._stamp = self.started - 1
        self._queue = queue.Queue(maxsize=256)
        self._thread = threading.Thread(target=self._write, daemon=True)
        self._thread.start()
        self("start", {})

    def __call__(self, kind, data, *, input_turn=None):
        # Project on the event loop. The queue never holds an original payload.
        try:
            row = self._project(kind, data)
            if row is not None:
                if type(input_turn) is int and 0 < input_turn < 2**53:
                    row["input_turn"] = input_turn
                self._queue.put_nowait(dict(at_ms=time.time_ns() // 1_000_000,
                                            start_ms=self.started, event=kind, **row))
        except (AttributeError, KeyError, TypeError, ValueError, queue.Full):
            pass  # No logging failure may reject an input or delay a game write.

    def _project(self, kind, data):
        if kind == "start":
            return {}
        if kind == "discard":
            return dict(reason=_label(data, _REASONS))
        if kind == "unchanged":
            return dict(action=_label(data, _ACTIONS))
        if kind == "audio":
            if data.get("state") in _AUDIO:
                return dict(state=data["state"], **_numbers(data, "turn", "asr_ms", "speech_ms"))
            return None
        if kind in ("voice_input", "voice_route"):
            return dict(command=_label(data["kind"], _COMMANDS), origin=_label(data["origin"], _SOURCES),
                        **_numbers(data, "input_turn", "turn", "epoch"))
        if kind == "offered":
            view = data["view"]
            actors = []
            for actor in view["party"]:
                if actor["slot"] not in view["slots"]:
                    continue
                item = _numbers(actor, "slot", "hp", "max_hp", "fp")
                if type(actor.get("native_combat")) is bool:
                    item["native_combat"] = actor["native_combat"]
                if "combat_order" in actor:
                    item["combat_order"] = _label(actor["combat_order"], ("free", "cease", "retreat"))
                if actor.get("rescue_rule"):
                    item["rescue_rule"] = _numbers(actor["rescue_rule"], "spell_id", "hp_pct")
                distance = actor.get("distance_m")
                if type(distance) in (float, int) and 0 <= distance <= 10000:
                    item["distance_m"] = round(distance, 2)
                actors.append(item)
            return dict(source=_label(data["source"], _SOURCES), **_numbers(data, "turn", "epoch"),
                        actions=sorted({_action(a) for a in view["actions"]}),
                        player=_numbers(view["player"], "hp", "max_hp"), actors=actors)
        if kind == "selected":
            intent = data["intent"]
            items = intent.get("orders", [intent] if "action" in intent else [])
            return dict(actions=[dict(action=_action(a), slots=_slots(a.get("slots", []))) for a in items],
                        speech="say" in intent, review="review" in intent, **_numbers(data, "turn", "epoch"))
        if kind == "provider_time":
            return dict(status=_label(data["status"], ("returned", "failed", "cancelled")),
                        **_numbers(data, "turn", "epoch", "elapsed_ms"))
        if kind in ("clarify", "voice_reset", "provider_error"):
            reason = data.get("reason", data.get("error", data.get("stage")))
            return dict(reason=_label(reason, _REASONS), **_numbers(data, "turn", "epoch", "elapsed_ms"))
        if kind in ("player_wait", "voice_decision"):
            return dict(action=_action(data), slots=_slots(data.get("slots", [])),
                        source=_label(data.get("source", "player"), _SOURCES),
                        **_numbers(data, "turn", "input_turn", "epoch", "elapsed_ms"))
        if kind == "submit":
            self._counter += 1
            self._orders[data["request_id"]] = self._counter
            if len(self._orders) > 256:
                self._orders.pop(next(iter(self._orders)))
            return dict(order=self._counter, action=_action(data),
                        slots=_slots(t["slot"] for t in data["targets"]),
                        **_numbers(data.get("spell", data.get("rule", {})), "spell_id", "hp_pct"))
        if kind == "error":
            return dict(order=self._orders.get(data["request_id"]), reason=_label(data.get("code"), _REASONS))
        if kind == "receipt":
            outcomes = []
            for item in data["outcomes"]:
                state = _label(item["state"], _OUTCOMES)
                outcomes.append(dict(state=state, code=_label(item["code"], _OUTCOMES.get(state, ())),
                                     **_numbers(item["target"], "slot")))
            return dict(order=self._orders.get(data["request_id"]), outcomes=outcomes,
                        **_numbers(data, "revision"))
        return None

    def _open(self):
        self._stamp = max(self._stamp + 1, time.time_ns() // 1_000_000)
        # Exclusive creation avoids following an existing file or link.
        path = self.folder / f"voice-actions-{self._stamp}.jsonl"
        file = path.open("xb", buffering=0)
        try:
            names = sorted((p for p in self.folder.glob("voice-actions-*.jsonl")
                            if re.fullmatch(r"voice-actions-[0-9]{13}\.jsonl", p.name)
                            and p != path and not p.is_symlink() and p.is_file()), reverse=True)
            for index, old in enumerate(names):
                if index >= KEEP - 1 or time.time() - old.stat().st_mtime > MAX_AGE:
                    old.unlink(missing_ok=True)
        except OSError:
            pass
        return file

    def _write(self):
        try:
            payload = None
            while True:
                with self._open() as file:
                    if payload:
                        file.write(payload)
                    while True:
                        row = self._queue.get()
                        if row is None:
                            return
                        payload = (json.dumps(row, separators=(",", ":")) + "\n").encode("ascii")
                        if file.tell() + len(payload) > MAX_BYTES:
                            break
                        file.write(payload)
        except OSError:
            pass

    def close(self):
        try:
            self._queue.put(None, timeout=.1)
        except queue.Full:
            return
        self._thread.join(.25)
