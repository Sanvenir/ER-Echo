//! A standing offset has no task or combat target. It borrows a native
//! position reservation only while closing a gap on the original actor.
use super::*;

pub(super) struct Formation {
    actor: Target,
    handle: Spawn,
    control_seq: u64,
    installation: u64,
    plan: position::Plan,
    stride: position::Stride,
    leg: Option<position::Order>,
    state: &'static str,
    resume_at: u64,
    blocked: Option<(Pos, Pos)>,
    settled: bool,
}

pub(super) fn superseded_by(a: &Args) -> bool {
    a.mode.as_deref() == Some("recall")
        || a.plan.as_ref().is_some_and(|p| p.mode != "scout")
        || a.spell.as_ref().is_some_and(|s| s.rescue())
}

impl Formation {
    fn new(
        actor: &Target,
        handle: Spawn,
        control_seq: u64,
        plan: &position::Plan,
        now: u64,
    ) -> Self {
        Self {
            actor: actor.clone(),
            handle,
            control_seq,
            installation: crate::PROFILE_INSTALLATION.load(Ordering::Acquire),
            plan: plan.clone(),
            stride: position::Stride::default(),
            leg: None,
            state: "paused",
            // Give STOP from a replaced task time to expire.
            resume_at: now + 180,
            blocked: None,
            settled: false,
        }
    }

    pub(super) fn matches(&self, target: &Target, handle: Spawn) -> bool {
        &self.actor == target && self.handle == handle
    }

    fn authorized(&self, s: &Session, cfg: &Settings) -> bool {
        let slot = self.actor.slot;
        self.control_seq == s.control_seq
            && self.installation == crate::PROFILE_INSTALLATION.load(Ordering::Acquire)
            && s.owns(cfg, slot)
            && s.actors
                .iter()
                .any(|a| a.hp > 0 && self.matches(&a.target, a.handle))
            && !s
                .cease
                .get(&slot)
                .is_some_and(|(actor, _)| *actor == self.actor)
    }

    pub(super) fn view(&self) -> Value {
        json!({"forward_m":self.plan.forward_m, "right_m":self.plan.right_m, "state":self.state})
    }

    pub(super) fn moving(&self, target: &Target) -> bool {
        self.leg.is_some() && self.actor == *target
    }

    pub(super) fn navigation(&self) -> Option<&'static str> {
        self.leg.as_ref().map(position::Order::navigation)
    }

    fn release(&mut self, chr: &mut ChrIns, frame: u64) {
        if let Some(mut order) = self.leg.take() {
            order.stop(chr, frame);
        }
    }

    fn revoke(&mut self, world: &WorldChrMan, frame: u64) {
        if self.leg.is_some() {
            if let Some(chr) = world
                .summon_buddy_chr_set
                .characters()
                .find(|c| spawn(c) == self.handle && spirit::is_clone(c))
            {
                self.release(chr, frame);
            }
        }
    }

    pub(super) fn pause(&mut self, chr: &mut ChrIns, frame: u64, now: u64) {
        self.release(chr, frame);
        self.stride = position::Stride::default();
        self.state = "paused";
        self.resume_at = self.resume_at.max(now + 900);
    }

    // A failed route requires a materially different destination or start.
    // Rotating in place by a few degrees must not restart a blocked path.
    fn ready(&mut self, actor: Pos, goal: Pos, gap: f32, now: u64) -> bool {
        if !self.plan.needs_move(gap, !self.settled) {
            self.settled = true;
            self.blocked = None;
            self.state = "holding";
            return false;
        }
        if let Some((from, to)) = self.blocked {
            if now < self.resume_at || (dist3(from, actor) < 5. && dist3(to, goal) < 5.) {
                self.state = "blocked";
                return false;
            }
            self.blocked = None;
        }
        now >= self.resume_at
    }

    fn tick(
        &mut self,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        travel: &travel::Course,
        frame: u64,
        now: u64,
    ) {
        let Some(body) = world.main_player.as_ref().map(|p| &p.chr_ins) else {
            self.pause(chr, frame, now);
            return;
        };
        let (Some(host), Some(actor)) = (pos(body), pos(chr)) else {
            self.pause(chr, frame, now);
            return;
        };
        let Some(goal) = self.plan.destination(body, host, travel) else {
            self.pause(chr, frame, now);
            return;
        };
        let lead = self.stride.sample(host, actor, now);
        if self.leg.is_none() {
            let Ok(gap) = position::gap(actor, host, goal) else {
                self.state = "blocked";
                return;
            };
            // Move with the host as soon as a steady stride is observed.
            // Do not wait to fall outside the stationary formation band.
            let start = lead.is_some() && self.blocked.is_none() && now >= self.resume_at;
            if !start && !self.ready(actor, goal, gap, now) {
                return;
            }
            match position::Order::start(&self.plan, world, chr, travel, frame, now) {
                Ok(order) => self.leg = Some(order),
                Err(_) => {
                    self.pause(chr, frame, now);
                    return;
                }
            }
            self.state = "moving";
            self.settled = false;
        }
        let Some(status) = self.leg.as_mut().and_then(|leg| {
            leg.set_lead(lead);
            leg.tick(world, chr, travel, frame, now)
        }) else {
            return;
        };
        match status {
            ("running", _) => (),
            ("completed", "arrived") => {
                self.release(chr, frame);
                self.state = "holding";
                self.settled = true;
                self.resume_at = now + 700;
            }
            (_, "interrupted" | "busy") => self.pause(chr, frame, now),
            _ => {
                self.release(chr, frame);
                self.state = "blocked";
                self.resume_at = now + 4000;
                if status.1 != "height_gap" && status.1 != "position_too_far" {
                    self.blocked = Some((actor, goal));
                }
            }
        }
    }
}

