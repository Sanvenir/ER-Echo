"""Local player choices and the small, non-authoritative model interface."""
from dataclasses import dataclass
from copy import deepcopy
import math
import re


@dataclass(frozen=True)
class Role:
    slots: tuple[int, ...] | str
    mode: str = "C"
    goal: str | None = None
    persona: str = "你是跟随玩家探险的队友。留意同伴，战斗中说话简短，尊重玩家指挥。"
    tactical: bool = False

    def __post_init__(self):
        if type(self.tactical) is not bool:
            raise ValueError("expected a tactical mode switch")
        if self.mode not in ("A", "B", "C"):
            raise ValueError("invalid mode")
        if self.goal is not None and (self.mode != "B" or self.goal != "protect"):
            raise ValueError("only B supports the protect goal")
        if self.slots != "all" and (
            not isinstance(self.slots, tuple) or not self.slots
            or not all(type(s) is int and 1 <= s <= 10 for s in self.slots)
            or len(set(self.slots)) != len(self.slots)
        ):
            raise ValueError("expected distinct slots 1..10 or all")

    @property
    def proactive(self):
        return self.mode == "C" or self.goal == "protect"

    def bind(self, field):
        """Resolve the *player's* scope. Never silently reduce an explicit group."""
        grants = {t["slot"]: t for t in field["grants"]}
        party = {a["target"]["slot"]: a for a in field["party"]}
        if len(grants) != len(field["grants"]) or len(party) != len(field["party"]):
            raise ValueError("ambiguous slot")
        if len({a["target"]["actor_id"] for a in field["party"]}) != len(party):
            raise ValueError("ambiguous actor")
        slots = sorted(grants) if self.slots == "all" else self.slots
        if not slots or any(s not in grants for s in slots):
            return []
        targets = [grants[s] for s in slots]
        if any(s not in party or party[s]["target"] != grants[s]
               or not alive(party[s]) for s in slots):
            return []
        return targets


def alive(actor):
    return actor and actor["hp"] > 0 and actor["action"] != "down"


def focus(mode, enemy_id=None, *, protect=100, assist=0, finish=0, spread=0, chase_m=15):
    return dict(action="focus", policy=dict(mode=mode, enemy_id=enemy_id, protect=protect,
                assist=assist, finish=finish, spread=spread, hold_ms=1200, chase_m=chase_m))


def position(mode, forward_m=0, right_m=0):
    near, far = (1, 2) if mode == "formation" else (2, 5)
    return dict(action="position", plan=dict(mode=mode, forward_m=forward_m, right_m=right_m,
                near_m=near, far_m=far, chase_m=15))


def can_cease(field, targets):
    return (len(targets) == 1 and field["abilities"].get("position")
            and any(a["target"] == targets[0] and (
                        a.get("native_combat") is True or
                        field["abilities"].get("formation") and a.get("exclusive")
                        and a.get("combat_order") == "free" and a.get("formation", {}).get("state") == "moving")
                    and not a.get("task_id") and alive(a) for a in field["party"]))


def visible(field):
    if field["perception"] == "party":
        return {}
    return {e["enemy_id"]: e for e in field["contacts"]
            if (e["source"] in ("player_lock", "party_contact") or field["perception"] == "open")
            and re.fullmatch(r"E[1-9][0-9]{0,14}", e["enemy_id"])}


def resolve_order(order, field):
    """Resolve player shorthand once. Models can only pick concrete public IDs."""
    order = deepcopy(order)
    player = field["player"]
    selectors = {"lock": player.get("enemy_id"), "attacker": player.get("attacker_id")}
    selectors.update({f"ally{a['target']['slot']}": a.get("enemy_id") for a in field["party"]})
    items = order.get("orders", [order]) if isinstance(order, dict) else []
    for item in items if isinstance(items, list) else []:
        spell = item.get("spell") if isinstance(item, dict) else None
        if isinstance(spell, dict) and spell.get("aim") == "enemy":
            ref = spell.get("enemy_id")
            if isinstance(ref, str) and ref in selectors:
                spell["enemy_id"] = selectors[ref]
        policy = item.get("policy") if isinstance(item, dict) else None
        if isinstance(policy, dict) and policy.get("mode") in ("force", "prefer"):
            ref = policy.get("enemy_id")
            if isinstance(ref, str) and ref in selectors:
                policy["enemy_id"] = selectors[ref]
    return order


