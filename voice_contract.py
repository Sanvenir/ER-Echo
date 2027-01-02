"""Voice 0.1 public messages. No game writer, credentials or network access."""
from copy import deepcopy
import json
import math
import re
from time import perf_counter

from agent.role import intent_kind
from agent.stdio import _finite, _public_record, _unique, encode, validate as game_validate


VERSION = "0.1"
LIMIT = 262144
MAX_TIME = 2**53 - 1
INPUTS = ("start", "partial", "final", "abort")
BASE = {"v", "kind", "sid", "turn", "epoch", "at_ms"}
# No optional fields on the wire. sid is local to Voice, never a Bridge session ID.
FIELDS = {
    "start": {"source"}, "partial": {"text"}, "final": {"text"}, "abort": set(),
    "play": {"text", "part"}, "played": {"part", "status"}, "stop": set(),
    "decide": {"source", "text", "budget_ms", "view"},
    "reply": {"intent"}, "cancel": set(),
}


def now_ms():
    return int(perf_counter() * 1000)


def require(ok):
    if not ok:
        raise ValueError("invalid voice message")


def integer(n, low=0, high=MAX_TIME):
    return type(n) is int and low <= n <= high


def printable(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() and value.strip()


def identity(message):
    return message["sid"], message["epoch"], message["turn"]


def event(kind, sid, turn, epoch, *, at_ms=None, **payload):
    return validate(dict(v=VERSION, kind=kind, sid=sid, turn=turn, epoch=epoch,
                         at_ms=now_ms() if at_ms is None else at_ms, **payload))


def respond(request, intent, *, at_ms=None):
    return event("reply", request["sid"], request["turn"], request["epoch"],
                 at_ms=at_ms, intent=intent)


def split_intent(intent: dict) -> tuple[dict, str | None]:
    """Separate an accepted Voice intent into an M4 action (or {}) and optional speech."""
    action = intent.copy()
    line = action.pop("say", None)
    return action, line


_MEMBER_DETAIL = {"stamina", "max_stamina", "attacker_id", "damage", "damage_age_ms"}
_CONTACT_DETAIL = {"hp", "max_hp", "boss", "engaged_by", "height_m",
                   "distance_to_me_m", "height_to_me_m"}
_TASKS = ("move", "position", "focus", "cast", "set_rule", "gesture", "cancel")


def _relative(origin, actor):
    """Expose relative distances, never world positions or player heading."""
    start, end = origin.get("pos"), actor.get("pos")
    if not start or not end:
        return None, None, None
    x, y, z = (end[k] - start[k] for k in "xyz")
    heading = origin.get("heading_deg")
    bearing = None
    if heading is not None and (x or z):
        bearing = round((math.degrees(math.atan2(x, z)) - heading + 180) % 360 - 180, 1)
    return round(math.hypot(x, y, z), 2), round(y, 2), bearing


def project(data):
    """Only from role.observation + Host history. Keep names, coordinates and private IDs local."""
    def member(a):
        return {k: a.get(k) for k in ("hp", "max_hp", "fp", "max_fp", "action", "enemy_id")}
    result = data.get("result") or {}
    view = dict(
        persona=data["persona"], mode=data["mode"], goal=data["goal"],
        slots=[a["slot"] for a in data["actors"]], perception=data["perception"],
        player=member(data["player"]),
        party=[dict(member(a), slot=a["target"]["slot"], distance_m=a["distance_m"])
               for a in data["party"]],
        contacts=[{k: c.get(k) for k in ("enemy_id", "source", "distance_m", "bearing_deg", "attacking")}
                  for c in data["contacts"]],
        events=[e["kind"] for e in data.get("events", [])],
        history=data.get("history", [])[-16:],
        result=[dict(slot=r["target"]["slot"], kind=result["tool"], code=r["code"])
                for r in result.get("outcomes", [])],
        actions=data["actions"], can_speak=data["can_speak"])
    if data.get("tactical") is True:
        view.update(tactical=True, in_progress=list(dict.fromkeys(data.get("in_progress", []))))
        me = {}
        for row, actor in zip([view["player"], *view["party"]], [data["player"], *data["party"]]):
            row.update({k: actor.get(k) for k in sorted(_MEMBER_DETAIL)})
            if "slot" not in row:
                continue
            _, height, bearing = _relative(data["player"], actor)
            row.update(height_m=height, bearing_deg=bearing, order_enemy_id=actor.get("order_enemy_id"))
            for key in ("navigation", "occupancy", "exclusive", "native_combat", "combat_order", "rescue_rule", "formation"):
                if key in actor:
                    row[key] = actor[key]
            if row["slot"] in view["slots"]:
                if len(view["slots"]) == 1:
                    me = actor
                row["spells"] = [{k: spell[k] for k in ("spell_id", "slot", "kind", "fp_cost",
                                                       "range_m", "reason")}
                                 for spell in actor.get("spells", [])]
        for row, enemy in zip(view["contacts"], data["contacts"]):
            distance, height, _ = _relative(me, enemy)
            row.update(hp=enemy.get("hp"), max_hp=enemy.get("max_hp"), boss=enemy.get("boss"),
                       engaged_by=enemy.get("engaged_by", []), height_m=enemy.get("height_m"),
                       distance_to_me_m=distance, height_to_me_m=height)
    return deepcopy(view)


def _intent(obj, options=None, slots=None, can_speak=True, protect=False):
    require(type(obj) is dict)
    if slots is None:
        # An unqualified rule can be well-formed in a single-actor session.
        slots = [1] if obj.get("action") == "set_rule" and "slots" not in obj else range(1, 11)
    if "orders" in obj:
        require(type(obj["orders"]) is list and all(type(i) is dict for i in obj["orders"]))
    items = obj.get("orders", [obj])
    for item in items:
        require(isinstance(item.get("action", ""), str))
        if protect and item.get("action") == "gesture":
            require(type(item.get("expression")) is dict
                    and item["expression"].get("name") in ("point", "beckon"))
        if protect and item.get("action") == "set_rule":
            require(type(item.get("rule")) is dict)
        if "slots" in item:
            group = item["slots"]
            require(type(group) is list and group and all(integer(s, 1, 10) and s in slots for s in group)
                    and len(set(group)) == len(group))
        if item.get("action") in ("recall", "cancel", "gesture") and "expression" not in item:
            extra = {"gesture_id"} if item["action"] == "gesture" else set()
            require(item.keys() - {"slots"} == {"action"} | extra)
            if extra:
                require(integer(item["gesture_id"], 0, 999) and item["gesture_id"] not in (20, 23))
        for key in ("policy", "plan", "spell", "rule", "expression"):
            if key in item:
                require(type(item[key]) is dict)
    kind = intent_kind(obj, items if options is None else options, can_speak,
                       [dict(slot=s) for s in slots], protect)
    require(kind != "invalid")
    if options is not None:
        for item in items:
            if not any(k in item for k in ("policy", "plan", "expression")):
                continue
            # M4 normally offers these plans to every actor. Voice also accepts
            # per-slot candidates, so match each addressed actor independently.
            for slot in item.get("slots", slots):
                subset = [a for a in options if slot in a.get("slots", slots)]
                single = item | dict(slots=[slot])
                require(intent_kind(single, subset, False, [dict(slot=slot)], protect) != "invalid")
    return kind


def _reply_intent(obj, options=None, slots=None, can_speak=True, protect=False):
    """Allow one optional line on the reply, never on candidates or individual orders."""
    require(type(obj) is dict)
    if "review" in obj:
        # A request for local, verified feedback is never a game action.
        require(obj.keys() == {"review"} and obj["review"] is True and can_speak)
        return obj
    decision = obj
    if "say" in obj and len(obj) > 1:
        decision, line = split_intent(obj)
        require(("action" in decision or "orders" in decision) and printable(line, 160))
    # Keep pure speech subject to can_speak. An attached line can be muted only
    # after validating both its shape and the entire action against the invitation.
    _intent(decision, options, slots, can_speak, protect)
    return obj if can_speak else decision


def _view(view):
    require(type(view) is dict)
    tactical = view.get("tactical") is True
    require(view.keys() == ({"tactical", "in_progress"} if tactical else set()) | {
        "persona", "mode", "goal", "slots", "perception", "player", "party", "contacts",
        "events", "history", "result", "actions", "can_speak"})
    if tactical:
        active = view["in_progress"]
        require(type(active) is list and len(active) <= len(_TASKS)
                and all(k in _TASKS for k in active) and len(set(active)) == len(active))
    require(printable(view["persona"], 1024) and view["mode"] in ("A", "B", "C")
            and (view["goal"] is None or (view["mode"] == "B" and view["goal"] == "protect"))
            and type(view["can_speak"]) is bool)
    game_validate("perception", view["perception"])
    for key, maximum in dict(slots=10, party=10, contacts=32, events=32, history=16,
                             result=10, actions=5000).items():
        require(type(view[key]) is list and len(view[key]) <= maximum)
    slots = view["slots"]
    require(slots and all(integer(s, 1, 10) for s in slots) and len(set(slots)) == len(slots))
    enemies = set()
    for c in view["contacts"]:
        fields = {"enemy_id", "source", "distance_m", "bearing_deg", "attacking"}
        require(type(c) is dict and c.keys() == (fields | _CONTACT_DETAIL if tactical else fields))
        if tactical:
            public = c.copy()
            for key in ("distance_to_me_m", "height_to_me_m"):
                game_validate("optionalNumber", public.pop(key))
            require(c["distance_to_me_m"] is None or c["distance_to_me_m"] >= 0)
            game_validate("enemy11", dict(public, pos=None))
        game_validate("enemyId", c["enemy_id"])
        require(c["enemy_id"] not in enemies and view["perception"] != "party")
        enemies.add(c["enemy_id"])
        require(c["source"] in ("player_lock", "party_contact")
                or (view["perception"] == "open" and c["source"] == "unconfirmed"))
        require(c["attacking"] is None or integer(c["attacking"], 0, 10))
        for key in ("distance_m", "bearing_deg"):
            game_validate("optionalNumber", c[key])
    party = set()
    for i, a in enumerate([view["player"], *view["party"]]):
        keys = {"hp", "max_hp", "fp", "max_fp", "action", "enemy_id"}
        require(type(a) is dict)
        if tactical:
            keys.update(_MEMBER_DETAIL)
            for key in _MEMBER_DETAIL - {"attacker_id"}:
                game_validate("optionalCount", a[key])
            require(a["attacker_id"] is None or a["attacker_id"] in enemies)
        if i:
            keys.update(("slot", "distance_m"))
            require(integer(a["slot"], 1, 10) and a["slot"] not in party)
            party.add(a["slot"])
            game_validate("optionalNumber", a["distance_m"])
            if tactical:
                keys.update(("height_m", "bearing_deg", "order_enemy_id"))
                for key in ("navigation", "occupancy", "exclusive", "native_combat", "combat_order", "rescue_rule", "formation"):
                    if key in a:
                        keys.add(key)
                        if key in ("exclusive", "native_combat"):
                            require(type(a[key]) is bool)
                        else:
                            game_validate(key, a[key])
                for key in ("height_m", "bearing_deg"):
                    game_validate("optionalNumber", a[key])
                require(a["bearing_deg"] is None or -180 <= a["bearing_deg"] <= 180)
                require(a["order_enemy_id"] is None or a["order_enemy_id"] in enemies)
                if a["slot"] in slots:
                    keys.add("spells")
                    game_validate("spells", a["spells"])
        require(a.keys() == keys)
        for key in ("hp", "max_hp", "fp", "max_fp"):
            game_validate("optionalCount", a[key])
        game_validate("partyAction", a["action"])
        require(a["enemy_id"] is None or a["enemy_id"] in enemies)
    require(set(slots) <= party)
    for e in view["events"]:
        require(_public_record(0, e, e))
    for key in ("history", "result"):
        for row in view[key]:
            keys = {"slot", "kind", "code"}
            require(type(row) is dict and row.keys() == (keys | {"age_ms"} if key == "history" else keys))
            require(row["slot"] in [0, *slots] and _public_record(row["slot"], row["kind"], row["code"]))
            if key == "history":
                require(integer(row["age_ms"]))
            else:
                require(row["slot"] in slots and row["kind"] in _TASKS)
    require(len({r["slot"] for r in view["result"]}) == len(view["result"])
            and len({r["kind"] for r in view["result"]}) <= 1)
    for a in view["actions"]:
        require(_intent(a, slots=slots) not in ("silent", "say", "orders"))
        for arg in ("policy", "spell"):
            target = a.get(arg, {}).get("enemy_id")
            require(target is None or target in enemies)


def validate(m):
    """Check shape and safe projection. Temporal and world validity belong to R."""
    try:
        require(type(m) is dict and m.get("v") == VERSION and m.get("kind") in FIELDS)
        k = m["kind"]
        require(m.keys() == BASE | FIELDS[k] and isinstance(m["sid"], str)
                and re.fullmatch("[a-zA-Z0-9_-]{1,64}", m["sid"]))
        require(integer(m["turn"], 1) and integer(m["epoch"]) and integer(m["at_ms"]))
        if k == "start":
            require(m["source"] in ("text", "ptt", "wake", "open", "free"))
        if k in ("partial", "final", "play"):
            require(printable(m["text"], 160 if k == "play" else 512))
        if k in ("play", "played"):
            require(integer(m["part"], 1, 16))
        if k == "played":
            require(m["status"] in ("done", "interrupted", "failed"))
        if k == "decide":
            require(m["source"] in ("player", "event", "review", "free", "wake"))
            require(m["text"] == "" if m["source"] == "event" else printable(m["text"], 512))
            require(integer(m["budget_ms"], 1, 30000))
            _view(m["view"])
            if m["source"] == "review":
                require(not m["view"]["actions"])
            if m["source"] == "event" and not (m["view"]["mode"] == "C" or m["view"]["goal"]):
                require(not m["view"]["actions"])
        if k == "reply":
            _reply_intent(m["intent"])
        require(len(encode(m)) <= LIMIT)
    except (KeyError, AttributeError, TypeError, OverflowError, RecursionError, IndexError) as exc:
        raise ValueError("invalid voice message") from exc
    return m


def accept(request, reply, *, at_ms=None):
    """Call at the consumer, also check live epoch, scope and candidates before writing."""
    validate(request)
    validate(reply)
    require(request["kind"] == "decide" and reply["kind"] == "reply"
            and identity(request) == identity(reply))
    now = now_ms() if at_ms is None else at_ms
    require(integer(now) and request["at_ms"] <= reply["at_ms"] <= now
            and now - request["at_ms"] < request["budget_ms"])
    v = request["view"]
    if "review" in reply["intent"]:
        require(request["source"] in ("free", "wake"))
    intent = _reply_intent(reply["intent"], v["actions"], v["slots"], v["can_speak"],
                           request["source"] == "event" and v["mode"] == "B")
    return deepcopy(intent)


def loads(line):
    require(isinstance(line, bytes) and len(line) <= LIMIT and line.count(b"\n") == 1
            and line.endswith(b"\n"))
    try:
        return validate(json.loads(line.decode("utf-8"), object_pairs_hook=_unique,
                                   parse_float=_finite, parse_constant=_finite))
    except RecursionError as exc:
        raise ValueError("invalid voice message") from exc
