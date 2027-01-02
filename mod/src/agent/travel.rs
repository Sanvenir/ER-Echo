//! One course per control session, estimated from horizontal displacements.
//! The character's actual facing remains available for combat and explicit
//! directions. Only a stable course can authorize a new scout.
use super::*;

#[derive(Default)]
pub(super) struct Course {
    witness: Option<Spawn>,
    previous: Option<(u64, Pos, Pos)>,
    steps: VecDeque<Step>,
    axis: Option<f32>,
    established: bool,
    since: u64,
    confirmed: u64,
    last_motion: u64,
    resting_face: f32,
    turn: Option<(u64, f32)>,
    revision: u64,
}

#[derive(Clone, Copy)]
struct Step {
    at: u64,
    ms: u64,
    x: f32,
    z: f32,
}

fn difference(to: f32, from: f32) -> f32 {
    (to - from + 180.).rem_euclid(360.) - 180.
}

impl Course {
    pub(super) fn axis(&self) -> Option<f32> {
        self.axis
    }

    pub(super) fn stable(&self) -> Option<f32> {
        self.axis.filter(|_| self.established)
    }

    pub(super) fn requested(&self, sample_ms: u64) -> Option<f32> {
        self.stable().filter(|_| sample_ms >= self.since)
    }

    pub(super) fn publish(&self, player: &mut Value, actors: &[Actor], grants: &[Target]) {
        if let Some(heading) = self.stable().filter(|_| {
            player.is_object()
                && actors
                    .iter()
                    .any(|a| Some(a.handle) == self.witness && grants.contains(&a.target))
        }) {
            player["travel_heading_deg"] = json!(heading);
        }
    }

    pub(super) fn revision(&self) -> u64 {
        self.revision
    }

    pub(super) fn clear(&mut self) {
        if self.previous.is_some() {
            *self = Self {
                revision: self.revision.wrapping_add(1),
                ..Self::default()
            };
        }
    }

    fn direction(&self, now: u64, window: u64, straight: f32) -> Option<f32> {
        let (mut dx, mut dz, mut walked, mut duration) = (0., 0., 0., 0);
        for step in self.steps.iter().rev().take_while(|s| now - s.at < window) {
            dx += step.x;
            dz += step.z;
            duration += step.ms;
            walked += step.x.hypot(step.z);
        }
        let distance = dx.hypot(dz);
        (duration >= 250 && distance >= 0.75 && distance >= straight * walked)
            .then(|| dx.atan2(dz).to_degrees())
    }

