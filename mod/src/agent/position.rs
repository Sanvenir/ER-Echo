//! Actor-local navigation. Rust owns the destination and observes movement.
//! Lua asks the game's pathfinder to approach the point, never to warp.
use super::*;
use eldenring::cs::{ChrInsExt, SoloParamRepository, SpEffectParam};

mod stride;
pub(super) use stride::Stride;

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Plan {
    pub(super) mode: String,
    pub(super) forward_m: i32,
    pub(super) right_m: i32,
    near_m: i32,
    far_m: i32,
    chase_m: i32,
}

impl Plan {
    pub(super) fn retreat(&self) -> bool {
        self.mode == "retreat"
    }

    pub(super) fn cease(&self) -> bool {
        self.mode == "cease"
    }

    pub(super) fn valid(&self) -> bool {
        if self.mode == "scout" {
            return matches!((self.forward_m, self.right_m), (16, 0) | (12, -3 | 3))
                && (self.near_m, self.far_m, self.chase_m) == (2, 5, 15);
        }
        (matches!(self.mode.as_str(), "once" | "hold" | "follow" | "formation")
            || (matches!(self.mode.as_str(), "cease" | "retreat" | "resume" | "disband")
                && self.forward_m == 0 && self.right_m == 0))
            && (-30..=30).contains(&self.forward_m)
            && (-30..=30).contains(&self.right_m)
            && self.forward_m.pow(2) + self.right_m.pow(2) <= 900
            && (1..=6).contains(&self.near_m)
            && (2..=12).contains(&self.far_m)
            && (3..=50).contains(&self.chase_m)
            && self.near_m < self.far_m
            && self.far_m <= self.chase_m
    }

    fn anchor(&self, origin: Pos, heading: f32) -> Pos {
        let (fx, fz) = heading.to_radians().sin_cos();
        let (forward, right) = (self.forward_m as f32, self.right_m as f32);
        (
            origin.0 + fx * forward + fz * right,
            origin.1,
            origin.2 + fz * forward - fx * right,
        )
    }

    pub(super) fn destination(&self, body: &ChrIns, origin: Pos, travel: &travel::Course) -> Option<Pos> {
        if self.forward_m == 0 && self.right_m == 0 {
            return Some(origin);
        }
        let heading = match self.mode.as_str() {
            "scout" => travel.stable(),
            "formation" => travel.axis().or_else(|| senses::heading(body)),
            _ => senses::heading(body),
        };
        Some(self.anchor(origin, heading?))
    }

    // Re-entering the band after crossing its outer edge does not cancel the
    // approach. Once and hold instead have a fixed arrival tolerance.
    pub(super) fn needs_move(&self, distance: f32, returning: bool) -> bool {
        let limit = match (self.mode.as_str(), returning) {
            ("formation", true) => (self.near_m as f32).max(1.25),
            ("follow", true) => self.near_m as f32,
            ("follow" | "formation", false) => self.far_m as f32,
            ("hold", false) => 1.8,
            _ => 1.25,
        };
        distance > limit
    }
}

fn horizontal(a: Pos, b: Pos) -> f32 {
    (a.0 - b.0).hypot(a.2 - b.2)
}

// Only extend the old vertical envelope on a plausible incline. This
// cannot certify connectivity: Lua still checks every native path.
pub(super) fn plausible_slope(a: Pos, b: Pos, limit: f32) -> bool {
    let height = (a.1 - b.1).abs();
    height <= 12.
        && (height <= limit || horizontal(a, b) >= 2. * height)
        && (height <= 2. || dist3(a, b) >= height + 1.)
}

// An offset carries no terrain height. Compare actual samples at the two
// ends of the slope, then measure arrival in the requested horizontal plane.
pub(super) fn gap(actor: Pos, origin: Pos, anchor: Pos) -> Result<f32, &'static str> {
    if dist3(actor, origin) > 52. {
        return Err("position_too_far");
    }
    if !plausible_slope(actor, origin, 5.)
        || ((actor.1 - origin.1).abs() > 1.5 && horizontal(actor, origin) < 1.5)
    {
        return Err("height_gap");
    }
    Ok(horizontal(actor, anchor))
}