def player_threat(player, contact):
    """Match the game's five-second damage window, using only public evidence."""
    if contact.get("hp") == 0:
        return False
    attacking = contact.get("attacking")
    if type(attacking) is int and attacking == 0:
        return True
    damage, age = player.get("damage"), player.get("damage_age_ms")
    return (player.get("attacker_id") == contact["enemy_id"]
            and type(damage) is int and damage > 0
            and type(age) is int and 0 <= age <= 5000)


def _priorities(field):
    """Keep the lock and current threats ahead of incidental nearby contacts."""
    player = field["player"]
    return sorted((e for e in visible(field).values() if (e.get("hp") or 0) > 0),
                  key=lambda e: (e["enemy_id"] != player.get("enemy_id"),
                                 not player_threat(player, e), e["source"] == "unconfirmed",
                                 e["distance_m"] if e["distance_m"] is not None else math.inf))


def pursuit_height_ok(actor, target, extended):
    """Allow a slope, never infer reachability merely from matching floors."""
    height = abs(actor["y"] - target["y"])
    if not extended:
        return height <= 6
    horizontal = math.hypot(actor["x"] - target["x"], actor["z"] - target["z"])
    return (height <= 12 and (height <= 6 or horizontal >= height * 2)
            and (height <= 2 or math.hypot(height, horizontal) >= height + 1))


def focus_options(field, targets, protect_only=False):
    """Apply the game's player-centered leash and companion-relative height check."""
    if not targets or not field["abilities"].get("focus"):
        return []
    extended = field["abilities"].get("formation", False)
    limit = 50 if extended else 35
    actors = [a for a in field["party"] if a["target"] in targets]
    if len(actors) != len(targets) or any(
            not alive(a) or not a["pos"] or a["distance_m"] is None or a["distance_m"] > limit + 2
            for a in actors):
        return []
    player = field["player"]
    outer = max(a["distance_m"] for a in actors)
    options = []
    lock_radius = threat_radius = 0
    count = 0
    for contact in _priorities(field):
        distance = contact["distance_m"]
        if (distance is None or distance > limit or not contact["pos"]
                or any(not pursuit_height_ok(a["pos"], contact["pos"], extended) for a in actors)):
            continue
        threat = player_threat(player, contact)
        if protect_only and not threat:
            continue
        # A moving player or enemy can cross the initial distance + 3 m
        # within one attack. Scoped controllers use the whole permitted area.
        # Older games retain their original, shorter engagement contract.
        radius = (limit if all(a.get("exclusive") for a in actors)
                  else min(limit, max(15, math.ceil(max(distance, outer) + 3))))
        enemy = contact["enemy_id"]
        options.append(focus("force", enemy, chase_m=radius))
        if not protect_only:
            options.append(focus("prefer", enemy, chase_m=radius))
            if enemy == player.get("enemy_id"):
                lock_radius = radius
            if threat:
                threat_radius = max(threat_radius, radius)
        count += 1
        if count == 6:
            break
    if lock_radius:
        options.append(focus("weights", protect=0, assist=100, chase_m=lock_radius))
    if threat_radius:
        options.append(focus("weights", protect=100, chase_m=threat_radius))
    return options


def tactical_choices(field, protect_only, *, targets=None):
    options = []
    abilities = field["abilities"]
    if targets is not None:
        options.extend(focus_options(field, targets, protect_only))
    elif abilities.get("focus") and field["perception"] != "party":
        for enemy_id, contact in visible(field).items():
            if protect_only:
                # Only force fixes the target. Prefer and weights may retarget.
                if player_threat(field["player"], contact):
                    options.append(focus("force", enemy_id))
            else:
                options.extend(focus(mode, enemy_id) for mode in ("prefer", "force"))
        if not protect_only:
            options.append(focus("weights"))
    if abilities.get("position"):
        modes = ("follow",) if protect_only else ("once", "hold", "follow")
        options.extend(position(mode, -2, 0) for mode in modes)
    return options


