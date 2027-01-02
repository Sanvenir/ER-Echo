//! Estimate a small horizontal lead from the host's translation, never
//! from the rotation of a long offset. Each actor has its own samples.
use super::*;

#[derive(Default)]
pub(in crate::agent) struct Stride {
    previous: Option<(Pos, Pos, u64)>,
    velocity: Option<(f32, f32)>,
    lead: Option<Pos>,
}

impl Stride {
    pub(in crate::agent) fn sample(&mut self, host: Pos, actor: Pos, now: u64) -> Option<Pos> {
        let Some((before, buddy, at)) = self.previous else {
            self.previous = Some((host, actor, now));
            return None;
        };
        let elapsed = now.saturating_sub(at);
        if elapsed < 55 {
            return self.lead;
        }
        self.previous = Some((host, actor, now));
        let prior = self.velocity.take();
        self.lead = None;
        if elapsed > 250 {
            return None;
        }
        let delta = shift(before, host, buddy, actor)?;
        let scale = 1000. / elapsed as f32;
        let x = (host.0 - before.0 - delta.0) * scale;
        let z = (host.2 - before.2 - delta.2) * scale;
        let speed = x.hypot(z);
        if !(0.55..=12.).contains(&speed) {
            return None;
        }
        self.velocity = Some((x, z));
        let (vx, vz) = prior?;
        // Require two consistent samples. On a reversal, discard the old
        // direction before issuing a new prediction.
        if x * vx + z * vz < 0.5 * speed * vx.hypot(vz) {
            return None;
        }
        let (x, z) = (0.6 * x + 0.4 * vx, 0.6 * z + 0.4 * vz);
        let seconds = (1.75 / x.hypot(z)).min(0.38);
        self.lead = Some((x * seconds, 0., z * seconds));
        self.lead
    }
}

// A normal walk can coast the last metre instead of braking as soon as
// it enters the arrival band. Never start a second walk just to close a
// small gap, and never spend long pushing into an obstacle.
#[derive(Default)]
pub(super) struct Settle {
    inside_since: Option<u64>,
}

impl Settle {
    pub(super) fn coast(&mut self, gap: f32, now: u64, inside: bool) -> bool {
        if !inside {
            self.inside_since = None;
            return false;
        }
        gap > 0.45 && now.saturating_sub(*self.inside_since.get_or_insert(now)) < 480
    }
}

// None means the actor has caught up. Let the existing approach coast
// instead of requesting a backward step or releasing its guard mid-stride.
pub(super) fn steering(host: Pos, actor: Pos, anchor: Pos, lead: Pos) -> Option<Pos> {
    let mut goal = anchor;
    translate(&mut goal, lead);
    let goal = toward(host, goal, 30.);
    let forward = (goal.0 - actor.0) * lead.0 + (goal.2 - actor.2) * lead.2;
    if horizontal(actor, goal) < 0.55 || (horizontal(actor, anchor) <= 2. && forward <= 0.) {
        None
    } else {
        Some(goal)
    }
}

// A large course correction needs a real replan. Compare successive
// world-space points in the actor's current frame, not wrapped yaw angles.
pub(super) fn hard_turn(actor: Pos, previous: Pos, goal: Pos) -> bool {
    let a = horizontal(actor, previous);
    let b = horizontal(actor, goal);
    let dot =
        (previous.0 - actor.0) * (goal.0 - actor.0) + (previous.2 - actor.2) * (goal.2 - actor.2);
    a > 0.55 && horizontal(previous, goal) > 1.25 && dot < 0.5 * a * b
}

#[cfg(test)]
mod tests {
    use super::*;

    const ZERO: Pos = (0., 0., 0.);

    #[test]
    fn finish_close_to_the_anchor_without_waiting_on_a_blocked_last_step() {
        let mut end = Settle::default();
        assert!(!end.coast(3.1, 200, false));
        assert!(end.coast(1.2, 250, true));
        assert!(end.coast(0.9, 380, true));
        assert!(!end.coast(0.42, 440, true));
        assert!(!end.coast(1.4, 550, false));
        assert!(end.coast(1.1, 600, true));
        assert!(!end.coast(1.1, 1080, true));
    }

    #[test]
    fn stopping_reversing_and_lost_samples_drop_the_prediction() {
        let mut stride = Stride::default();
        let mut step = |x, ms| stride.sample((x, 0., 0.), ZERO, ms);
        assert_eq!(step(0., 0), None);
        assert_eq!(step(0.4, 100), None);
        let forward = step(0.8, 200).unwrap();
        assert!(forward.0 > 1. && forward.0 <= 1.75);
        assert_eq!(step(0.82, 205), Some(forward));
        assert_eq!(step(0.4, 300), None);
        assert!(step(0., 400).unwrap().0 < 0.);
        assert_eq!(step(0., 500), None);
        assert_eq!(step(0.7, 600), None);
        assert!(step(1.4, 700).unwrap().0 <= 1.75);
        assert_eq!(step(2.4, 1100), None);
        assert_eq!(step(10.4, 1200), None);
    }

    #[test]
    fn origin_changes_and_vertical_motion_do_not_create_a_stride() {
        let mut stride = Stride::default();
        for n in 0..4 {
            let p = (8. * n as f32, n as f32, 0.);
            assert_eq!(stride.sample(p, p, n * 100), None);
        }
    }

    #[test]
    fn coasting_never_orders_a_uturn_or_extends_the_radius() {
        let lead = (1., 0., 0.);
        assert_eq!(steering(ZERO, ZERO, ZERO, lead), Some(lead));
        assert_eq!(steering(ZERO, (1.2, 0., 0.), ZERO, lead), None);
        let goal = (30., 0., 0.);
        assert_eq!(steering(ZERO, ZERO, goal, lead), Some(goal));
        assert!(!hard_turn(ZERO, goal, (30., 0., 1.)));
        assert!(hard_turn(ZERO, goal, (0., 0., 10.)));
        assert!(hard_turn(ZERO, goal, (-8., 0., 0.)));
    }
}