// Opposite offsets can put the new point beyond the 51 m wire format.
pub(super) fn segment(actor: Pos, goal: Pos) -> Pos {
    toward(actor, goal, 45.)
}

fn toward(actor: Pos, goal: Pos, limit: f32) -> Pos {
    let distance = horizontal(actor, goal);
    if distance <= limit {
        return goal;
    }
    let scale = limit / distance;
    (actor.0 + (goal.0 - actor.0) * scale, goal.1, actor.2 + (goal.2 - actor.2) * scale)
}

// Neutral 0.1 s rows, byte-identical to the existing 13720 recall pulse in
// vanilla 1.17.2 and Convergence. Only the final trigger is observed by Lua.
// The bits are on this companion, so concurrent orders need no shared flags.
const TRIGGER: i32 = 13752;
const BITS: [i32; 21] = [
    13753, 13754, 13755, 13756, 13757, 13758, 13759, 13760, 13761, 13762, 13763, 13810, 13811,
    13812, 13813, 13814, 13815, 13816, 13817, 13818, 13819,
];

pub(super) fn available() -> bool {
    if !companion_command::installed() || crate::SAFE_MODE.load(Ordering::Acquire) {
        return false;
    }
    let Ok(repo) = (unsafe { SoloParamRepository::instance() }) else {
        return false;
    };
    BITS.into_iter()
        .chain([TRIGGER, 13723, 14723])
        .all(|id| repo.get::<SpEffectParam>(id as u32).is_some())
}

#[derive(Clone, Copy, Eq, PartialEq, Debug)]
enum State {
    Move,
    Refresh,
    Guard,
}

fn encode(state: State, origin: Pos, heading: f32, anchor: Pos) -> Option<u32> {
    let payload = match state {
        State::Guard => 0,
        State::Move | State::Refresh => {
            let (dx, dz) = (anchor.0 - origin.0, anchor.2 - origin.2);
            let steps = (dx.hypot(dz) * 5.).round() as u32;
            if !(1..=255).contains(&steps) {
                return None;
            }
            let angle = (dx.atan2(dz).to_degrees() - heading).round() as i32;
            // 1 << 17 alone is the old combat-leash marker. Require nonzero
            // steps so old binders safely ignore the unsupported refresh.
            let refresh = u32::from(state == State::Refresh) << 17;
            refresh | angle.rem_euclid(360) as u32 | steps << 9
        }
    };
    // All-zero effects cannot be confused with a wait order. A dropped or
    // lingering bit also invalidates this packet before Lua consumes it.
    Some(payload | (1 + payload % 7) << 18)
}

// A nearer enemy may steal TARGET_ENE_0 in the middle of an ordered chase.
// Guide this actor to the last confirmed point until it can reacquire the
// target. Reuse the actor-local data rows, but only fire the focus trigger.
pub(super) fn focus_pulse(chr: &mut ChrIns, trigger: i32, goal: Option<Pos>) -> bool {
    let bits = match goal {
        Some(point) => pos(chr)
            .zip(senses::heading(chr))
            .and_then(|(origin, heading)| encode(State::Move, origin, heading, point)),
        None => Some(0),
    };
    bits.is_some_and(|b| send(chr, b, trigger))
}

pub(super) fn send(chr: &mut ChrIns, bits: u32, trigger: i32) -> bool {
    let active = |chr: &ChrIns, id| chr.special_effect.entries().any(|e| e.param_id == id);
    if active(chr, trigger) {
        chr.remove_speffect(trigger);
    }
    for (index, id) in BITS.iter().copied().enumerate() {
        let want = bits & (1 << index) != 0;
        if active(chr, id) {
            chr.remove_speffect(id);
        }
        if want {
            chr.apply_speffect(id, true);
        }
        if active(chr, id) != want {
            return false;
        }
    }
    chr.apply_speffect(trigger, true);
    active(chr, trigger)
}

