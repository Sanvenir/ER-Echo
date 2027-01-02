"""When to consult a tactical companion. Decisions still belong to the model."""
import re

from .host import low
from .role import cast, equipped_spells, player_threat, spell_error, visible
from .voice_scout import Scout, unsafe_reason


def offensive(item):
    return item.get("action") == "focus" or item.get("spell", {}).get("aim") == "enemy"


STOP = re.compile(r"(?:别|不要|不用|不许|停止|暂停|禁止)(?:再|去|自动|继续|主动|跟着我)?"
                  r"(?:打|动手|攻击|追|出手|开战|开怪|行动|战斗)|住手|停手|停火|撤退")


def stand_down(text):
    # This veto can only reduce autonomy. It cannot dispatch even a cancellation.
    return bool(STOP.search(text))


def threats(field):
    return {key for key, contact in visible(field).items()
            if contact["hp"] > 0 and (contact["source"] == "party_contact"
                or contact.get("engaged_by") or player_threat(field["player"], contact)
                or contact.get("attacking") in {a["target"]["slot"] for a in field["party"]})}


def separated(field, targets):
    # Only the new, exclusively controlled companion needs travel decisions.
    # Permission to deliberate never implies an order to follow.
    return any(a["target"] in targets and a.get("exclusive") and not a.get("formation")
               and (a.get("distance_m") or 0) >= 8 and not a.get("task_id")
               for a in field["party"])


def fighting_at_expiry(request, field):
    """A timed focus can finish during real combat. A lock alone is not evidence."""
    if request.tool != "focus" or not request.receipt or len(request.targets) != 1:
        return False
    row, = request.receipt["outcomes"]
    if (row["state"], row["code"]) != ("expired", "deadline"):
        return False
    target = (request.tactic or {}).get("policy", {}).get("enemy_id")
    enemy = visible(field).get(target)
    return bool(enemy and enemy["hp"] > 0 and row["target"]["slot"] in enemy.get("engaged_by", []))