EXPRESSION_IDS = {"point": 20, "beckon": 23, "cheer": 60, "point_down": 22,
                  "rest": 92, "happy": 60, "calm": 92}


def expression(name, hold_ms=0):
    return dict(action="gesture", expression=dict(name=name, hold_ms=hold_ms))


def valid_expression(value):
    if not isinstance(value, dict) or value.keys() != {"name", "hold_ms"}:
        return False
    name, hold = value["name"], value["hold_ms"]
    return (isinstance(name, str) and name in EXPRESSION_IDS and type(hold) is int
            and (hold == 0 or (EXPRESSION_IDS[name] == 92 and 500 <= hold <= 10000)))


def cast(spell_id, aim, enemy_id=None):
    return dict(action="cast", spell=dict(spell_id=spell_id, aim=aim, enemy_id=enemy_id))


def rule(spell_id, hp_pct=40, cooldown_ms=5000):
    return dict(action="set_rule", rule=dict(hp_pct=hp_pct, spell_id=spell_id, cooldown_ms=cooldown_ms))


def valid_spell(value):
    if (not isinstance(value, dict) or value.keys() != {"spell_id", "aim", "enemy_id"}
            or not _integers(value, {"spell_id": (1, 2147483647)})):
        return False
    if value["aim"] == "enemy":
        return (isinstance(value["enemy_id"], str)
                and re.fullmatch(r"E[1-9][0-9]{0,14}", value["enemy_id"]) is not None)
    return value["aim"] in ("self", "player", "rescue") and value["enemy_id"] is None


def valid_rule(value):
    bounds = dict(spell_id=(1, 2147483647), hp_pct=(10, 90), cooldown_ms=(1000, 30000))
    return (isinstance(value, dict) and value.keys() - {"standing"} == bounds.keys()
            and type(value.get("standing", False)) is bool and _integers(value, bounds))


def equipped_spells(actor):
    """Prefer a ready copy over an exhausted or locked duplicate, as in the game."""
    result = {}
    for s in sorted(actor.get("spells", []),
                    key=lambda s: (s["reason"] == "unsupported", s["reason"] != "ready")):
        result.setdefault(s["spell_id"], s)
    return result


def spell_error(actor, equipped, aim, contact=None):
    """Check what a public observation proves. Game execution still has final say."""
    if equipped is None:
        return "not_equipped"
    kind = equipped["kind"]
    if kind == "unsupported" or equipped["reason"] == "unsupported":
        return "unsupported"
    if ((aim in ("rule", "player", "rescue")) and kind != "heal"
            or aim == "self" and kind not in ("heal", "buff")
            or aim == "enemy" and kind not in ("sorcery", "incantation")):
        return "wrong_target"
    # A local rescue rule may return and wait for FP. All other spell
    # prerequisites must hold before it can be armed.
    if aim == "rule" and equipped["reason"] in ("ready", "no_fp"):
        return None
    if equipped["reason"] != "ready":
        return equipped["reason"]
    if actor["fp"] < equipped["fp_cost"]:
        return "no_fp"
    if aim == "self":
        return None
    if aim in ("player", "rescue"):
        distance = actor["distance_m"]
        # Only a game advertising persistent combat orders also supports
        # approaching an ally as part of the same cast.
        if distance is not None and "combat_order" in actor:
            return None if distance <= 35 else "out_of_range"
    elif aim == "enemy":
        if not contact or contact.get("hp") == 0:
            return "not_found"
        if not actor["pos"] or not contact["pos"]:
            return "unavailable"
        distance = math.dist([actor["pos"][k] for k in "xyz"], [contact["pos"][k] for k in "xyz"])
    else:
        return "wrong_target"
    if distance is None:
        return "unavailable"
    return None if distance <= equipped["range_m"] else "out_of_range"