// Physics coordinates are relative to a streaming origin. Accept a jump
// only when player and companion independently confirm the same grid shift.
pub(super) fn shift(before: Pos, after: Pos, buddy_before: Pos, buddy_after: Pos) -> Option<Pos> {
    fn axis(host: f32, buddy: f32) -> Option<f32> {
        if host.abs() < 4. && buddy.abs() < 4. {
            return Some(0.);
        }
        let delta = (host / 8.).round() * 8.;
        ((delta - host).abs() < 1. && (delta - buddy).abs() < 1.).then_some(delta)
    }
    Some((
        axis(after.0 - before.0, buddy_after.0 - buddy_before.0)?,
        axis(after.1 - before.1, buddy_after.1 - buddy_before.1)?,
        axis(after.2 - before.2, buddy_after.2 - buddy_before.2)?,
    ))
}

fn translate(point: &mut Pos, delta: Pos) {
    point.0 += delta.0;
    point.1 += delta.1;
    point.2 += delta.2;
}

// Keep both movement and actual progress. Walking around a corner deserves
// more time than standing still, but moving in circles must still time out.
// A waypoint is a suggestion to the native pathfinder. Never warp or claim
// the path is passable until the actor actually moves.
pub(super) struct Route {
    origin: Pos,
    goal: Pos,
    advanced: u64,
    last_pos: Pos,
    moved: u64,
    state: &'static str,
    attempts: u8,
    waypoint: Option<(Pos, Pos, u64)>,
}

impl Route {
    pub(super) fn new(actor: Pos, goal: Pos, now: u64) -> Self {
        Self {
            origin: actor,
            goal,
            advanced: now,
            last_pos: actor,
            moved: now,
            state: "approaching",
            attempts: 0,
            waypoint: None,
        }
    }

    pub(super) fn state(&self) -> &'static str {
        self.state
    }

    pub(super) fn rebase(&mut self, delta: Pos) {
        translate(&mut self.origin, delta);
        translate(&mut self.goal, delta);
        translate(&mut self.last_pos, delta);
        if let Some((point, destination, _)) = &mut self.waypoint {
            translate(point, delta);
            translate(destination, delta);
        }
    }

    pub(super) fn reset(&mut self, actor: Pos, goal: Pos, now: u64, state: &'static str) {
        *self = Self::new(actor, goal, now);
        self.state = state;
    }

    pub(super) fn update(&mut self, actor: Pos, goal: Pos, now: u64) -> Result<Pos, &'static str> {
        let d = dist3(actor, goal);
        let previous = dist3(self.origin, self.goal);
        if dist3(self.last_pos, actor) >= 0.55 {
            self.moved = now;
            self.last_pos = actor;
        }
        if let Some((via, destination, until)) = self.waypoint {
            if now < until && dist3(actor, via) > 2.1 && dist3(goal, destination) < 3.0 {
                return Ok(via);
            }
            self.waypoint = None;
        }
        // A running target can keep the gap constant. Closing on the
        // previous goal counts if the target and the actor have both moved.
        if (d + 0.35 < previous && dist3(actor, self.origin) > 0.35)
            || (dist3(self.goal, goal) > 0.5
                && dist3(actor, self.origin) > 0.5
                && dist3(actor, self.goal) + 0.35 < previous)
        {
            *self = Self::new(actor, goal, now);
            return Ok(goal);
        }
        let elapsed = now.saturating_sub(self.advanced);
        let stationary = now.saturating_sub(self.moved);
        if elapsed >= 12_000 || (elapsed >= 8000 && stationary >= 1800) {
            log::info!(
                "agent navigation: no_progress gap={d:.1}m idle={stationary}ms without_gain={elapsed}ms detours={}",
                self.attempts
            );
            return Err("no_progress");
        }
        // First refresh the direct goal. Only probe short side steps when
        // the actor has stopped. Don't interrupt a moving native detour.
        self.state = if elapsed >= 11_000 || (elapsed >= 6800 && stationary >= 1200) {
            "stalled"
        } else if stationary >= 1200 {
            "repathing"
        } else {
            "approaching"
        };
        if self.state == "repathing"
            && self.attempts < 2
            && elapsed >= 2600 + 2100 * u64::from(self.attempts)
        {
            let (dx, dz) = (goal.0 - actor.0, goal.2 - actor.2);
            let length = dx.hypot(dz);
            if length > 0.1 {
                let (x, z) = (dx / length, dz / length);
                let side = if self.attempts == 0 { 3.5 } else { -3.5 };
                let ahead = length.min(2.);
                let via = (
                    actor.0 + ahead * x + side * z,
                    actor.1,
                    actor.2 + ahead * z - side * x,
                );
                self.attempts += 1;
                self.waypoint = Some((via, goal, now + 1600));
                log::info!(
                    "agent navigation: detour={} gap={d:.1}m idle={stationary}ms",
                    self.attempts
                );
                return Ok(via);
            }
        }
        Ok(goal)
    }
}

