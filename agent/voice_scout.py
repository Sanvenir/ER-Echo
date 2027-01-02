"""A short opportunity to walk ahead. Raw movement samples stay in the host."""
from collections import deque
import math

from .role import position


def choices():
    return [position("scout", f, r) for f, r in ((16, 0), (12, -3), (12, 3))]


def _project(start, end, heading):
    angle = math.radians(heading)
    x, z = end["x"] - start["x"], end["z"] - start["z"]
    return (x * math.sin(angle) + z * math.cos(angle),
            x * math.cos(angle) - z * math.sin(angle))


def _recent_damage(member):
    age = member.get("damage_age_ms")
    return (member.get("damage") or 0) > 0 and (age is None or age <= 5000)


def _angle(a, b):
    return abs((a - b + 180) % 360 - 180)


def _heading(field):
    # A new DLL can withhold an unreliable route. Never substitute a look
    # direction in that case, even if the player is still moving.
    key = "travel_heading_deg" if field["abilities"].get("travel_heading") else "heading_deg"
    angle = field["player"].get(key)
    if type(angle) in (int, float) and math.isfinite(angle):
        return angle


def _nearby(field, actor):
    for enemy in field["contacts"]:
        if enemy.get("hp") == 0:
            continue
        distance = enemy.get("distance_m")
        if distance is not None and distance < 10:
            return True
        if enemy.get("pos") and math.dist([actor["pos"][k] for k in "xyz"],
                                          [enemy["pos"][k] for k in "xyz"]) < 10:
            return True
    return False


def unsafe_reason(field, actor):
    player = field["player"]
    route = field["abilities"].get("travel_heading")
    if not actor or not actor.get("exclusive") or field["perception"] == "party":
        return "unsupported"
    if actor.get("formation"):
        return "formation"
    if (actor.get("combat_order") != "free" or not actor.get("native_combat") or actor.get("task_id")
            or actor.get("occupancy") != "free" or actor.get("navigation") != "none"
            or actor.get("action") not in ("idle", "moving", "unknown")
            or player.get("action") not in ("moving", "idle") and not (
                route and player.get("action") == "unknown")):
        return "busy"
    if (not player.get("pos") or not actor.get("pos") or actor.get("distance_m") is None
            or abs(player["pos"]["y"] - actor["pos"]["y"]) > 3):
        return "distance"
    rule = actor.get("rescue_rule")
    if (actor.get("order_enemy_id") or actor.get("enemy_id") or _recent_damage(actor)
            or player.get("enemy_id") or _recent_damage(player)
            or any(c["source"] == "player_lock" for c in field["contacts"])
            or rule and player["hp"] * 100 <= player["max_hp"] * rule["hp_pct"]):
        return "danger"
    if route and (
            any(2 * a["hp"] <= a["max_hp"] for a in (player, actor)) or _nearby(field, actor)):
        return "danger"
    if _heading(field) is None:
        return "route"


def safe(field, actor):
    return unsafe_reason(field, actor) is None


