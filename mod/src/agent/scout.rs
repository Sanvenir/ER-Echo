//! A single optional advance. The normal position task owns locomotion.
//! This guard can end that task, never create another one or start combat.
use super::*;

pub(super) struct Trip {
    heading: f32,
    revision: u64,
}

impl Trip {
    pub(super) fn start(
        world: &WorldChrMan,
        actor: &ChrIns,
        slot: usize,
        field: &battle::Field,
        travel: &travel::Course,
        sample_ms: u64,
        now: u64,
    ) -> Result<Self, &'static str> {
        let player = &world.main_player.as_ref().ok_or("no_player")?.chr_ins;
        let trip = Self {
            heading: travel.requested(sample_ms).ok_or("no_course")?,
            revision: travel.revision(),
        };
        if dist3(
            pos(player).ok_or("no_position")?,
            pos(actor).ok_or("no_position")?,
        ) > 12.5
        {
            return Err("separated");
        }
        trip.check(world, actor, slot, field, travel, now)?;
        Ok(trip)
    }

    fn in_range(&self, player: Pos, actor: Pos, axis: f32) -> Result<(), &'static str> {
        if (axis - self.heading).to_radians().cos() < 0.5 {
            Err("turned")
        } else if dist3(player, actor) > 21. {
            Err("separated")
        } else if !position::plausible_slope(actor, player, 5.) {
            Err("height_gap")
        } else {
            Ok(())
        }
    }

    pub(super) fn check(
        &self,
        world: &WorldChrMan,
        actor: &ChrIns,
        slot: usize,
        field: &battle::Field,
        travel: &travel::Course,
        now: u64,
    ) -> Result<(), &'static str> {
        let player = &world.main_player.as_ref().ok_or("no_player")?.chr_ins;
        let host = pos(player).ok_or("no_position")?;
        let buddy = pos(actor).ok_or("no_position")?;
        if player.is_locked_on {
            return Err("locked");
        }
        if crate::movement::menu_open() || companion_command::active() {
            return Err("player_override");
        }
        if ![actor, player]
            .iter()
            .all(|c| vitals(c).is_some_and(|(hp, max, ..)| hp > max / 2))
        {
            return Err("health");
        }
        if !field.clear_to_scout(slot, buddy, now) {
            return Err("threat");
        }
        if travel.revision() != self.revision {
            return Err("course_changed");
        }
        // Stopping to wait for the scout is allowed. Starting another
        // trip would require fresh walking evidence.
        self.in_range(host, buddy, travel.axis().ok_or("no_course")?)
    }
}

// The original waypoint may have been overtaken while the scout was
// catching up. Keep its side and allow one new point, on the same trip.
pub(super) struct Advance {
    heading: f32,
    extended: bool,
}

impl Advance {
    pub(super) fn new(heading: f32) -> Self {
        Self {
            heading,
            extended: false,
        }
    }

    fn ahead(from: Pos, to: Pos, axis: f32) -> f32 {
        let (x, z) = axis.to_radians().sin_cos();
        (to.0 - from.0) * x + (to.2 - from.2) * z
    }

    pub(super) fn extend(
        &mut self,
        origin: Pos,
        host: Pos,
        actor: Pos,
        goal: Pos,
        axis: f32,
    ) -> Option<Pos> {
        if self.extended
            || Self::ahead(host, goal, axis) > 2.5
            || Self::ahead(host, actor, axis) < -9.
            || Self::ahead(origin, host, self.heading) < 6.
        {
            return None;
        }
        let (x, z) = axis.to_radians().sin_cos();
        let side = Self::ahead(origin, goal, self.heading + 90.);
        let forward = Self::ahead(origin, goal, self.heading);
        let dx = host.0 - origin.0 + x * forward + z * side;
        let dz = host.2 - origin.2 + z * forward - x * side;
        let scale = (24. / dx.hypot(dz).max(0.01)).min(1.);
        let next = (origin.0 + dx * scale, host.1, origin.2 + dz * scale);
        if Self::ahead(host, next, axis) < 3.5 {
            return None;
        }
        self.extended = true;
        Some(next)
    }

    pub(super) fn arrived(host: Pos, actor: Pos, axis: f32) -> bool {
        Self::ahead(host, actor, axis) >= 2.
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bearings_wrap_and_the_original_walk_cannot_follow_a_turn_or_world_jump() {
        let trip = Trip {
            heading: 175.,
            revision: 0,
        };
        let host = (0., 0., 0.);
        let buddy = (0., -6., -16.);
        assert_eq!(trip.in_range(host, buddy, -178.), Ok(()));
        assert_eq!(trip.in_range(host, buddy, 93.), Err("turned"));
        assert_eq!(trip.in_range(host, (0., 7., 0.), 175.), Err("height_gap"));
        assert_eq!(trip.in_range(host, (25., 0., 0.), 175.), Err("separated"));
    }

    #[test]
    fn scout_only_extends_once_and_requires_a_real_lead() {
        let mut step = Advance::new(0.);
        let origin = (0., 0., 0.);
        let goal = (-3., 0., 12.);
        let actor = (-3., 0., 5.);
        let host = (0., 0., 10.);
        assert_eq!(step.extend(origin, actor, actor, goal, 0.), None);
        assert_eq!(step.extend(origin, host, origin, goal, 0.), None);
        let next = step.extend(origin, host, actor, goal, 0.).unwrap();
        assert!((next.0 + 3.).abs() < 0.01 && (next.2 - 22.).abs() < 0.01);
        let stop = (0., 0., 16.);
        assert!(!Advance::arrived(stop, goal, 0.));
        assert!(Advance::arrived(stop, next, 0.));
        assert!(!Advance::arrived(stop, next, 180.));
        assert!(step.extend(origin, stop, host, goal, 0.).is_none());
        let far = (0., 0., 16.);
        let bounded = Advance::new(0.)
            .extend(origin, stop, goal, far, 0.)
            .unwrap();
        assert_eq!(bounded.2, 24.);
    }
}