// A far fixed point can fail the native path check even on a walkable
// incline. Let native routing and both lateral probes run first. A small
// gain resets Route's idle clock, but must not hide repeated side probes
// on the same walk. Never treat a routing hint as the player's destination.
#[derive(Default)]
struct Approach {
    probes: u8,
    probing: bool,
    short: bool,
    via_origin: bool,
}

impl Approach {
    fn next(
        &mut self,
        route: &mut Route,
        actor: Pos,
        origin: Pos,
        goal: Pos,
        now: u64,
    ) -> Result<Pos, &'static str> {
        let via = route.update(actor, goal, now)?;
        if route.waypoint.is_some() {
            if !self.probing {
                self.probes = self.probes.saturating_add(1);
            }
            self.probing = true;
            return Ok(via);
        }
        self.probing = false;
        let gap = horizontal(actor, goal);
        if !self.short && self.probes >= 2 && gap > 12.
            && matches!(route.state(), "repathing" | "stalled")
        {
            self.short = true;
            // When changing sides, favour the player's known ground over
            // cutting a long diagonal across unobserved terrain.
            self.via_origin = gap > 30.;
            log::info!("agent position: short approach gap={gap:.1}m via_origin={}", self.via_origin);
        }
        if self.via_origin {
            if horizontal(actor, origin) > 8. && horizontal(origin, goal) < gap {
                return Ok(toward(actor, origin, 10.));
            }
            self.via_origin = false;
        }
        Ok(if self.short { toward(actor, via, 10.) } else { segment(actor, via) })
    }
}

pub(super) struct Order {
    plan: Plan,
    anchor: Pos,
    origin: Pos,
    host: Pos,
    actor: Pos,
    travel_origin: Pos,
    route: Route,
    approach: Approach,
    settle: stride::Settle,
    lead: Option<Pos>,
    advance: Option<scout::Advance>,
    returning: bool,
    airborne: Option<u64>,
    sent: Option<(State, Pos, u64)>,
}

