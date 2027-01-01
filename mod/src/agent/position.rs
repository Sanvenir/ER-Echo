//! Actor-local navigation. Rust owns the destination and observes movement.
//! Lua asks the game's pathfinder to approach the point, never to warp.
use super::*;
use eldenring::cs::{ChrInsExt, SoloParamRepository, SpEffectParam};

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Plan {
    pub(super) mode: String,
    forward_m: i32,
    right_m: i32,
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
        (matches!(self.mode.as_str(), "once" | "hold" | "follow")
            || (matches!(self.mode.as_str(), "cease" | "retreat" | "resume") && self.forward_m == 0 && self.right_m == 0))
            && (-10..=10).contains(&self.forward_m)
            && (-10..=10).contains(&self.right_m)
            && self.forward_m.pow(2) + self.right_m.pow(2) <= 100
            && (1..=6).contains(&self.near_m)
            && (2..=12).contains(&self.far_m)
            && (3..=35).contains(&self.chase_m)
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

    fn destination(&self, body: &ChrIns, origin: Pos) -> Option<Pos> {
        if self.forward_m == 0 && self.right_m == 0 {
            Some(origin)
        } else {
            Some(self.anchor(origin, senses::heading(body)?))
        }
    }

    // Re-entering the band after crossing its outer edge does not cancel the
    // approach. Once and hold instead have a fixed arrival tolerance.
    fn needs_move(&self, distance: f32, returning: bool) -> bool {
        let limit = match (self.mode.as_str(), returning) {
            ("follow", true) => self.near_m as f32,
            ("follow", false) => self.far_m as f32,
            ("hold", false) => 1.8,
            _ => 1.25,
        };
        distance > limit
    }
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
    Guard,
}

fn encode(state: State, origin: Pos, heading: f32, anchor: Pos) -> Option<u32> {
    let payload = match state {
        State::Guard => 0,
        State::Move => {
            let (dx, dz) = (anchor.0 - origin.0, anchor.2 - origin.2);
            let steps = (dx.hypot(dz) * 5.).round() as u32;
            if !(1..=255).contains(&steps) {
                return None;
            }
            let angle = (dx.atan2(dz).to_degrees() - heading).round() as i32;
            angle.rem_euclid(360) as u32 | steps << 9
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
        if d + 0.35 < previous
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

pub(super) struct Order {
    plan: Plan,
    anchor: Pos,
    host: Pos,
    actor: Pos,
    travel_origin: Pos,
    route: Route,
    returning: bool,
    airborne: Option<u64>,
    sent: Option<(State, Pos, u64)>,
}

impl Order {
    pub(super) fn start(
        plan: &Plan,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        frame: u64,
        now: u64,
    ) -> Result<Self, &'static str> {
        if !plan.valid() || !available() {
            return Err("unavailable");
        }
        let body = &world.main_player.as_ref().ok_or("unavailable")?.chr_ins;
        let host = pos(body).ok_or("unavailable")?;
        let actor = pos(chr).ok_or("unavailable")?;
        let anchor = if plan.cease() { actor } else { plan.destination(body, host).ok_or("unavailable")? };
        gesture::reserve_position(chr, TRIGGER, frame)?;
        Ok(Self {
            plan: plan.clone(),
            anchor,
            host,
            actor,
            returning: true,
            travel_origin: actor,
            route: Route::new(actor, anchor, now),
            airborne: None,
            sent: None,
        })
    }

    pub(super) fn navigation(&self) -> &'static str {
        self.route.state()
    }

    pub(super) fn tick(
        &mut self,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        _field: &battle::Field,
        frame: u64,
        now: u64,
    ) -> Option<Status> {
        match self.update(world, chr, frame, now) {
            Ok(status) => status,
            Err(code) => Some(("failed", code)),
        }
    }

    fn update(
        &mut self,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        frame: u64,
        now: u64,
    ) -> Result<Option<Status>, &'static str> {
        if crate::movement::inventory_open() {
            return Err("interrupted");
        }
        let once = self.plan.mode == "once";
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
        if self.plan.cease() {
            // Do not turn a stop into a return trip after knockback.
            self.anchor = actor;
        } else if self.plan.mode == "follow" {
            self.anchor = self.plan.destination(body, host).ok_or("unavailable")?;
        } else {
            translate(&mut self.anchor, delta);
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
        let d = dist3(actor, self.anchor);
        // Too distant, directly above or below, or no local ground to share.
        let height = (actor.1 - self.anchor.1).abs();
        if d > 50. {
            log::info!(
                "agent position: position_too_far mode={} gap={d:.1}m",
                self.plan.mode
            );
            return Err("position_too_far");
        }
        if height > 5. || (height > 2. && d < height + 1.) {
            log::info!(
                "agent position: height_gap mode={} gap={d:.1}m height={height:.1}m",
                self.plan.mode
            );
            return Err("height_gap");
        }
        self.returning = self.plan.needs_move(d, self.returning) || height > 1.5;
        if once && !self.returning {
            return Ok(Some(("completed", "arrived")));
        }
        // A formation order only licenses movement. A nearby enemy must not
        // turn following or holding into an unsolicited combat order.
        let (state, goal) = if self.returning {
            (State::Move, self.route.update(actor, self.anchor, now)?)
        } else {
            self.travel_origin = actor;
            self.route.reset(actor, self.anchor, now, "holding");
            (State::Guard, self.anchor)
        };

        let refresh = match self.sent {
            None => true,
            Some((old, point, at)) => {
                let age = now.saturating_sub(at);
                age >= 120
                    && (state != old
                        || age >= 1200
                        || (state == State::Move && age >= 300 && dist3(point, goal) > 0.75))
            }
        };
        if refresh {
            let heading = senses::heading(chr).ok_or("unavailable")?;
            let bits = encode(state, actor, heading, goal).ok_or("unreachable")?;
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
            right_m: 10,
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