impl Session {
    pub(super) fn set_formation(
        &mut self,
        world: &WorldChrMan,
        target: &Target,
        chr: &mut ChrIns,
        plan: &position::Plan,
        frame: u64,
        now: u64,
    ) -> Status {
        let Some(body) = world.main_player.as_ref().map(|p| &p.chr_ins) else {
            return ("failed", "unavailable");
        };
        if !position::available()
            || pos(body)
                .and_then(|p| plan.destination(body, p, &self.travel))
                .is_none()
        {
            return ("failed", "unavailable");
        }
        let slot = target.slot;
        self.release_formation(target, chr, frame);
        // Replace another movement instruction. A spell, gesture or focused
        // fight already in progress keeps priority over a new preference.
        if self.tasks.get(&slot).is_some_and(|t| {
            t.position.is_some() || (t.cast.is_none() && t.focus.is_none() && t.gesture.is_none())
        }) {
            if let Some(mut task) = self.tasks.remove(&slot) {
                if task.handle == spawn(chr) {
                    task.stop(chr, frame);
                }
                self.report(&task, ("preempted", "superseded"), now);
            }
        }
        self.formations.insert(
            slot,
            Formation::new(target, spawn(chr), self.control_seq, plan, now),
        );
        ("completed", "formation_set")
    }

    pub(super) fn release_formation(&mut self, target: &Target, chr: &mut ChrIns, frame: u64) {
        if let Some(mut f) = self.formations.remove(&target.slot) {
            if f.matches(target, spawn(chr)) {
                f.release(chr, frame);
            }
        }
    }

    pub(super) fn clear_formations(&mut self, world: Option<&WorldChrMan>, frame: u64) {
        for (_, mut f) in self.formations.drain() {
            if let Some(w) = world {
                f.revoke(w, frame);
            }
        }
    }