    fn sample(&mut self, host: Pos, buddy: Pos, face: f32, now: u64) {
        let Some((at, before, companion)) = self.previous.replace((now, host, buddy)) else {
            self.axis = Some(face);
            self.resting_face = face;
            self.last_motion = now;
            return;
        };
        let elapsed = now.saturating_sub(at);
        let Some((sx, sy, sz)) = position::shift(before, host, companion, buddy)
            .filter(|_| (1..=300).contains(&elapsed))
        else {
            self.clear();
            return;
        };
        let x = host.0 - before.0 - sx;
        let z = host.2 - before.2 - sz;
        let speed = x.hypot(z) * 1000. / elapsed as f32;
        if speed > 14. || (host.1 - before.1 - sy).abs() > 1.5 {
            self.clear();
            return;
        }
        while self.steps.front().is_some_and(|s| now - s.at >= 1250) {
            self.steps.pop_front();
        }
        if speed < 0.45 {
            let still = now - self.last_motion;
            // A short look around does not move the formation. A deliberate
            // turn at rest establishes a new axis, not a new walking sample.
            if still >= 300 && difference(face, self.resting_face).abs() >= 40. {
                let (since, initial) = *self.turn.get_or_insert((now, face));
                if difference(face, initial).abs() > 8. {
                    self.turn = Some((now, face));
                } else if now - since >= 150 {
                    self.axis = Some(face);
                    self.resting_face = face;
                    self.revision = self.revision.wrapping_add(1);
                    self.established = false;
                    self.steps.clear();
                    self.turn = None;
                }
            } else {
                self.turn = None;
            }
            if still > 1000 {
                self.established = false;
                self.steps.clear();
            }
            return;
        }
        self.turn = None;
        self.last_motion = now;
        self.resting_face = face;
        self.steps.push_back(Step {
            at: now,
            ms: elapsed,
            x,
            z,
        });
        let old = self.axis.unwrap_or(face);
        if self.established || self.steps.len() >= 5 {
            // A real corner or reversal must persist across several samples.
            // Snap once, instead of rotating an offset through a half-circle.
            if let Some(short) = self.direction(now, 350, 0.93) {
                if difference(short, old).abs() >= 50.
                    && difference(x.atan2(z).to_degrees(), short).abs() < 25.
                {
                    self.axis = Some(short);
                    self.established = true;
                    self.since = now;
                    self.confirmed = now;
                    self.steps.retain(|s| now - s.at < 350);
                    return;
                }
            }
        }
        if let Some(long) = self.direction(now, 1250, 0.70) {
            self.confirmed = now;
            let drift = difference(long, old);
            if !self.established {
                self.axis = Some(long);
                self.established = true;
                self.since = now;
            } else if drift.abs() > 2. && drift.abs() < 50. {
                // Estimate a tangent through a bend. An isolated sideways
                // step should not immediately drag a long offset with it.
                let delta = drift * (elapsed as f32 / 320.).min(1.);
                self.axis = Some(difference(old + delta, 0.));
            }
        } else if now - self.confirmed > 500 {
            self.established = false;
        }
    }
}