impl Order {
    pub(super) fn start(
        plan: &Plan,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        travel: &travel::Course,
        frame: u64,
        now: u64,
    ) -> Result<Self, &'static str> {
        if !plan.valid() || !available() {
            return Err("unavailable");
        }
        let body = &world.main_player.as_ref().ok_or("unavailable")?.chr_ins;
        let host = pos(body).ok_or("unavailable")?;
        let actor = pos(chr).ok_or("unavailable")?;
        let anchor = if plan.cease() { actor } else { plan.destination(body, host, travel).ok_or("unavailable")? };
        let advance = travel.stable().filter(|_| plan.mode == "scout")
            .map(scout::Advance::new);
        gesture::reserve_position(chr, TRIGGER, frame)?;
        Ok(Self {
            plan: plan.clone(),
            anchor,
            origin: host,
            host,
            actor,
            returning: true,
            travel_origin: actor,
            route: Route::new(actor, anchor, now),
            approach: Approach::default(),
            settle: stride::Settle::default(),
            lead: None,
            advance,
            airborne: None,
            sent: None,
        })
    }

    pub(super) fn navigation(&self) -> &'static str {
        self.route.state()
    }

    pub(super) fn set_lead(&mut self, lead: Option<Pos>) {
        // A front position has less room for a late start. Aim a little
        // farther ahead but never move the actual arrival point.
        let scale = 1. + self.plan.forward_m.clamp(0, 12) as f32 / 16.;
        self.lead = lead.map(|(x, _, z)| (scale * x, 0., scale * z));
    }

    pub(super) fn tick(
        &mut self,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        travel: &travel::Course,
        frame: u64,
        now: u64,
    ) -> Option<Status> {
        match self.update(world, chr, travel, frame, now) {
            Ok(status) => status,
            Err(code) => Some(("failed", code)),
        }
    }

    fn update(
        &mut self,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        travel: &travel::Course,
        frame: u64,
        now: u64,
    ) -> Result<Option<Status>, &'static str> {
        if crate::movement::inventory_open() {
            return Err("interrupted");
        }
        // Background travel ends as soon as it arrives or is hit. It must
        // never pulse Guard or re-arm a damage watch during native combat.
        let once = matches!(self.plan.mode.as_str(), "once" | "formation" | "scout");
        if gesture::keep_position(chr, TRIGGER, frame, !once)? {
            self.sent = None;
        }
        let body = &world.main_player.as_ref().ok_or("unavailable")?.chr_ins;
        let host = pos(body).ok_or("unavailable")?;
        let actor = pos(chr).ok_or("unavailable")?;
        let delta = shift(self.host, host, self.actor, actor).ok_or("position_changed")?;
        self.host = host;
        self.actor = actor;
        translate(&mut self.travel_origin, delta);
        self.route.rebase(delta);
        if let Some((_, point, _)) = &mut self.sent {
            translate(point, delta);
        }
        if self.plan.cease() {
            // Do not turn a stop into a return trip after knockback.
            self.anchor = actor;
            self.origin = actor;
        } else if matches!(self.plan.mode.as_str(), "follow" | "formation") {
            self.origin = host;
            self.anchor = self.plan.destination(body, host, travel).ok_or("unavailable")?;
        } else {
            translate(&mut self.origin, delta);
            translate(&mut self.anchor, delta);
            if let (Some(trip), Some(axis)) = (self.advance.as_mut(), travel.stable()) {
                if let Some(next) = trip.extend(self.origin, host, actor, self.anchor, axis) {
                    self.anchor = next;
                    log::info!("agent scout: extended once");
                }
            }
        }
        // A short hop down a slope must not abandon the order. Continue
        // checking the reservation and the world, but do not steer in air.
        if !companion_command::grounded(chr) {
            self.sent = None;
            if now.saturating_sub(*self.airborne.get_or_insert(now)) > 1200 {
                return Err("interrupted");
            }
            return Ok(None);
        }
        self.airborne = None;
        let d = gap(actor, self.origin, self.anchor).inspect_err(|reason| {
            log::info!(
                "agent position: {reason} mode={} gap={:.1}m height={:.1}m",
                self.plan.mode, horizontal(actor, self.anchor), (actor.1 - self.origin.1).abs()
            );
        })?;
        let lead = self.lead.filter(|_| self.plan.mode == "formation");
        let outside = lead.is_some() || self.plan.needs_move(d, self.returning);
        let coast = self.plan.mode == "formation" && self.plan.near_m == 1
            && self.sent.is_some() && self.settle.coast(d, now, !outside);
        self.returning = outside || coast;
        if once && !self.returning {
            if self.advance.is_some() && !travel.axis().is_some_and(|axis| scout::Advance::arrived(host, actor, axis)) {
                log::info!("agent scout: stopped reason=not_ahead");
                return Err("interrupted");
            }
            return Ok(Some(("completed", "arrived")));
        }
        // A formation order only licenses movement. A nearby enemy must not
        // turn following or holding into an unsolicited combat order.
        let (state, goal) = if self.returning {
            let destination = if let Some(lead) = lead {
                let Some(point) = stride::steering(host, actor, self.anchor, lead) else {
                    self.route.reset(actor, self.anchor, now, "approaching");
                    return Ok(None);
                };
                point
            } else {
                self.anchor
            };
            let via = self.approach.next(&mut self.route, actor, self.origin, destination, now)?;
            (State::Move, via)
        } else {
            self.travel_origin = actor;
            self.approach = Approach::default();
            self.route.reset(actor, self.anchor, now, "holding");
            (State::Guard, self.anchor)
        };

        let continuous = matches!(self.plan.mode.as_str(), "formation" | "scout")
            && self.route.state() == "approaching"
            && self.route.waypoint.is_none();
        let turn = continuous && self.sent.is_some_and(|(_, old, _)| stride::hard_turn(actor, old, goal));
        let refresh = match self.sent {
            None => true,
            Some((old, point, at)) => {
                let age = now.saturating_sub(at);
                age >= 120
                    && (state != old || turn
                        || age >= 1200
                        || (state == State::Move && age >= 300 && dist3(point, goal) > 0.75))
            }
        };
        if refresh {
            let heading = senses::heading(chr).ok_or("unavailable")?;
            let packet = if continuous && !turn && self.sent.is_some() {
                State::Refresh
            } else {
                state
            };
            let bits = encode(packet, actor, heading, goal).ok_or("unreachable")?;
            if !send(chr, bits, TRIGGER) {
                return Err("unavailable");
            }
            self.sent = Some((state, goal, now));
        }
        if state == State::Move && dist3(self.travel_origin, actor) < 0.15 {
            return Ok(None);
        }
        let code = if state == State::Move {
            "moving"
        } else if self.plan.mode == "follow" {
            "following"
        } else {
            "holding"
        };
        Ok(Some(("running", code)))
    }

    pub(super) fn stop(&mut self, chr: &mut ChrIns, frame: u64) {
        gesture::agent_stop(chr, None, frame);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn plan(mode: &str) -> Plan {
        Plan {
            mode: mode.into(),
            forward_m: 3,
            right_m: 4,
            near_m: 2,
            far_m: 5,
            chase_m: 9,
        }
    }

    #[test]
    fn validates_formation_limits_before_computing_offsets() {
        let mut stop = plan("cease");
        assert!(!stop.valid());
        stop.forward_m = 0;
        stop.right_m = 0;
        assert!(stop.valid() && stop.cease());
        assert!(plan("follow").valid());
        stop.mode = "retreat".into();
        assert!(stop.valid() && stop.retreat());
        stop.right_m = 1;
        assert!(!stop.valid());
        assert!(!plan("warp").valid());
        assert!(!Plan {
            forward_m: i32::MIN,
            ..plan("once")
        }
        .valid());
        assert!(!Plan {
            right_m: 30,
            ..plan("hold")
        }
        .valid());
        assert!(!Plan {
            near_m: 5,
            ..plan("follow")
        }
        .valid());
        assert!(!Plan {
            chase_m: 4,
            ..plan("follow")
        }
        .valid());
    }

    #[test]
    fn scout_only_accepts_the_three_short_fixed_destinations() {
        let mut p = Plan { chase_m: 15, ..plan("scout") };
        for forward in [0, 12, 16, 17] {
            for right in [-4, -3, 0, 3, 4] {
                p.forward_m = forward;
                p.right_m = right;
                assert_eq!(p.valid(), [(12, -3), (12, 3), (16, 0)].contains(&(forward, right)));
            }
        }
        p.forward_m = 16;
        p.right_m = 0;
        assert!(!Plan { near_m: 1, ..p.clone() }.valid());
        assert!(!Plan { far_m: 6, ..p.clone() }.valid());
        assert!(!Plan { chase_m: 16, ..p }.valid());
    }

    #[test]
    fn expanded_radius_and_disband_validate_before_offset_math() {
        let mut p = Plan { forward_m: -24, right_m: 18, chase_m: 50, ..plan("formation") };
        for mode in ["hold", "once", "follow", "formation"] {
            p.mode = mode.into();
            assert!(p.valid());
        }
        p.right_m = 19;
        assert!(!p.valid());
        p.right_m = i32::MAX;
        assert!(!p.valid());
        p.right_m = 0;
        p.forward_m = 30;
        assert!(p.valid());
        p.mode = "disband".into();
        assert!(!p.valid());
        p.forward_m = 0;
        assert!(p.valid());
        p.chase_m = 51;
        assert!(!p.valid());
    }

    #[test]
    fn slope_arrival_uses_real_horizontal_separation_and_rejects_other_floors() {
        let host = (0., 0., 0.);
        let goal = (0., 0., 15.);
        assert_eq!(gap((0., 7., 15.), host, goal), Ok(0.));
        assert_eq!(gap((0., -7., 14.), host, goal), Ok(1.));
        assert_eq!(gap((0., 8., 15.), host, goal), Err("height_gap"));
        assert_eq!(gap((0., 3., 0.), host, goal), Err("height_gap"));
        assert_eq!(gap((0., 12., 25.), host, goal), Ok(10.));
        assert_eq!(gap((0., -13., 30.), host, goal), Err("height_gap"));
        assert_eq!(gap((0., 0., 53.), host, goal), Err("position_too_far"));
        let from = (0., 0., -30.);
        let to = (0., 0., 30.);
        let via = segment(from, to);
        assert_eq!(via, goal);
        assert!(encode(State::Move, from, 0., via).is_some());
    }

    #[test]
    fn only_stalled_long_walks_get_short_steps_and_keep_the_real_goal() {
        let actor = (0., 0., 0.);
        let goal = (0., 5., 40.);
        let mut route = Route::new(actor, goal, 0);
        let mut walk = Approach::default();
        let origin = (12., 5., 16.);
        let mut next = |now| walk.next(&mut route, actor, origin, goal, now).unwrap();
        assert_eq!(next(1300), goal);
        let first = next(2700);
        assert_ne!(first.0, 0.);
        assert_eq!(next(3900), first);
        assert_eq!(next(4400), goal);
        assert_ne!(next(4800).0, 0.);
        assert_eq!(next(6500), (6., 5., 8.));
        assert_eq!(walk.next(&mut route, actor, origin, goal, 8050), Err("no_progress"));
        assert_eq!(route.goal, goal);
        let mut moving = Route::new(actor, goal, 0);
        let via = walk.next(&mut moving, origin, origin, goal, 3000).unwrap();
        assert!((horizontal(origin, via) - 10.).abs() < 0.01);
        assert_eq!(moving.goal, goal);
        assert_eq!(walk.next(&mut moving, (0., 4., 34.), origin, goal, 7100), Ok(goal));
    }

    #[test]
    fn continuation_packets_are_distinct_from_focus_and_legacy_moves() {
        let actor = (0., 0., 0.);
        let to = (5., 0., 0.);
        let normal = encode(State::Move, actor, 0., to).unwrap();
        let update = encode(State::Refresh, actor, 0., to).unwrap();
        let mask = (1 << 18) - 1;
        assert_eq!(normal & mask, 25 * 512 + 90);
        assert_eq!(update & mask, (normal & mask) + 131072);
        assert_eq!(update >> 18, 1 + (update & mask) % 7);
        assert!((update & mask) >> 9 > 255);
        assert_eq!(encode(State::Refresh, actor, 0., actor), None);
        assert_eq!(encode(State::Guard, actor, 0., actor).unwrap() & mask, 0);
    }

    #[test]
    fn offsets_are_relative_to_the_player_and_angles_to_the_companion() {
        let p = plan("hold");
        let origin = (0., 2., 0.);
        assert_eq!(p.anchor(origin, 0.), (4., 2., 3.));
        assert!(dist3(p.anchor(origin, 90.), (3., 2., -4.)) < 0.001);
        let decode = |heading| {
            let bits = encode(State::Move, origin, heading, (0., 2., 4.)).unwrap();
            let payload = bits & ((1 << 18) - 1);
            assert_eq!(bits >> 18, 1 + payload % 7);
            (payload & 511, payload >> 9)
        };
        assert_eq!(decode(90.), (270, 20));
        assert_eq!(decode(-90.), (90, 20));
        assert!(encode(State::Move, origin, 0., (0., 2., 55.)).is_none());
    }

    #[test]
    fn follow_preserves_its_band_and_hold_returns_to_the_original_point() {
        let f = plan("follow");
        assert!(!f.needs_move(2., true));
        assert!(!f.needs_move(4., false));
        assert!(f.needs_move(5.1, false));
        assert!(f.needs_move(4., true));
        assert!(plan("hold").needs_move(2., false));
        assert!(!plan("once").needs_move(1.2, true));
        let tight = Plan { near_m: 1, far_m: 2, ..plan("formation") };
        assert!(!tight.needs_move(1.25, true));
        assert!(tight.needs_move(1.3, true));
        assert!(!tight.needs_move(2., false));
        assert!(tight.needs_move(2.1, false));
    }

    #[test]
    fn turning_the_offset_toward_a_stuck_actor_is_not_movement() {
        let actor = (0., 0., 0.);
        let mut route = Route::new(actor, (0., 0., 25.), 0);
        for i in 1..8 {
            assert!(route.update(actor, (0., 0., 25. - i as f32), i * 1000).is_ok());
        }
        assert_eq!(route.update(actor, (0., 0., 15.), 8000), Err("no_progress"));
    }

    #[test]
    fn stationary_route_replans_both_sides_then_reports_a_stop() {
        let actor = (0., 1., 0.);
        let goal = (0., 1., 10.);
        let mut route = Route::new(actor, goal, 0);
        assert_eq!(route.update(actor, goal, 1000), Ok(goal));
        assert_eq!(route.state(), "approaching");
        assert_eq!(route.update(actor, goal, 1500), Ok(goal));
        assert_eq!(route.state(), "repathing");
        let via = route.update(actor, goal, 2700).unwrap();
        assert!(via.0 > 0. && via.2 > 0. && dist3(via, actor) < 5.);
        assert_eq!(route.update(actor, goal, 3500), Ok(via));
        assert_eq!(route.update(actor, goal, 4400), Ok(goal));
        let other = route.update(actor, goal, 4800).unwrap();
        assert!(other.0 < 0. && other.2 > 0.);
        assert_eq!(route.update(actor, goal, 6900), Ok(goal));
        assert_eq!(route.state(), "stalled");
        assert_eq!(route.update(actor, goal, 8000), Err("no_progress"));
    }

    #[test]
    fn walking_around_an_obstacle_gets_more_time_but_not_an_unbounded_loop() {
        let goal = (0., 0., 20.);
        let mut route = Route::new((0., 0., 0.), goal, 0);
        for step in 1..=10 {
            let actor = (step as f32, 0., 0.);
            assert_eq!(route.update(actor, goal, step * 1000), Ok(goal));
            assert_eq!(route.state(), "approaching");
        }
        assert_eq!(route.update((11., 0., 0.), goal, 11_000), Ok(goal));
        assert_eq!(route.state(), "stalled");
        assert_eq!(
            route.update((12., 0., 0.), goal, 12_000),
            Err("no_progress")
        );
    }

    #[test]
    fn advancing_with_a_running_target_and_fighting_are_progress() {
        let mut route = Route::new((0., 0., 0.), (0., 0., 10.), 0);
        for step in 1..=14 {
            let z = step as f32;
            let goal = (0., 0., z + 10.);
            assert_eq!(route.update((0., 0., z), goal, step * 1000), Ok(goal));
            assert_eq!(route.state(), "approaching");
        }
        let actor = (0., 0., 22.);
        let goal = (0., 0., 24.);
        route.reset(actor, goal, 15_000, "engaged");
        assert_eq!(route.state(), "engaged");
        assert_eq!(route.update(actor, goal, 15_100), Ok(goal));
        assert_eq!(route.state(), "approaching");
    }

    #[test]
    fn changing_destination_clears_a_side_step_without_resetting_idle_time() {
        let actor = (1., 0., 0.);
        let goal = (12., 0., 0.);
        let mut route = Route::new(actor, goal, 0);
        let via = route.update(actor, goal, 2600).unwrap();
        assert_ne!(via, goal);
        let moving = (18., 0., 0.);
        assert_eq!(route.update(actor, moving, 3000), Ok(moving));
        assert_eq!(route.update(actor, moving, 8050), Err("no_progress"));
    }

    #[test]
    fn streaming_rebase_preserves_detours_without_counting_them_as_advancement() {
        let actor = (0., 0., 0.);
        let goal = (10., 0., 0.);
        let mut route = Route::new(actor, goal, 0);
        let via = route.update(actor, goal, 2700).unwrap();
        route.rebase((32., 0., 0.));
        let new_actor = (32., 0., 0.);
        let new_goal = (42., 0., 0.);
        assert_eq!(
            route.update(new_actor, new_goal, 3000),
            Ok((via.0 + 32., via.1, via.2))
        );
        assert_eq!(route.update(new_actor, new_goal, 8050), Err("no_progress"));
    }

    #[test]
    fn origin_change_requires_two_independent_matches() {
        let h = (-30.25, 3., -8.);
        let a = (-34., 3., -7.);
        let moved = (1.55, 3., -8.);
        assert_eq!(shift(h, moved, a, (-2., 3., -7.)), Some((32., 0., 0.)));
        assert_eq!(shift(h, moved, a, a), None);
        assert_eq!(shift(h, h, a, (-2., 3., -7.)), None);
    }
}