    pub(super) fn maintain_formations(
        &mut self,
        world: &WorldChrMan,
        cfg: &Settings,
        frame: u64,
        now: u64,
    ) {
        if self.formations.is_empty() {
            return;
        }
        let mut formations = std::mem::take(&mut self.formations);
        formations.retain(|&slot, f| {
            if !f.authorized(self, cfg) || world.main_player.is_none() {
                f.revoke(world, frame);
                return false;
            }
            let Some(chr) = resolve(world, f.handle, slot) else {
                f.revoke(world, frame);
                return false;
            };
            if !companion_command::living(chr) {
                f.release(chr, frame);
                return false;
            }
            if self.tasks.contains_key(&slot)
                || self.field.defending(slot, now)
                || crate::movement::menu_open()
                || !gesture::clip(chr).is_some_and(|(id, _)| gesture::locomotion(id))
            {
                f.pause(chr, frame, now);
            } else {
                f.tick(world, chr, &self.travel, frame, now);
            }
            true
        });
        self.formations = formations;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use eldenring::cs::{BlockId, FieldInsSelector};

    fn command() -> Args {
        let f: Value = serde_json::from_str(include_str!(
            "../../../tests/fixtures/agent/m2.snapshot.json"
        ))
        .unwrap();
        parse(&json!({"tool":"position","arguments":{
            "request_id":"formation","ttl_ms":1500,"context":f["frame"]["context"],
            "targets":f["frame"]["grants"],
            "plan":{"mode":"formation","right_m":0,"forward_m":15,"near_m":2,"far_m":5,"chase_m":30}
        }}))
        .unwrap()
    }

    fn preference() -> Formation {
        let a = command();
        let who = Spawn(
            Handle {
                block_id: BlockId(1),
                selector: FieldInsSelector(1),
            },
            1,
        );
        Formation::new(&a.targets[0], who, 4, a.plan.as_ref().unwrap(), 0)
    }

    #[test]
    fn standing_offset_is_not_a_task_and_does_not_transfer() {
        let f = preference();
        let target = f.actor.clone();
        let slot = f.actor.slot;
        let cfg = Settings {
            port: 1,
            directory: PathBuf::new(),
            slots: vec![slot],
            perception: "open".into(),
        };
        let mut s = Session {
            control: "ready",
            control_seq: 4,
            ..Default::default()
        };
        s.actors.push(Actor {
            handle: f.handle,
            target: target.clone(),
            hp: 10,
            pos: None,
        });
        assert!(f.authorized(&s, &cfg));
        s.control_seq += 1;
        assert!(!f.authorized(&s, &cfg));
        s.control_seq -= 1;
        s.slot_mask = Some(0);
        assert!(!f.authorized(&s, &cfg));
        s.slot_mask = Some(1 << slot);
        s.actors[0].hp = 0;
        assert!(!f.authorized(&s, &cfg));
        s.actors[0].hp = 10;
        s.actors[0].handle.1 += 1;
        assert!(!f.authorized(&s, &cfg));
        s.actors[0].handle = f.handle;
        s.actors[0].target.actor_id += "new";
        assert!(!f.authorized(&s, &cfg));
        s.actors[0].target = target.clone();
        for mode in ["cease", "retreat"] {
            s.cease.insert(slot, (target.clone(), mode));
            assert!(!f.authorized(&s, &cfg));
        }
        s.cease.clear();
        assert!(f.authorized(&s, &cfg));
        s.formations.insert(slot, f);
        assert!(s.tasks.is_empty() && s.can_defend(slot, &target, 120_000));
        s.progress(None, 1, 120_001, Some("player_override"));
        assert!(s.formations.is_empty());
        s.formations.insert(slot, preference());
        s.change_world();
        assert!(s.formations.is_empty());
    }

    #[test]
    fn hysteresis_and_failed_route_prevent_repeated_takeovers() {
        let mut f = preference();
        let from = (0., 0., 0.);
        let to = (0., 0., 15.);
        assert!(!f.ready(from, to, 15., 100));
        assert!(f.ready(from, to, 15., 200));
        assert!(!f.ready(from, to, 2., 300));
        assert_eq!(
            f.view(),
            json!({"forward_m":15,"right_m":0,"state":"holding"})
        );
        assert!(!f.ready(from, to, 4., 1000));
        assert!(f.ready(from, to, 6., 2000));
        f.blocked = Some((from, to));
        f.resume_at = 8000;
        assert!(!f.ready(from, (0., 0., 22.), 22., 7000));
        assert!(!f.ready(from, (0., 0., 16.), 16., 60_000));
        assert_eq!(f.view()["state"], "blocked");
        assert!(f.ready(from, (0., 0., 22.), 22., 61_000));
    }

    #[test]
    fn recall_and_new_positions_override_but_cast_and_focus_only_pause() {
        let mut a = command();
        a.plan.as_mut().unwrap().mode = "scout".into();
        assert!(!superseded_by(&a));
        for mode in ["once", "hold", "follow", "retreat", "cease"] {
            a.plan.as_mut().unwrap().mode = mode.into();
            assert!(superseded_by(&a));
        }
        a.plan = None;
        a.mode = Some("recall".into());
        assert!(superseded_by(&a));
        a.mode = None;
        a.policy = Some(
            serde_json::from_value(json!({"mode":"force","enemy_id":"T7",
            "protect":0,"assist":0,"finish":0,"spread":0,"hold_ms":0,"chase_m":50}))
            .unwrap(),
        );
        assert!(!superseded_by(&a));
        a.policy = None;
        for (aim, clear) in [("player", false), ("self", false), ("rescue", true)] {
            a.spell = Some(
                serde_json::from_value(json!({"spell_id":1,"aim":aim,"enemy_id":null})).unwrap(),
            );
            assert_eq!(superseded_by(&a), clear);
        }
    }
}