impl Session {
    pub(super) fn sample_travel(&mut self, world: &WorldChrMan, cfg: &Settings, now: u64) {
        if self
            .travel
            .previous
            .is_some_and(|(at, ..)| now.saturating_sub(at) < 50)
        {
            return;
        }
        let sample = (|| {
            let player = &world.main_player.as_ref()?.chr_ins;
            let actor = self
                .actors
                .iter()
                .find(|a| a.hp > 0 && self.owns(cfg, a.target.slot))?;
            let buddy = resolve(world, actor.handle, actor.target.slot)?;
            if !companion_command::living(buddy) || crate::movement::menu_open() {
                return None;
            }
            Some((
                actor.handle,
                pos(player)?,
                pos(buddy)?,
                senses::heading(player)?,
            ))
        })();
        if let Some((witness, host, buddy, face)) = sample {
            if self.travel.witness != Some(witness) {
                self.travel.clear();
                self.travel.witness = Some(witness);
            }
            self.travel.sample(host, buddy, face, now);
        } else {
            self.travel.clear();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use eldenring::cs::{BlockId, FieldInsSelector};

    fn at(c: &mut Course, tick: u64, x: f32, z: f32, face: f32) {
        c.sample((x, 0., z), (x, 0., z - 2.), face, tick * 100);
    }

    fn walking() -> Course {
        let mut c = Course::default();
        for i in 0..=12 {
            at(&mut c, i, 0., i as f32 * 0.4, 0.);
        }
        assert_eq!(c.stable(), Some(0.));
        c
    }

    #[test]
    fn displacement_beats_facing_and_rejects_a_one_sample_lurch() {
        let mut c = Course::default();
        for i in 0..=2 {
            at(&mut c, i, i as f32 * 0.5, 0., -90.);
            assert!(c.stable().is_none());
        }
        at(&mut c, 3, 1.5, 0., -90.);
        assert_eq!(c.stable(), Some(90.));
        assert!(c.requested(100).is_none());
        at(&mut c, 4, 3.5, 0., 0.);
        assert!(c.stable().is_none());
    }

    #[test]
    fn a_short_sidestep_does_not_redirect_the_party() {
        let mut c = walking();
        at(&mut c, 13, 0.35, 4.8, 90.);
        at(&mut c, 14, 0.65, 4.8, 90.);
        assert!(c.stable().unwrap().abs() < 5.);
        at(&mut c, 15, 0.35, 5., -90.);
        at(&mut c, 16, 0., 5.3, -90.);
        assert!(c.stable().unwrap().abs() < 6.);
        for i in 17..=27 {
            at(&mut c, i, 0., 5.3 + (i - 16) as f32 * 0.4, 0.);
        }
        assert!(c.stable().unwrap().abs() < 4.);
    }

    #[test]
    fn a_corner_changes_course_and_a_reversal_does_not_sweep_an_arc() {
        let mut c = walking();
        let mut reversed = walking();
        for i in 1..=6 {
            let distance = 0.4 * i as f32;
            at(&mut c, 12 + i, distance, 4.8, 90.);
            at(&mut reversed, 12 + i, 0., 4.8 - distance, 180.);
            let h = reversed.axis().unwrap().abs();
            assert!(h < 2. || h > 178.);
        }
        assert!((c.stable().unwrap() - 90.).abs() < 2.);
        assert!((reversed.stable().unwrap().abs() - 180.).abs() < 2.);
        assert!(c.requested(1200).is_none());
        assert!(c.requested(1800).is_some());
        assert_eq!(difference(-179., 179.), 2.);
    }

    #[test]
    fn waiting_keeps_an_existing_destination_until_a_deliberate_turn() {
        let mut c = walking();
        let revision = c.revision();
        for i in 13..=22 {
            at(&mut c, i, 0., 4.8, if i == 18 { 100. } else { 0. });
            assert_eq!(c.stable(), Some(0.));
        }
        at(&mut c, 23, 0., 4.8, 0.);
        assert_eq!(c.stable(), None);
        assert_eq!(c.axis(), Some(0.));
        assert_eq!(c.revision(), revision);
        for i in 24..=27 {
            at(&mut c, i, 0., 4.8, 90.);
        }
        assert_eq!(c.axis(), Some(90.));
        assert!(c.stable().is_none());
        assert_ne!(c.revision(), revision);
    }

    #[test]
    fn both_actors_must_confirm_a_streaming_shift_and_world_change_clears() {
        let mut c = walking();
        at(&mut c, 13, 8., 5.2, 0.);
        assert_eq!(c.stable(), Some(0.));
        c.sample((16., 0., 5.6), (8., 0., 3.6), 0., 1400);
        assert!(c.axis().is_none());
        let mut s = Session {
            travel: walking(),
            ..Default::default()
        };
        s.change_world();
        assert!(s.travel.axis().is_none());
        s.travel = walking();
        s.progress(None, 2, 1500, Some("control_lost"));
        assert!(s.travel.axis().is_none());
    }

    #[test]
    fn snapshot_direction_requires_a_live_grant_on_the_same_witness() {
        let mut c = walking();
        let handle = Spawn(
            Handle {
                block_id: BlockId(1),
                selector: FieldInsSelector(2),
            },
            7,
        );
        c.witness = Some(handle);
        let target = Target {
            slot: 1,
            actor_id: "A2".into(),
        };
        let mut actors = [Actor {
            handle,
            hp: 100,
            pos: None,
            target: target.clone(),
        }];
        let mut player = json!({"heading_deg":120.});
        c.publish(&mut player, &actors, &[]);
        assert!(player.get("travel_heading_deg").is_none());
        actors[0].handle.1 += 1;
        c.publish(&mut player, &actors, std::slice::from_ref(&target));
        assert!(player.get("travel_heading_deg").is_none());
        actors[0].handle = handle;
        c.publish(&mut player, &actors, &[target]);
        assert_eq!(player["travel_heading_deg"], 0.);
        assert_eq!(player["heading_deg"], 120.);
    }
}
