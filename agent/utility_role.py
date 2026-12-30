"""Optional offline decision example for exercising the role host without an LLM.

Reads one public observation and emits one allowed intent. This illustrative
utility function is stateless. Pass --tactics to include M2 and M3 options in the
comparison. It has no access to game memory or credentials.
"""
import argparse
import json
import math
import sys

if __package__:
    from . import role
else:  # Also allow running this file directly as the adapter.
    import role


def _focus_score(policy, contact, player, members, hp):
    """Prefer helping with observed threats, discounting distant or crowded fights."""
    if not contact or contact["source"] == "unconfirmed" or contact["hp"] == 0:
        return 0
    distance = contact["distance_m"]
    if distance is None or distance > policy["chase_m"]:
        return 0
    enemy = contact["enemy_id"]
    own = {actor["target"]["slot"] for actor in members}
    engaged = set(contact.get("engaged_by", []))
    if own & engaged or any(actor.get("enemy_id") == enemy for actor in members):
        return 0  # A fresh order adds little if already attacking this enemy.

    threat = float(contact.get("attacking") == 0)
    age = player.get("damage_age_ms")
    if age is not None and player.get("attacker_id") == enemy and player.get("damage", 0) > 0:
        threat = max(threat, math.exp(-age / 2000))
    locked = player.get("enemy_id") == enemy or contact["source"] == "player_lock"
    help_ally = (.5 * locked + .25 * bool(engaged)) / max(1, len(engaged))
    # A hard commitment costs more unless the threat to the player is clear.
    commitment = .3 * threat - .2 if policy["mode"] == "force" else 0
    return (threat * (1.5 - .5 * hp) + help_ally + commitment) / (1 + distance / 12)


def _spell_score(action, casters, player, contacts, protect_only):
    # Compare one caster at a time. Never split a group action or substitute a
    # different caster, spell or target for the one actually offered.
    slots = action.get("slots", casters)
    if len(slots) != 1:
        return 0
    slot = next(iter(slots))
    if type(slot) is not int or slot not in casters:
        return 0
    actor, spells = casters[slot]
    if actor.get("order_enemy_id") or actor["action"] in ("casting", "gesture"):
        return 0
    is_rule = action["action"] == "set_rule"
    params = action["rule" if is_rule else "spell"]
    spell = spells.get(params["spell_id"])
    aim = "rule" if is_rule else params["aim"]
    enemy = contacts.get(params.get("enemy_id"))
    if protect_only and aim not in ("player", "rule"):
        return 0
    if role.spell_error(actor, spell, aim, enemy):
        return 0
    can_cast = spell["reason"] == "ready" and actor["fp"] >= spell["fp_cost"]
    # A rule can wait for FP. Discount that uncertain future aid.
    economy = 1 - .25 * spell["fp_cost"] / max(1, actor["fp"]) if can_cast else .45
    hp = player["hp"] / player["max_hp"]
    if is_rule:
        # A rule can bring an out-of-range healer back. Near the threshold it
        # can also cover the next hit. Direct aid competes when already close.
        urgency = max(0, params["hp_pct"] / 100 + .25 - hp)
        return 1.8 * urgency * economy
    if aim == "player":
        return 2.5 * max(0, 1 - hp) ** 1.5 * economy
    if aim == "self" and spell["kind"] == "heal":
        return 1.5 * max(0, 1 - actor["hp"] / actor["max_hp"]) ** 1.5 * economy
    if aim != "enemy" or enemy["source"] == "unconfirmed":
        return 0
    threat = enemy.get("attacking") == 0
    return hp * economy * (.25 + .7 * threat + .25 * (enemy["source"] == "player_lock"))


def _expression_score(name, obs, hp, separation):
    if any(event["kind"] in ("hit", "death", "player_low_hp") for event in obs["events"]):
        return 0
    for member in [obs["player"], *obs["party"]]:
        age = member.get("damage_age_ms")
        if (member["action"] not in ("idle", "moving") or not member["hp"]
                or (member.get("damage", 0) > 0 and (age is None or age <= 5000))):
            return 0
    if any(c.get("attacking") is not None or c.get("engaged_by") for c in obs["contacts"]):
        return 0
    result = obs["result"]
    if result:
        # Never infer a win from losing sight, a cast start, or a rule tick.
        evidence = {"focus": "target_down", "cast": "effect_observed"}.get(result["tool"])
        rows = result["outcomes"]
        if (obs["mode"] == "C" and name in ("happy", "cheer") and not obs["contacts"]
                and hp > .5 and evidence and rows
                and all(r["state"] == "completed" and r["code"] == evidence for r in rows)):
            return .3 * hp
        return 0
    if name == "beckon":
        return .5 * (1 - hp) * separation
    if name == "point" and any(c["source"] == "player_lock" for c in obs["contacts"]):
        return .15 * hp
    return 0


