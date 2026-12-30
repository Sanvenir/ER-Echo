//! Actor-local navigation. Rust owns the destination and observes movement.
//! Lua asks the game's pathfinder to approach the point, never to warp.
use super::*;
use eldenring::cs::{ChrInsExt, SoloParamRepository, SpEffectParam};

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Plan {
    mode: String,
    forward_m: i32,
    right_m: i32,
    near_m: i32,
    far_m: i32,
    chase_m: i32,
}

impl Plan {
    pub(super) fn valid(&self) -> bool {
        matches!(self.mode.as_str(), "once" | "hold" | "follow")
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
    Battle,
}

fn encode(state: State, origin: Pos, heading: f32, anchor: Pos) -> Option<u32> {
    let payload = match state {
        State::Guard => 0,
        State::Battle => 1 << 17,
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
fn shift(before: Pos, after: Pos, buddy_before: Pos, buddy_after: Pos) -> Option<Pos> {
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

pub(super) struct Order {
    plan: Plan,
    anchor: Pos,
    host: Pos,
    actor: Pos,
    travel_origin: Pos,
    progress_anchor: Pos,
    progress_actor: Pos,
    returning: bool,
    closest: f32,
    progress_at: u64,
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
        let anchor = plan.destination(body, host).ok_or("unavailable")?;
        gesture::reserve_position(chr, TRIGGER, frame)?;
        Ok(Self {
            plan: plan.clone(),
            anchor,
            host,
            actor,
            returning: true,
            travel_origin: actor,
            progress_anchor: anchor,
            progress_actor: actor,
            closest: f32::INFINITY,
            progress_at: now,
            sent: None,
        })
    }

    pub(super) fn tick(
        &mut self,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        field: &battle::Field,
        frame: u64,
        now: u64,
    ) -> Option<Status> {
        match self.update(world, chr, field, frame, now) {
            Ok(status) => status,
            Err(code) => Some(("failed", code)),
        }
    }

    fn update(
        &mut self,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        field: &battle::Field,
        frame: u64,
        now: u64,
    ) -> Result<Option<Status>, &'static str> {
        if crate::movement::inventory_open() || !companion_command::grounded(chr) {
            return Err("interrupted");
        }
        let once = self.plan.mode == "once";
        if gesture::keep_position(chr, TRIGGER, frame, !once)? {
            self.sent = None;
        }
        let body = &world.main_player.as_ref().ok_or("unavailable")?.chr_ins;
        let host = pos(body).ok_or("unavailable")?;
        let actor = pos(chr).ok_or("unavailable")?;
        let delta = shift(self.host, host, self.actor, actor).ok_or("unreachable")?;
        self.host = host;
        self.actor = actor;
        for point in [
            &mut self.travel_origin,
            &mut self.progress_anchor,
            &mut self.progress_actor,
        ] {
            point.0 += delta.0;
            point.1 += delta.1;
            point.2 += delta.2;
        }
        if self.plan.mode == "follow" {
            self.anchor = self.plan.destination(body, host).ok_or("unavailable")?;
        } else {
            self.anchor.0 += delta.0;
            self.anchor.1 += delta.1;
            self.anchor.2 += delta.2;
        }
        let d = dist3(actor, self.anchor);
        // Too distant, directly above or below, or no local ground to share.
        let height = (actor.1 - self.anchor.1).abs();
        if d > 50. || height > 5. || (height > 2. && d < height + 1.) {
            return Err("unreachable");
        }
        self.returning = self.plan.needs_move(d, self.returning) || height > 1.5;
        if once && !self.returning {
            return Ok(Some(("completed", "arrived")));
        }
        let chase = self.plan.chase_m as f32;
        let fighting = !once
            && d <= chase
            && height < 2.
            && companion_command::focus_target::current_enemy(chr)
                .filter(|&h| companion_command::focus_target::valid(world, h))
                .and_then(|h| world.chr_ins_by_handle(&h))
                // A remembered enemy behind cover cannot suspend a public order.
                .filter(|enemy| field.observed(spawn(enemy)))
                .and_then(|enemy| pos(enemy))
                .is_some_and(|enemy| dist3(enemy, self.anchor) <= chase);
        let state = if fighting {
            State::Battle
        } else if self.returning {
            State::Move
        } else {
            State::Guard
        };
        if state != State::Move {
            self.travel_origin = actor;
            self.closest = f32::INFINITY;
        } else if d < self.closest - 0.25
            || (dist3(self.progress_anchor, self.anchor) > 0.5
                && dist3(self.progress_actor, actor) > 0.5
                && dist3(actor, self.progress_anchor) < self.closest - 0.25)
        {
            // A running player can keep the gap constant. Advancing on the
            // previous follow point is progress, a moving goal alone is not.
            self.progress_anchor = self.anchor;
            self.progress_actor = actor;
            self.closest = d;
            self.progress_at = now;
        } else if now.saturating_sub(self.progress_at) > 3200 {
            return Err("unreachable");
        }

        let refresh = match self.sent {
            None => true,
            Some((old, point, at)) => {
                let age = now.saturating_sub(at);
                age >= 120
                    && (state != old
                        || age >= 1200
                        || (state == State::Move && age >= 300 && dist3(point, self.anchor) > 0.75))
            }
        };
        if refresh {
            let heading = senses::heading(chr).ok_or("unavailable")?;
            let bits = encode(state, actor, heading, self.anchor).ok_or("unreachable")?;
            if !send(chr, bits, TRIGGER) {
                return Err("unavailable");
            }
            self.sent = Some((state, self.anchor, now));
        }
        if (state == State::Move && dist3(self.travel_origin, actor) < 0.15)
            || (state == State::Battle && self.returning)
        {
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
        assert!(plan("follow").valid());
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
    fn origin_change_requires_two_independent_matches() {
        let h = (-30.25, 3., -8.);
        let a = (-34., 3., -7.);
        let moved = (1.55, 3., -8.);
        assert_eq!(shift(h, moved, a, (-2., 3., -7.)), Some((32., 0., 0.)));
        assert_eq!(shift(h, moved, a, a), None);
        assert_eq!(shift(h, h, a, (-2., 3., -7.)), None);
    }
}