def magic_choices(field, targets, protect_only, *, tactical=False):
    abilities = field["abilities"]
    contacts = _priorities(field) if tactical else visible(field).values()
    options = []
    for actor in field["party"]:
        if actor["target"] not in targets:
            continue
        group = {"slots": [actor["target"]["slot"]]} if len(targets) > 1 else {}
        standing = tactical and "combat_order" in actor
        if standing and abilities.get("set_rule") and actor.get("rescue_rule"):
            options.append(dict(action="set_rule", rule=dict(actor["rescue_rule"], standing=False)) | group)
        for sid, s in equipped_spells(actor).items():
            kind = s["kind"]
            if abilities.get("set_rule") and not spell_error(actor, s, "rule"):
                if standing:
                    for pct in (40, 70):
                        spec = rule(sid, pct)
                        spec["rule"]["standing"] = True
                        options.append(spec | group)
                else:
                    options.append(rule(sid) | group)
            if not abilities.get("cast"):
                continue
            if kind == "heal" and not spell_error(actor, s, "player"):
                options.append(cast(sid, "player") | group)
                if standing and not protect_only:
                    options.append(cast(sid, "rescue") | group)
            if protect_only:
                continue
            if kind in ("buff", "heal") and not spell_error(actor, s, "self"):
                options.append(cast(sid, "self") | group)
            if kind in ("sorcery", "incantation"):
                count = 0
                for contact in contacts:
                    if not spell_error(actor, s, "enemy", contact):
                        options.append(cast(sid, "enemy", contact["enemy_id"]) | group)
                        count += 1
                        if tactical and count == 4:
                            break
    return options


def expression_safe(field, targets, events, *, player_priority=False):
    actors = [a for a in field["party"] if a["target"] in targets]
    # Outside combat an explicit expression may follow a cast or another
    # gesture. Keep the normal safety gate on automatic actions.
    allow_finish = player_priority and not any(
        e.get("engaged_by") or e.get("attacking") is not None for e in field["contacts"])
    return (bool(actors) and not any(e["kind"] in ("hit", "death", "player_low_hp") for e in events)
            and field["player"]["action"] in ("idle", "moving")
            and all(a["action"] in ("idle", "moving")
                    or allow_finish and a["action"] in ("casting", "gesture") for a in actors))


def expression_choices(field, protect_only):
    ids = field["abilities"]["gesture_ids"]
    return [expression(name) for name, number in EXPRESSION_IDS.items() if number in ids
            and (not protect_only or name in ("point", "beckon"))]