class Tactics:
    """Bound to one world and one actor. No audio, raw model replies or writes."""
    def __init__(self):
        self.quiet_until = 0
        self.next_check = 0
        self.fallback = False
        self.blocked = {}
        self.automatic = set()
        self.next_heal = 0
        self.uncertain_heal = False
        self.next_return = 0
        self.scout = Scout()

    @staticmethod
    def member(field, targets):
        if len(targets) == 1:
            return next((a for a in field["party"] if a["target"] == targets[0]), None)

    def standing(self, field, targets, pending, now):
        """Maintain a player's standing request without occupying the action slot."""
        actor = self.member(field, targets)
        if not actor or not actor.get("exclusive") or not actor.get("combat_order"):
            return
        rule, player = actor.get("rescue_rule"), field["player"]
        low_now = rule and 0 < player["hp"] * 100 <= player["max_hp"] * rule["hp_pct"]
        if not low_now:
            self.uncertain_heal = False
        if actor.get("occupancy") in ("menu", "airborne", "player", "dead") or not actor["hp"]:
            return
        # Never supersede an explicit order or an uncertain write. Only a
        # confirmed automatic engagement or an already-held retreat may yield.
        task_id = actor.get("task_id")
        if pending or task_id:
            task = pending.get(task_id)
            if (len(pending) != 1 or not task or task.detached or task.cancel_sent
                    or not task.receipt or task.targets != targets or not low_now
                    or not (task.number in self.automatic and (
                                task.tool == "focus" or (task.tactic or {}).get("plan", {}).get("mode") == "scout")
                            or (task.tactic or {}).get("plan", {}).get("mode") == "retreat"
                            and all(r["code"] == "following" for r in task.receipt["outcomes"]))):
                return
        if (low_now and now >= self.next_heal and not self.uncertain_heal
                and field["abilities"].get("cast")):
            sid = rule["spell_id"]
            if not spell_error(actor, equipped_spells(actor).get(sid), "player"):
                self.next_heal = now + rule["cooldown_ms"]
                return cast(sid, "player")
        if (not pending and actor["combat_order"] == "retreat" and now >= self.next_return
                and field["abilities"]["recall"] and (actor["distance_m"] or 0) > 5):
            self.next_return = now + 5000
            return {"action": "recall"}

    def outcome(self, request, rows, now, field, targets):
        spec = (request.tactic or {}).get("spell", {})
        if request.tool == "set_rule" and any(r["code"] == "rule_enabled" for r in rows):
            self.uncertain_heal = False
        if spec.get("aim") not in ("player", "rescue"):
            return
        actor = self.member(field, targets) or {}
        rule = actor.get("rescue_rule", {})
        self.next_heal = now + rule.get("cooldown_ms", 5000)
        self.uncertain_heal = any(r["code"] in ("effect_unknown", "deadline") for r in rows)


    def interrupt(self, now):
        self.fallback = False
        self.quiet_until = max(self.quiet_until, now + 2500)

    def stop(self, now):
        self.fallback = False
        self.quiet_until = now + 30000

    def submitted(self, intent, now, automatic):
        if intent.get("plan", {}).get("mode") == "scout":
            # A discretionary walk must not delay a fresh emergency decision.
            self.scout.dispatched()
            return
        self.scout.reset_walk()
        if not automatic:
            self.scout.clear_lead()
        if automatic:
            self.next_check = now + 6000
        elif intent.get("action") in ("cancel", "recall"):
            self.stop(now)
        else:
            self.quiet_until = now + 2500

    def completed(self, request, rows, now, field):
        # Never repeat an unknown write. Only a terminal, observed failure can
        # invite an alternative, and an alternative cannot itself start a chain.
        if ((request.tactic or {}).get("plan", {}).get("mode") == "scout"
                and request.number in self.automatic):
            if len(rows) == 1 and (rows[0]["state"], rows[0]["code"]) == ("completed", "arrived"):
                self.scout.arrived(now)
            elif any(r["state"] in ("failed", "expired") for r in rows):
                self.scout.failed(now)
            return
        if not any(r["state"] in ("failed", "expired") for r in rows):
            return
        if request.tool not in ("focus", "position", "cast", "move"):
            return
        if (request.tool == "position" and request.number in self.automatic
                and all(r["state"] == "expired" for r in rows)):
            self.next_check = now
            return
        if fighting_at_expiry(request, field):
            # The next engagement is a fresh choice, never a renewal of the order.
            self.next_check = now
            return
        target = (request.tactic or {}).get("policy", {}).get("enemy_id")
        self.blocked = {k: until for k, until in self.blocked.items() if until > now}
        self.blocked[request.tool, target] = now + 10000
        if request.number not in self.automatic and request.tool != "move":
            self.fallback = True

    def ready(self, field, targets, now):
        if now < self.quiet_until:
            return False
        if self.fallback:
            return True
        return now >= self.next_check and (self.danger(field, targets) or self.travel(field, targets, now))

    def travel(self, field, targets, now):
        leading = self.scout.leading(field, self.member(field, targets), now)
        return not leading and separated(field, targets)

    def _scout_blocker(self, field, targets, now):
        # next_check paces repeated combat or regroup decisions. A completed
        # automatic recall need not cost the next opportunity to walk ahead.
        if not field["abilities"].get("scout") or not field["abilities"].get("position"):
            return "unsupported"
        if now < self.quiet_until or self.fallback:
            return "quiet"
        if self.danger(field, targets):
            return "danger"
        return unsafe_reason(field, self.member(field, targets))

    def scout_safe(self, field, targets, now):
        return self._scout_blocker(field, targets, now) is None

    def scout_reason(self, field, targets, now, *, returning=False):
        return (self._scout_blocker(field, targets, now)
                or self.scout.reason(self.member(field, targets), now, returning=returning))

    def interruptible_follow(self, pending, field, targets):
        # A confirmed self-chosen walk may give way to a combat decision.
        # Never replace a player's formation, an unobserved write, or a new actor.
        if len(pending) != 1 or not self.danger(field, targets):
            return False
        key, task = next(iter(pending.items()))
        return bool(task.tool == "position" and task.number in self.automatic
                    and (task.tactic or {}).get("plan", {}).get("mode") in ("follow", "scout")
                    and not task.cancel_sent and not task.detached and task.receipt
                    and all(row["state"] in ("accepted", "running") for row in task.receipt["outcomes"])
                    and task.targets == targets
                    and any(a["target"] in targets and a.get("exclusive")
                            and a.get("task_id") == key for a in field["party"]))

    def danger(self, field, targets):
        return bool(threats(field) or low(field["player"])
                    or any(low(a) for a in field["party"] if a["target"] in targets))

    def options(self, items, field, targets, now, *, reconsider=False):
        """Do not pull neutral contacts or turn a proximity scan into combat."""
        if now < self.quiet_until:
            return []
        active = threats(field)
        travel = self.travel(field, targets, now)
        urgent = self.danger(field, targets)
        if not (self.fallback or reconsider or urgent or travel):
            return []
        actor = next((a for a in field["party"] if a["target"] in targets), None)
        if not actor or actor.get("occupancy") in ("menu", "airborne", "player", "dead"):
            return []
        result = []
        for item in items:
            action = item["action"]
            # Distance to the player alone is not evidence of falling behind:
            # a forward scout can be exactly where the player wants them.
            if actor.get("formation") and action == "recall":
                continue
            # On games that support native combat, autonomous travel uses
            # one-shot recall. A standing formation would suppress battle
            # on arrival. Explicit player formations remain unchanged.
            if "native_combat" in actor and action == "position":
                continue
            if not (self.fallback or reconsider or urgent) and not (
                    action == "recall" or item.get("plan", {}).get("mode") == "follow"):
                continue
            if actor.get("occupancy") == "animation" and action == "recall":
                continue
            key = "move" if action == "recall" else action
            enemy = item.get("policy", {}).get("enemy_id")
            if (now < self.blocked.get((key, enemy), 0) or now < self.blocked.get((key, None), 0)
                    or action in ("cancel", "set_rule", "gesture")):
                continue
            if actor.get("combat_order") in ("cease", "retreat") and (
                    offensive(item) or action == "recall"):
                continue
            if action == "cast":
                spell = item["spell"]
                if spell["aim"] == "rescue":
                    # This would change the player's combat stance.
                    continue
                if spell["aim"] == "player" and (self.uncertain_heal or now < self.next_heal):
                    continue
                recipient = field["player"] if spell["aim"] == "player" else actor
                if recipient["hp"] >= recipient["max_hp"] and any(
                        s["spell_id"] == spell["spell_id"] and s["kind"] == "heal"
                        for s in actor.get("spells", [])):
                    continue
            if offensive(item):
                # A preference or a weighted policy could acquire an unrelated
                # bystander. Only an explicit request may use those templates.
                policy = item.get("policy", item.get("spell", {}))
                if policy.get("mode", "force") != "force" or policy.get("enemy_id") not in active:
                    continue
            result.append(item)
        return result

    def invited(self, now):
        self.next_check = now + 7000
        self.fallback = False