class Scout:
    """One actor and world. Neither a timer nor distance alone authorizes movement."""
    def __init__(self):
        self.next_invitation = 0
        self.lead_until = 0
        self.away_since = None
        self.route = False
        self.invitations = deque(maxlen=3)
        self.current_heading = self.invite_heading = self.leg_heading = self.leg_sample = None
        self.turned = False
        self.reset_walk()

    def reset_walk(self):
        self.previous = None
        self.walked = False

    def observe(self, field, now):
        """Require consistent heading *and* forward displacement on fresh samples."""
        player = field["player"]
        sample = field["context"]["sample_ms"]
        pos, heading = player.get("pos"), _heading(field)
        route = bool(field["abilities"].get("travel_heading"))
        if route != self.route or heading is None or not pos:
            self.reset_walk()
            self.route = route
            if heading is None or not pos:
                return
        if route and self.invite_heading is not None and _angle(heading, self.invite_heading) > 45:
            self.turned = True
        self.current_heading = heading
        limit = 45 if route else 25
        if self.previous is not None and sample == self.sample:
            if self.previous != pos or _angle(heading, self.heading) > limit:
                self.reset_walk()
            return
        gap = 600 if route else 900
        reset = (self.previous is None or not 0 < sample - self.sample <= gap
                 or not 0 <= now - self.observed <= gap or _angle(heading, self.heading) > limit)
        if not reset:
            forward, lateral = _project(self.previous, pos, self.heading)
            if (forward < -.1 or not route and abs(lateral) > max(.25, forward * .75)
                    or (math.hypot(forward, lateral) if route else forward) > max(2, .016 * (sample - self.sample))
                    or abs(pos["y"] - self.previous["y"]) > 1.5):
                reset = True
            elif route:
                # A single 60 Hz step at walking speed can be shorter than
                # the game's 5 cm threshold for "moving". Corroborate the
                # published course using cumulative progress across samples.
                if forward > .002:
                    self.last_motion = now
                    if self.walked:
                        self.heading = heading
                    else:
                        distance, _ = _project(self.origin, pos, self.heading)
                        self.walked = (now - self.started >= 250 and sample - self.first_sample >= 250
                                       and distance >= .5)
                if now - self.last_motion > 1000 or not self.walked and now - self.started > 1250:
                    reset = True
            elif forward > .05 and player["action"] == "moving":
                self.last_motion = now
                distance, _ = _project(self.origin, pos, self.heading)
                self.walked = (now - self.started >= 1250 and sample - self.first_sample >= 1250
                               and distance >= 2.5)
            elif not self.walked or now - self.last_motion > 1000:
                reset = True
        if reset:
            self.heading, self.origin = heading, pos
            self.first_sample, self.started = sample, now
            self.last_motion = now
            self.walked = False
        self.previous, self.sample, self.observed = pos, sample, now

    def reason(self, actor, now, *, returning=False):
        # A player may keep running while the model decides. Never start a
        # new scout invitation when the companion is already lagging behind.
        if returning and self.turned:
            return "turn"
        if not returning:
            if now < self.next_invitation:
                return "cooldown"
            if self.route and len(self.invitations) == 3 and now - self.invitations[0] < 60000:
                return "budget"
        if not self.walked:
            return "route"
        if (not 0 <= now - self.last_motion <= 1000 or self.route and now - self.observed > 600
                or returning and (not self.invitations or now - self.invitations[-1] >= 4000)):
            return "stale"
        distance = actor["distance_m"]
        too_far = distance > 10 if self.route else distance >= 8
        if (returning and distance > 12) or (not returning and too_far):
            return "distance"

    def ready(self, actor, now, *, returning=False):
        return self.reason(actor, now, returning=returning) is None

    def invited(self, now):
        self.invite_heading = self.current_heading
        self.turned = False
        self.invitations.append(now)
        # An unknown outcome should never encourage a repeated write.
        self.next_invitation = now + 30000

    def dispatched(self):
        self.leg_heading = self.current_heading
        self.leg_sample = self.sample if self.walked else None
        self.invite_heading = None
        self.reset_walk()

    def declined(self, now):
        self.invite_heading = None
        if self.route:
            self.next_invitation = now + 30000

    def aborted(self, now):
        self.invite_heading = None
        if self.route:
            self.next_invitation = now + 10000

    def failed(self, now):
        self.clear_lead()
        if self.route:
            self.next_invitation = now + 12000

    def arrived(self, now):
        self.lead_until = now + 20000
        if self.route:
            self.away_since = now
            self.next_invitation = now + 30000

    def clear_lead(self):
        self.lead_until = 0
        self.leg_heading = self.leg_sample = None

    def lead_m(self, field, actor):
        """Signed progress along the route; retain the last trip axis during a stop."""
        player = field.get("player")
        if not actor or not actor.get("pos") or not player or not player.get("pos"):
            return None
        heading = _heading(field)
        if (heading is None and field["abilities"].get("travel_heading") and self.leg_sample is not None
                and 0 <= field["context"]["sample_ms"] - self.leg_sample <= 10000):
            heading = self.leg_heading
        if heading is not None:
            return _project(player["pos"], actor["pos"], heading)[0]

    def _alongside(self, field, actor, now):
        """Bound any grace by the start of separation, not by each new sample."""
        distance = actor.get("distance_m") if actor else None
        if distance is None or distance < 8 or distance > 21 or actor.get("formation"):
            self.away_since = None
            if (not actor or distance is None or distance > 21 or actor.get("formation")
                    or now >= self.lead_until or distance < 6 and self.lead_until - now <= 16000):
                self.clear_lead()
            return False
        if self.away_since is None:
            # A delayed first check (or a stale near-field sample just after
            # arrival) must not grant a second twenty-second window.
            self.away_since = self.lead_until - 20000 if self.lead_until else now
        age = now - self.away_since
        player = field["player"]
        if (not player.get("pos") or not actor.get("pos")
                or abs(player["pos"]["y"] - actor["pos"]["y"]) > 5):
            return False
        heading = _heading(field)
        if heading is not None and self.leg_heading is not None and _angle(heading, self.leg_heading) > 45:
            self.clear_lead()
        if heading is None and now < self.lead_until and player.get("action") == "idle":
            heading = self.leg_heading
        if heading is None:
            # Allow the new route sensor a few frames to warm up.
            return age < 600 and player.get("action") == "moving" and distance <= 10
        ahead, across = _project(player["pos"], actor["pos"], heading)
        if ahead >= 2 and abs(across) <= 2 * ahead:
            return age < 20000 or now < self.lead_until
        if ahead > -3 and distance <= 12:
            return age < 6000
        return False

    def leading(self, field, actor, now):
        """Do not mistake the completed advance for falling behind."""
        if field["abilities"].get("travel_heading"):
            return self._alongside(field, actor, now)
        if now >= self.lead_until or not actor:
            return False
        distance = actor.get("distance_m")
        player = field["player"]
        if distance is None or distance > 22:
            self.lead_until = 0
            return False
        # Allow a moment to turn around on arrival. After that use the
        # player's bearing, never the companion's own animation or facing.
        if self.lead_until - now > 16000:
            return True
        if distance < 6:
            self.lead_until = 0
            return False
        if not player.get("pos") or not actor.get("pos") or player.get("heading_deg") is None:
            return False
        ahead, _ = _project(player["pos"], actor["pos"], player["heading_deg"])
        return ahead > 0