def choices(role, field, pending, evidence=False, explicit=False, *, events=(), result=None,
            player_priority=False):
    options = []
    abilities = field["abilities"]
    targets = role.bind(field)
    # A player's voice turn can select a successor while the single writer
    # waits for an older receipt. A proposal never grants an immediate write.
    planning = explicit and player_priority
    if role.tactical and (not targets or pending and not explicit):
        return []
    if planning and (not targets or any(
            r.detached or not r.targets or any(t not in targets for t in r.targets)
            for r in pending.values())):
        return []
    if pending:
        if abilities["cancel"]:
            for request in pending.values():
                if request.tool == "cancel" or request.cancel_sent or request.detached:
                    continue
                if role.tactical and not planning and (request.receipt is None or any(
                        target not in targets for target in request.targets)):
                    continue
                cancel = {"action": "cancel"}
                if len(pending) > 1:
                    cancel["slots"] = [t["slot"] for t in request.targets]
                if cancel not in options:
                    options.append(cancel)
        # Callers without a queue may only replace acknowledged tasks with
        # native replacement support. Keep armed rules on autonomous turns.
        replaceable = ("focus", "position", "set_rule") if role.tactical and explicit else ("focus", "position")
        if not planning and any(r.tool not in replaceable or r.receipt is None or r.detached or r.cancel_sent
                                or role.tactical and any(t not in targets for t in r.targets)
                                for r in pending.values()):
            return options
    protect_only = not explicit and role.mode == "B"
    can_gesture = (planning or not pending) and (
        (not role.tactical and "cast" not in abilities)
        or expression_safe(field, targets, events, player_priority=planning))
    if not evidence and (explicit or role.proactive):
        if abilities["recall"]:
            options.append({"action": "recall"})
        if not role.tactical and can_gesture and (explicit or role.mode == "C"):
            options.extend({"action": "gesture", "gesture_id": g}
                           for g in abilities["gesture_ids"] if g not in (20, 23))
        options.extend(tactical_choices(field, protect_only, targets=targets if role.tactical else None))
        if explicit and role.tactical and not pending and can_cease(field, targets):
            options.append(position("cease"))
        if explicit and role.tactical and len(targets) == 1 and abilities.get("position"):
            actor = next(a for a in field["party"] if a["target"] == targets[0])
            if actor.get("combat_order") and actor.get("exclusive"):
                options.append(position("retreat"))
                if actor["combat_order"] != "free":
                    options.append(position("resume"))
                elif abilities.get("formation"):
                    options.append(position("formation", -3, 0))
                if abilities.get("formation") and actor.get("formation"):
                    options.append(position("disband"))
        if abilities.get("cast") or abilities.get("set_rule"):
            options.extend(magic_choices(field, targets, protect_only, tactical=role.tactical))
    if can_gesture and (explicit or role.proactive) and (role.tactical or "cast" in abilities):
        # A verified result may prompt one expression. Never chain emotes.
        if not evidence or (result and result["outcomes"] and all(
                r["state"] == "completed" and r["code"] in ("target_down", "effect_observed")
                for r in result["outcomes"])):
            options.extend(expression_choices(field, protect_only))
    return options


def observation(role, field, targets, events, pending, result):
    # Never pass through a tool envelope, whole trace, request IDs or host state.
    contacts = visible(field)

    def member(actor):
        if actor is None:
            return None
        public = {k: v for k, v in actor.items() if k not in ("task_id", "travel_heading_deg")}
        for key in ("enemy_id", "attacker_id", "order_enemy_id"):
            if key in public and public[key] not in contacts:
                public[key] = None
        return public
    return deepcopy(dict(
        persona=role.persona, mode=role.mode, goal=role.goal, actors=targets,
        perception=field["perception"], player=member(field["player"]),
        party=[member(a) for a in field["party"]], contacts=list(contacts.values()), events=events,
        in_progress=[item.tool for item in pending.values()], result=result,
        actions=choices(role, field, pending, evidence=bool(result) and not events, events=events, result=result),
        can_speak=not pending,
    ))


WEIGHTS = ("protect", "assist", "finish", "spread")


def _integers(obj, bounds):
    return all(type(obj.get(k)) is int and lo <= obj[k] <= hi for k, (lo, hi) in bounds.items())


def valid_policy(policy, protect_only=False):
    bounds = {key: (0, 100) for key in WEIGHTS}
    bounds.update(hold_ms=(0, 5000), chase_m=(3, 50))
    if (not isinstance(policy, dict) or policy.keys() != bounds.keys() | {"mode", "enemy_id"}
            or not _integers(policy, bounds)):
        return False
    if protect_only and (policy["mode"] != "force"
                         or any(policy[k] for k in ("assist", "finish", "spread"))):
        return False
    if policy["mode"] == "weights":
        return policy["enemy_id"] is None and any(policy[k] for k in WEIGHTS)
    return (policy["mode"] in ("force", "prefer") and isinstance(policy["enemy_id"], str)
            and re.fullmatch(r"E[1-9][0-9]{0,14}", policy["enemy_id"]) is not None)