def decide(obs, *, tactics=False):
    if obs["in_progress"] or obs.get("tasks") or obs["mode"] == "A":
        return {}
    protect_only = obs["mode"] == "B"
    if protect_only and obs["goal"] != "protect":
        return {}
    # The same slot and name may now describe a new summon. Validate the
    # entire original binding before acting or responding to a delayed result.
    player, targets = obs["player"], obs["actors"]
    party = {a["target"]["slot"]: a for a in obs["party"]}
    members = [party.get(t["slot"]) for t in targets]
    if (not role.alive(player) or not targets or len(party) != len(obs["party"])
            or len({t["slot"] for t in targets}) != len(targets)
            or any(not role.alive(a) or a["target"] != t for a, t in zip(members, targets))):
        return {}
    result = obs["result"]
    actions = obs["actions"]
    if result and any(r.get("target") not in targets or r["state"] in ("accepted", "running")
                      for r in result["outcomes"]):
        return {}
    if result and not (tactics and obs["events"]):
        rows = result["outcomes"]
        # Recall always names the whole binding in order. A partial receipt
        # cannot prove the entire group arrived. Spells may name a subset.
        if (result["tool"] == "move" and obs["can_speak"]
                and [r["target"] for r in rows] == targets
                and all(r["state"] == "completed" and r["code"] == "arrived" for r in rows)):
            return {"say": "我到你身边了。"}
        actions = [a for a in actions if tactics and "expression" in a]
        if not actions:
            return {}

    # A missing distance or an existing order blocks whole-group movement,
    # but other casters can still act on their own publicly known capabilities.
    hp = player["hp"] / player["max_hp"]
    options = [(.10, {})]
    contacts = role.visible(obs)
    if tactics:
        casters = {a["target"]["slot"]: (a, role.equipped_spells(a)) for a in members}
        for action in actions:
            if action["action"] in ("cast", "set_rule"):
                score = _spell_score(action, casters, player, contacts, protect_only)
                options.append((score, action))
    if any(a["distance_m"] is None or (tactics and a.get("order_enemy_id")) for a in members):
        return max(options, key=lambda item: item[0])[1]

    guard = min(actor["hp"] / actor["max_hp"] for actor in members)
    distance = max(actor["distance_m"] for actor in members)
    separation = 1 - math.exp(-max(0, distance - 2.6) / 1.7)
    pressure = max(0, 1 - hp) ** 1.5 + min(.25, len(contacts) * .07)
    if obs["can_speak"] and not result:
        options.append((.32 * pressure, {"say": "先缓一缓。"}))
    for action in actions:
        if action["action"] == "recall":
            score = pressure * guard * separation - .04
            options.append((score, action))
        elif tactics and action["action"] == "focus":
            policy = action["policy"]
            contact = contacts.get(policy["enemy_id"])
            if protect_only and (not contact or not role.player_threat(player, contact)):
                continue
            score = _focus_score(policy, contact, player, members, hp)
            options.append((score * guard, action))
        elif tactics and action["action"] == "position" and action["plan"]["mode"] == "follow":
            # Recover formation outside the offered band. Let recall compete
            # when player health is low, and leave fixed waypoints to the user.
            gap = max(0, distance - action["plan"]["far_m"])
            options.append((.6 * hp * guard * (1 - math.exp(-gap / 3)), action))
        elif tactics and action["action"] == "gesture" and "expression" in action:
            score = _expression_score(action["expression"]["name"], obs, hp, separation)
            options.append((score, action))
    return max(options, key=lambda item: item[0])[1]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tactics", action="store_true", help="score combat, follow, rescue and expression options")
    args = parser.parse_args()
    print(json.dumps(decide(json.load(sys.stdin.buffer), tactics=args.tactics)))