def valid_plan(plan, protect_only=False):
    bounds = dict(forward_m=(-30, 30), right_m=(-30, 30), near_m=(1, 6),
                  far_m=(2, 12), chase_m=(3, 50))
    if (not isinstance(plan, dict) or plan.keys() != bounds.keys() | {"mode"}
            or plan["mode"] not in ("once", "hold", "follow", "cease", "retreat", "resume",
                                    "formation", "disband", "scout") or not _integers(plan, bounds)):
        return False
    if plan["mode"] == "scout":
        return (not protect_only and (plan["forward_m"], plan["right_m"]) in ((16, 0), (12, -3), (12, 3))
                and (plan["near_m"], plan["far_m"], plan["chase_m"]) == (2, 5, 15))
    radius_squared = plan["forward_m"] ** 2 + plan["right_m"] ** 2
    if plan["mode"] in ("cease", "retreat", "resume", "disband") and radius_squared:
        return False
    if protect_only and (plan["mode"] != "follow" or radius_squared > 9 or plan["far_m"] > 6):
        return False
    return radius_squared <= 900 and plan["near_m"] < plan["far_m"] <= plan["chase_m"]


def _magic_allowed(item, slots, options, protect_only):
    kind = item["action"]
    key = "spell" if kind == "cast" else "rule"
    if item.keys() - {"slots"} != {"action", key}:
        return False
    value = item[key]
    if kind == "cast":
        if not valid_spell(value) or (protect_only and value["aim"] != "player"):
            return False
    elif not valid_rule(value) or len(slots) != 1:
        return False
    allowed = set()
    for action in options:
        if action["action"] != kind or action[key]["spell_id"] != value["spell_id"]:
            continue
        if (kind == "cast" or "standing" in value or "standing" in action[key]) and action[key] != value:
            continue
        allowed.update(action.get("slots", slots))
    return all(s in allowed for s in slots)


def _tactic_allowed(item, options, protect_only, slots):
    kind = item.get("action")
    if kind in ("cast", "set_rule"):
        return _magic_allowed(item, slots, options, protect_only)
    if kind == "gesture" and item.keys() - {"slots"} == {"action", "expression"}:
        expr = item["expression"]
        return (valid_expression(expr) and any(a.get("expression", {}).get("name") == expr["name"]
                                                for a in options))
    if kind == "focus":
        p = item.get("policy")
        return (item.keys() - {"slots"} == {"action", "policy"} and valid_policy(p, protect_only)
                and any(a["action"] == kind and a["policy"]["mode"] == p["mode"]
                        and a["policy"]["enemy_id"] == p["enemy_id"] for a in options))
    if kind == "position":
        p = item.get("plan")
        if isinstance(p, dict) and p.get("mode") == "scout":
            return (item.keys() - {"slots"} == {"action", "plan"} and valid_plan(p, protect_only)
                    and any(a.get("action") == kind and a.get("plan") == p for a in options))
        return (item.keys() - {"slots"} == {"action", "plan"} and valid_plan(p, protect_only)
                and any(a["action"] == kind and a["plan"]["mode"] == p["mode"] for a in options))
    return False


def intent_kind(intent, options, can_speak, targets=(), protect_only=False):
    if not isinstance(intent, dict):
        return "invalid"
    if not intent:
        return "silent"
    if can_speak and intent.keys() == {"say"}:
        line = intent["say"]
        if isinstance(line, str) and line.strip() and len(line) <= 160 and line.isprintable():
            return "say"
    kind = intent.get("action")
    if kind in ("recall", "gesture", "cancel") and "expression" not in intent and intent in options:
        if type(intent.get("gesture_id", 0)) is int and all(type(s) is int for s in intent.get("slots", [])):
            return kind
    grouped = intent.keys() == {"orders"}
    items = intent["orders"] if grouped else [intent]
    if not isinstance(items, list) or not 1 <= len(items) <= 10:
        return "invalid"
    remaining = {t["slot"] for t in targets}
    for item in items:
        if not isinstance(item, dict):
            return "invalid"
        slots = item.get("slots", [] if grouped else list(remaining))
        if not isinstance(slots, list) or not slots:
            return "invalid"
        for slot in slots:
            if type(slot) is not int or slot not in remaining:
                return "invalid"
            remaining.remove(slot)
        if not _tactic_allowed(item, options, protect_only, slots):
            return "invalid"
    return "orders" if grouped else kind
