//! Public contacts are created only *after* applying the local perception ceiling.
//! The bridge separately assigns E numbers; T numbers live for one continuous sighting.
use super::*;
use crate::companion_command::focus_target as native;
use eldenring::cs::{ChrInsExt, SoloParamRepository, SpEffectParam};

const PULSE: i32 = 13710;
const CLEAR: i32 = 13711;
const DAMAGE_WINDOW: u64 = 5000;

pub(super) fn available() -> bool {
    native::available()
        && position::available()
        && unsafe { SoloParamRepository::instance() }.is_ok_and(|p| {
            [PULSE, CLEAR]
                .iter()
                .all(|id| p.get::<SpEffectParam>(*id as u32).is_some())
        })
}

#[derive(Default)]
struct Health {
    last: Option<(Spawn, i32, Option<Handle>)>,
    damage: Option<(u64, i32, Option<Handle>)>,
}
impl Health {
    fn note(&mut self, id: Spawn, hp: i32, max: i32, source: Option<Handle>, now: u64) {
        if let Some((_, before, last)) = self.last.filter(|(h, _, _)| *h == id) {
            let lost = before.min(max) - hp;
            if lost > 0 {
                // last_hit_by may describe a much older attack, or environmental damage.
                self.damage = Some((now, lost, source.filter(|_| last != source)));
            }
        } else {
            self.damage = None;
        }
        self.last = Some((id, hp, source));
        if self
            .damage
            .is_some_and(|(t, _, _)| now.saturating_sub(t) > DAMAGE_WINDOW)
        {
            self.damage = None;
        }
    }
}

pub(super) struct Contact {
    pub(super) id: String,
    who: Spawn,
    at: Pos,
    range: f32,
    fraction: f32,
    locked: bool,
    engaged: Vec<usize>,
    threat: Option<usize>,
    hit_host: bool,
}
#[derive(Default)]
pub(super) struct Field {
    seq: u64,
    pub(super) visible: Vec<Contact>,
    health: HashMap<usize, Health>,
}
struct Member {
    slot: usize,
    handle: Handle,
    pos: Option<Pos>,
    enemy: Option<Handle>,
    order: Option<Handle>,
    damage: Option<(u64, i32, Option<Handle>)>,
}
impl Field {
    pub(super) fn reset(&mut self) {
        self.visible.clear();
        self.health.clear();
    }
    fn sample(
        &mut self,
        chr: &ChrIns,
        slot: usize,
        row: &mut Value,
        enemy: Option<Handle>,
        order: Option<Handle>,
        now: u64,
    ) -> Member {
        let health = self.health.entry(slot).or_default();
        if let Some((hp, max, ..)) = vitals(chr) {
            health.note(spawn(chr), hp, max, senses::attacker(chr), now);
        }
        let (sp, max) = senses::stamina(chr);
        row["stamina"] = json!(sp);
        row["max_stamina"] = json!(max);
        row["heading_deg"] = json!(senses::heading(chr));
        row["damage"] = json!(health.damage.map_or(0, |d| d.1));
        row["damage_age_ms"] = json!(health.damage.map(|d| now.saturating_sub(d.0)));
        Member {
            slot,
            handle: chr.field_ins_handle,
            pos: pos(chr),
            enemy,
            order,
            damage: health.damage,
        }
    }
    pub(super) fn has(&self, id: &str) -> bool {
        self.visible.iter().any(|e| e.id == id)
    }
    // Yield the formation to an actual fight. A lock or a visible neutral
    // character alone neither suppresses movement nor starts an attack.
    pub(super) fn defending(&self, slot: usize, now: u64) -> bool {
        self.health.get(&slot).and_then(|h| h.damage)
            .is_some_and(|(at, ..)| now.saturating_sub(at) < 1800)
            || self.visible.iter().any(|e| e.engaged.contains(&slot) || e.threat == Some(slot))
    }
    // Use only this session's visible field. Nearby unengaged enemies
    // can veto a walk, but can never become targets through this test.
    pub(super) fn clear_to_scout(&self, slot: usize, actor: Pos, now: u64) -> bool {
        !self.defending(0, now) && !self.defending(slot, now)
            && !self.visible.iter().any(|e| {
                e.locked || e.hit_host || e.threat.is_some() || !e.engaged.is_empty()
                    || e.range < 10. || dist3(actor, e.at) < 10.
            })
    }
    pub(super) fn observed(&self, target: Spawn) -> bool {
        self.visible.iter().any(|e| e.who == target)
    }
    pub(super) fn instance(&self, id: &str) -> Option<Spawn> {
        self.visible.iter().find(|e| e.id == id).map(|e| e.who)
    }
    fn label(&self, h: Option<Handle>) -> Option<&str> {
        let h = h?;
        self.visible
            .iter()
            .find(|e| e.who.0 == h)
            .map(|e| e.id.as_str())
    }
    fn annotate(&self, row: &mut Value, m: &Member) {
        row["enemy_id"] = json!(self.label(m.enemy));
        row["attacker_id"] = json!(self.label(m.damage.and_then(|d| d.2)));
        if m.slot > 0 {
            row["order_enemy_id"] = json!(self.label(m.order));
        }
    }
}

// Re-evaluate protection when a known enemy changes whom it is fighting,
// without waking on every movement sample or a reordering by distance.
fn changed(old: &[Contact], new: &[Contact]) -> bool {
    old.len() != new.len()
        || old.iter().any(|e| {
            !new.iter()
                .any(|n| e.id == n.id && e.threat == n.threat && e.engaged == n.engaged)
        })
}

fn relative_heading(from: Pos, to: Pos, heading: f32) -> f32 {
    ((to.0 - from.0).atan2(to.2 - from.2).to_degrees() - heading + 180.).rem_euclid(360.) - 180.
}

impl Session {
    pub(super) fn contacts(
        &mut self,
        world: &WorldChrMan,
        mode: &str,
        now: u64,
        locked: Option<Handle>,
        player: &mut Value,
        rows: &mut [Value],
    ) -> Vec<Value> {
        let Some(host) = world.main_player.as_ref().map(|p| &p.chr_ins) else {
            return vec![];
        };
        if player.is_null() {
            self.field.reset();
            return vec![];
        }
        let mut team = vec![self.field.sample(host, 0, player, locked, None, now)];
        for (actor, row) in self.actors.iter().zip(rows.iter_mut()) {
            let slot = actor.target.slot;
            let Some(chr) = resolve(world, actor.handle, slot) else {
                continue;
            };
            let aim = (mode != "party" && actor.hp > 0)
                .then(|| native::current_enemy(chr))
                .flatten();
            let order = self
                .tasks
                .get(&slot)
                .filter(|t| t.handle == actor.handle)
                .and_then(|t| t.focus.as_ref())
                .map(|o| o.selected.0);
            team.push(self.field.sample(chr, slot, row, aim, order, now));
        }
        self.field
            .health
            .retain(|slot, _| team.iter().any(|m| m.slot == *slot));
        let mut next = Vec::new();
        if mode != "party" {
            if let Some(origin) = team[0].pos {
                // Shared mode resolves only party leads. No traversal, rank or count
                // of unseen enemies can influence the public stream.
                let mut leads = Vec::new();
                for m in &team {
                    if let Some(h) = m.enemy {
                        if !leads.contains(&h) {
                            leads.push(h);
                        }
                    }
                }
                if mode == "open" {
                    for set in world.chr_sets.iter().flatten() {
                        for chr in set.characters() {
                            if distance(pos(chr), Some(origin)).is_some_and(|d| d <= 35.)
                                && !leads.contains(&chr.field_ins_handle)
                            {
                                leads.push(chr.field_ins_handle);
                            }
                        }
                    }
                }
                for h in leads {
                    if !native::valid(world, h) {
                        continue;
                    }
                    let Some(c) = world.chr_ins_by_handle(&h) else {
                        continue;
                    };
                    if matches!(c.team_type, 0 | 1 | 8 | 12 | 14 | 15 | 47)
                        || c.npc_param_id <= 0
                        || c.npc_id == 100
                    {
                        continue;
                    }
                    let (Some(at), Some((hp, max, ..))) = (pos(c), vitals(c)) else {
                        continue;
                    };
                    let range = dist3(at, origin);
                    let is_lock = locked == Some(h);
                    if !range.is_finite() || range > 100000. || (!is_lock && range > 35.) {
                        continue;
                    }
                    let aiming = senses::threatening(c);
                    let threat = team
                        .iter()
                        .find(|m| Some(m.handle) == aiming)
                        .map(|m| m.slot);
                    let hit_host = team[0].damage.is_some_and(|d| d.2 == Some(h));
                    let mut engaged = Vec::new();
                    for m in &team[1..] {
                        if m.enemy != Some(h) {
                            continue;
                        }
                        // A forced target alone is not an observation. Require
                        // independent, nearby reciprocal combat or actual damage.
                        let struck = m.damage.is_some_and(|d| d.2 == Some(h));
                        if (threat.is_some() || struck || hit_host)
                            && m.pos
                                .is_some_and(|p| (at.1 - p.1).abs() <= 4. && dist3(at, p) <= 15.)
                        {
                            engaged.push(m.slot);
                        }
                    }
                    if mode == "shared" && !is_lock && engaged.is_empty() {
                        continue;
                    }
                    engaged.sort_unstable();
                    next.push((
                        Contact {
                            id: String::new(),
                            who: spawn(c),
                            at,
                            range,
                            fraction: (hp as f32 / max as f32).clamp(0., 1.),
                            locked: is_lock,
                            engaged,
                            threat,
                            hit_host,
                        },
                        hp,
                        max,
                        senses::boss(c),
                    ));
                }
            }
        }
        next.sort_by(|(a, ..), (b, ..)| {
            b.locked
                .cmp(&a.locked)
                .then(a.engaged.is_empty().cmp(&b.engaged.is_empty()))
                .then(a.range.total_cmp(&b.range))
        });
        next.truncate(32);
        let old = std::mem::take(&mut self.field.visible);
        let heading = senses::heading(host);
        let mut out = Vec::new();
        for (mut e, hp, max, boss) in next {
            e.id = if let Some(prev) = old.iter().find(|p| p.who == e.who) {
                prev.id.clone()
            } else {
                self.field.seq += 1;
                format!("T{}", self.field.seq)
            };
            let bearing = team[0]
                .pos
                .zip(heading)
                .map(|(a, h)| relative_heading(a, e.at, h));
            out.push(json!({"ref":e.id,"hp":hp,"max_hp":max,"pos":point(Some(e.at)),"distance_m":e.range,
                "height_m":team[0].pos.map(|p|e.at.1-p.1),"bearing_deg":bearing,"boss":boss,
                "engaged_by":e.engaged,"attacking":e.threat,
                "source":if e.locked {"player_lock"}else if !e.engaged.is_empty(){"party_contact"}else{"unconfirmed"}}));
            self.field.visible.push(e);
        }
        if changed(&old, &self.field.visible) {
            self.event(now, "contacts_changed", None, None);
        }
        self.field.annotate(player, &team[0]);
        for (row, m) in rows.iter_mut().zip(&team[1..]) {
            self.field.annotate(row, m);
        }
        out
    }
}
// Preferences are per order. Shared NpcThinkParam rows and saved profiles are never edited.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Policy {
    mode: String,
    pub(super) enemy_id: Option<String>,
    protect: u8,
    assist: u8,
    finish: u8,
    spread: u8,
    hold_ms: u64,
    chase_m: u8,
}
impl Policy {
    pub(super) fn valid(&self) -> bool {
        let weights = [self.protect, self.assist, self.finish, self.spread];
        weights.iter().all(|v| *v <= 100)
            && self.hold_ms <= 5000
            && (3..=50).contains(&self.chase_m)
            && match self.mode.as_str() {
                "force" | "prefer" => self.enemy_id.as_deref().is_some_and(valid_id),
                "weights" => self.enemy_id.is_none() && weights.iter().any(|v| *v > 0),
                _ => false,
            }
    }
    fn score(&self, e: &Contact, slot: usize, distance: f32, others: usize) -> f32 {
        let player_pressure = if e.hit_host || e.threat == Some(0) {
            1.
        } else {
            (1. - e.range / 12.).max(0.) * 0.5
        };
        let crowd = others.max(e.engaged.iter().filter(|s| **s != slot).count());
        self.protect as f32 * player_pressure
            + self.assist as f32 * (e.locked as u8 as f32)
            + self.finish as f32 * (1. - e.fraction)
            - self.spread as f32 * (crowd.min(3) as f32)
            + if self.mode == "prefer" && self.enemy_id.as_ref() == Some(&e.id) {
                60.
            } else {
                0.
            }
            - distance * 0.6
    }
    fn choose<'a>(
        &self,
        field: &'a Field,
        slot: usize,
        from: Pos,
        claims: &[Handle],
        keep: Option<Spawn>,
    ) -> Result<&'a Contact, &'static str> {
        let max = self.chase_m as f32;
        let mut best = None;
        let mut highest = f32::NEG_INFINITY;
        let mut failure = if self.mode == "force" {
            "target_lost"
        } else {
            "no_contact"
        };
        for e in &field.visible {
            if self.mode == "force" && self.enemy_id.as_ref() != Some(&e.id) {
                continue;
            }
            // If a candidate is inside the player's chase radius but on
            // another level, increasing the radius alone will not help.
            if e.range > max {
                if failure != "height_gap" {
                    failure = "target_too_far";
                }
                continue;
            }
            if !position::plausible_slope(e.at, from, 6.) {
                failure = "height_gap";
                continue;
            }
            if Some(e.who) == keep {
                return Ok(e);
            }
            let score = self.score(
                e,
                slot,
                dist3(from, e.at),
                claims.iter().filter(|&&h| h == e.who.0).count(),
            );
            if score > highest {
                highest = score;
                best = Some(e)
            }
        }
        best.ok_or(failure)
    }
}

pub(super) struct Order {
    pub(super) selected: Spawn,
    policy: Policy,
    slot: usize,
    next_change: u64,
    next_update: u64,
    next_pulse: u64,
    route: position::Route,
    observed: Option<(Pos, Pos)>,
    combat_until: u64,
    pursuing: bool,
    bound: bool,
}

// Native target assignment can succeed while the AI is still waiting on
// sight or pathfinding. Require a close reciprocal encounter or an attack
// animation before treating a stationary actor as fighting. The clip bank
// matches attack_trace.rs, and does not imply that a hit landed.
fn fighting(tracking: bool, gap: f32, engaged: bool, animation: Option<i32>) -> bool {
    tracking
        && ((gap < 4. && engaged)
            || animation.is_some_and(|id| (30_000..40_000).contains(&(id % 1_000_000))))
}

fn approach_goal(
    actor: Pos,
    goal: Pos,
    tracking: bool,
    pursuing: bool,
    navigation: &str,
) -> Option<Pos> {
    if navigation == "engaged" {
        return None;
    }
    let (dx, dz) = (goal.0 - actor.0, goal.2 - actor.2);
    let distance = dx.hypot(dz);
    let repath = matches!(navigation, "repathing" | "stalled");
    // Give native combat the first opportunity to close and attack. If
    // movement stalls, force a fresh point even when TARGET_ENE_0 matches.
    if distance <= 2.1 || (tracking && !repath && (!pursuing || distance <= 5.)) {
        return None;
    }
    Some(position::segment(actor, goal))
}

fn log_rejection(slot: usize, reason: &str, policy: &Policy, field: &Field, actor: Pos) {
    if !matches!(reason, "target_too_far" | "height_gap") {
        return;
    }
    let nearest = field
        .visible
        .iter()
        .filter(|e| policy.mode != "force" || policy.enemy_id.as_ref() == Some(&e.id))
        .min_by(|a, b| a.range.total_cmp(&b.range));
    if let Some(e) = nearest {
        log::info!(
            "agent pursuit: slot={slot} reason={reason} nearest_candidate={:.1}m leash={}m height={:.1}m actor_gap={:.1}m",
            e.range, policy.chase_m, (e.at.1 - actor.1).abs(), dist3(e.at, actor)
        );
    }
}

impl Order {
    pub(super) fn prepare(
        p: &Policy,
        slot: usize,
        chr: &ChrIns,
        field: &Field,
        claims: &[Handle],
        now: u64,
    ) -> Result<Self, &'static str> {
        if !available() {
            return Err("unavailable");
        }
        let from = pos(chr).ok_or("unavailable")?;
        let e = p
            .choose(field, slot, from, claims, None)
            .inspect_err(|reason| log_rejection(slot, reason, p, field, from))?;
        log::info!(
            "agent pursuit: slot={slot} target={:.1}m leash={}m height={:.1}m actor_gap={:.1}m",
            e.range,
            p.chase_m,
            (e.at.1 - from.1).abs(),
            dist3(e.at, from)
        );
        Ok(Self {
            selected: e.who,
            policy: p.clone(),
            slot,
            next_change: now + p.hold_ms,
            next_update: 0,
            next_pulse: 0,
            route: position::Route::new(from, e.at, now),
            observed: None,
            combat_until: 0,
            pursuing: false,
            bound: false,
        })
    }

    pub(super) fn navigation(&self) -> &'static str {
        self.route.state()
    }

    pub(super) fn tick(
        &mut self,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        field: &Field,
        open: bool,
        now: u64,
        claims: &[Handle],
    ) -> Option<Status> {
        // Observe death before the next sample retires its public contact.
        let Some(from) = pos(chr) else {
            return Some(("failed", "unavailable"));
        };
        let target = self.selected;
        let Some(enemy) = world
            .chr_ins_by_handle(&target.0)
            .filter(|v| spawn(v) == target && senses::loaded(v))
        else {
            return Some(("failed", "target_lost"));
        };
        let Some(current) = field.visible.iter().find(|e| e.who == target) else {
            return Some(("failed", "target_lost"));
        };
        // Don't turn an unloaded or out-of-view target into a kill confirmation.
        if vitals(enemy).is_some_and(|v| v.0 == 0) {
            let locked = world
                .main_player
                .as_ref()
                .is_some_and(|p| p.chr_ins.is_locked_on && p.locked_on_enemy == target.0);
            let close = distance(pos(enemy), Some(from)).is_some_and(|d| d < 5.);
            return Some(
                if open || locked || (close && current.engaged.contains(&self.slot)) {
                    ("completed", "target_down")
                } else {
                    ("failed", "target_lost")
                },
            );
        }
        if now < self.next_update {
            return None;
        }
        self.next_update = now + 100;
        if !native::valid(world, target.0) {
            return Some(("failed", "target_lost"));
        }
        let next = match self.policy.choose(
            field,
            self.slot,
            from,
            claims,
            (now < self.next_change).then_some(target),
        ) {
            Ok(next) => next,
            Err(reason) => {
                log_rejection(self.slot, reason, &self.policy, field, from);
                return Some(("failed", reason));
            }
        };
        if next.who != target {
            if self.bound {
                native::assign(chr, None);
            }
            self.bound = false;
            self.selected = next.who;
            self.pursuing = false;
            self.next_change = now + self.policy.hold_ms.max(400);
            self.route = position::Route::new(from, next.at, now);
            self.observed = None;
            self.combat_until = 0;
            self.next_pulse = 0;
        }
        let h = self.selected.0;
        if !native::valid(world, h) {
            return Some(("failed", "target_lost"));
        }
        let Some(enemy) = world
            .chr_ins_by_handle(&h)
            .filter(|v| spawn(v) == self.selected && senses::loaded(v))
        else {
            return Some(("failed", "target_lost"));
        };
        let Some(point) = pos(enemy) else {
            return Some(("failed", "target_lost"));
        };
        if !position::plausible_slope(point, from, 6.) {
            return Some(("failed", "height_gap"));
        }
        let Some(gap) = distance(Some(from), Some(point)) else {
            return Some(("failed", "target_lost"));
        };
        let Some(host) = world.main_player.as_ref().and_then(|p| pos(&p.chr_ins)) else {
            return Some(("failed", "unavailable"));
        };
        let outer = dist3(host, from);
        if dist3(host, point) > self.policy.chase_m as f32 {
            return Some(("failed", "target_too_far"));
        }
        if outer > self.policy.chase_m as f32 + 2. {
            log::info!(
                "agent pursuit: slot={} reason=pursuer_too_far actor_range={outer:.1}m leash={}m target={:.1}m",
                self.slot, self.policy.chase_m, next.range
            );
            return Some(("failed", "pursuer_too_far"));
        }
        if !self.bound || native::current_enemy(chr) != Some(h) {
            if !native::assign(chr, Some(enemy)) {
                return Some(("failed", "unavailable"));
            }
            self.bound = true;
        }
        let tracking = native::current_enemy(chr) == Some(h);
        if let Some((previous_host, previous_actor)) = self.observed.replace((host, from)) {
            if let Some(delta) = position::shift(previous_host, host, previous_actor, from) {
                self.route.rebase(delta);
            } else {
                // Drop any fixed detour on an ambiguous coordinate change.
                // The live target has already been revalidated this tick.
                self.route = position::Route::new(from, point, now);
            }
        }
        if fighting(
            tracking,
            gap,
            next.engaged.contains(&self.slot),
            gesture::clip(chr).map(|c| c.0),
        ) {
            self.combat_until = now + 1000;
        }
        let previous = self.navigation();
        let goal = if tracking && now < self.combat_until {
            self.route.reset(from, point, now, "engaged");
            None
        } else {
            let via = match self.route.update(from, point, now) {
                Ok(via) => via,
                Err(reason) => {
                    log::info!(
                        "agent pursuit: slot={} reason={reason} tracking={tracking} actor_gap={gap:.1}m target={:.1}m leash={}m",
                        self.slot, next.range, self.policy.chase_m
                    );
                    return Some(("failed", reason));
                }
            };
            // A lateral probe is never allowed to expand the order's leash.
            let destination = if dist3(host, via) <= self.policy.chase_m as f32 + 2. {
                via
            } else {
                point
            };
            approach_goal(
                from,
                destination,
                tracking,
                self.pursuing,
                self.navigation(),
            )
        };
        if self.navigation() != previous {
            log::info!(
                "agent pursuit: slot={} navigation={} tracking={tracking} actor_gap={gap:.1}m target={:.1}m",
                self.slot, self.navigation(), next.range
            );
        }
        let pursuit = goal.is_some();
        if now >= self.next_pulse || pursuit != self.pursuing {
            if !position::focus_pulse(chr, PULSE, goal) {
                return Some(("failed", "unavailable"));
            }
            self.pursuing = pursuit;
            self.next_pulse = now + 400;
        }
        Some(("running", if tracking { "tracking" } else { "targeting" }))
    }
    pub(super) fn stop(&mut self, chr: &mut ChrIns) {
        if self.bound {
            // gesture::tick precedes us. Do not clear a newer player focus!
            if !companion_command::player_focus() {
                native::assign(chr, None);
            }
            chr.apply_speffect(CLEAR, true);
            self.bound = false;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use eldenring::cs::{BlockId, FieldInsSelector};

    fn who(i: u32) -> Spawn {
        Spawn(
            Handle {
                block_id: BlockId(1),
                selector: FieldInsSelector(i),
            },
            i as usize,
        )
    }
    fn enemy(i: u32) -> Contact {
        Contact {
            id: format!("T{i}"),
            who: who(i),
            at: (0., 0., i as f32 + 2.),
            range: i as f32 + 2.,
            fraction: 1.,
            locked: false,
            engaged: vec![],
            threat: None,
            hit_host: false,
        }
    }
    fn policy() -> Policy {
        Policy {
            mode: "weights".into(),
            enemy_id: None,
            protect: 0,
            assist: 0,
            finish: 0,
            spread: 0,
            hold_ms: 1000,
            chase_m: 25,
        }
    }
    #[test]
    fn navigation_requires_a_visible_instance_not_a_reused_handle() {
        let mut f = Field::default();
        assert!(!f.observed(who(1)));
        f.visible.push(enemy(1));
        assert!(f.observed(who(1)));
        assert!(!f.observed(Spawn(who(1).0, 42)));
        f.reset();
        assert!(!f.observed(who(1)));
    }

    #[test]
    fn target_assignment_alone_cannot_mask_a_stall() {
        let actor = (0., 0., 0.);
        let target = (0., 0., 18.);
        let mut route = position::Route::new(actor, target, 0);
        assert_eq!(
            approach_goal(actor, target, true, false, route.state()),
            None
        );
        let aim = route.update(actor, target, 1250).unwrap();
        assert_eq!(route.state(), "repathing");
        assert_eq!(
            approach_goal(actor, aim, true, false, route.state()),
            Some(target)
        );
        let aim = route.update(actor, target, 2800).unwrap();
        assert_ne!(aim, target);
        assert_eq!(
            approach_goal(actor, aim, true, true, route.state()),
            Some(aim)
        );
        assert_eq!(route.update(actor, target, 8150), Err("no_progress"));
    }

    #[test]
    fn tracking_ignores_other_fights_and_respects_melee_and_ranged_attacks() {
        assert!(!fighting(true, 3., false, Some(0)));
        assert!(!fighting(true, 8., true, Some(20_010)));
        assert!(!fighting(false, 2., true, Some(23_030_040)));
        assert!(fighting(true, 2., true, Some(20_010)));
        assert!(fighting(true, 12., false, Some(23_030_040)));
        let actor = (0., 0., 0.);
        let target = (12., 0., 0.);
        assert_eq!(approach_goal(actor, target, true, true, "engaged"), None);
        assert_eq!(
            approach_goal(actor, (4., 0., 0.), true, true, "approaching"),
            None
        );
        assert_eq!(
            approach_goal(actor, target, false, false, "approaching"),
            Some(target)
        );
    }

    #[test]
    fn long_chase_encodes_an_intermediate_point_in_the_native_packet() {
        let actor = (36., 0., 0.);
        let target = (-35., 0., 0.);
        let via = approach_goal(actor, target, true, false, "repathing").unwrap();
        assert!(dist3(actor, via) <= 51.);
        assert!(via.0 > target.0 && via.0 < 0.);
        assert_eq!(
            approach_goal(actor, (36., 2., 0.), true, false, "repathing"),
            None
        );
    }

    #[test]
    fn an_extended_order_needs_a_gentle_slope_and_a_live_in_range_target() {
        let mut f = Field::default();
        let mut order = Policy { mode: "force".into(), enemy_id: Some("T1".into()), chase_m: 50, ..policy() };
        assert!(order.valid());
        order.chase_m = 51;
        assert!(!order.valid());
        order.chase_m = 50;
        let pick = |f: &Field| order.choose(f, 2, (0., 0., 0.), &[], None).map(|e| e.who.1);
        f.visible.push(enemy(1));
        f.visible[0].range = 50.;
        f.visible[0].at = (0., 12., 48.);
        assert_eq!(pick(&f), Ok(1));
        f.visible[0].range = 50.1;
        assert_eq!(pick(&f), Err("target_too_far"));
        for point in [(0., 12.1, 40.), (0., -8., 15.), (0., 4., 0.)] {
            f.visible[0].at = point;
            f.visible[0].range = dist3(point, (0., 0., 0.));
            assert_eq!(pick(&f), Err("height_gap"));
        }
    }

    #[test]
    fn only_fighting_or_damage_causes_defensive_yield() {
        let mut f = Field::default();
        f.visible.push(enemy(2));
        f.visible[0].locked = true;
        assert!(!f.defending(1, 0));
        f.visible[0].engaged.push(2);
        assert!(f.defending(2, 0) && !f.defending(1, 0));
        f.visible[0].threat = Some(1);
        assert!(f.defending(1, 0));
        f.visible.clear();
        f.health.entry(1).or_default().damage = Some((500, 10, None));
        assert!(f.defending(1, 1500));
        assert!(!f.defending(1, 2500));
    }

    #[test]
    fn pursuit_rejections_distinguish_range_height_and_missing_targets() {
        let mut f = Field::default();
        let force = Policy {
            mode: "force".into(),
            enemy_id: Some("T1".into()),
            chase_m: 15,
            ..policy()
        };
        let pick = |p: &Policy, field: &Field| {
            p.choose(field, 2, (0., 0., 0.), &[], None).map(|e| e.who.1)
        };
        assert_eq!(pick(&policy(), &f), Err("no_contact"));
        f.visible.push(enemy(2));
        assert_eq!(pick(&force, &f), Err("target_lost"));
        let mut target = enemy(1);
        target.range = 22.;
        target.at.2 = 22.;
        f.visible.push(target);
        assert_eq!(pick(&force, &f), Err("target_too_far"));
        assert_eq!(pick(&policy(), &f), Ok(2));
        f.visible[1].range = 15.;
        f.visible[1].at.2 = 12.;
        f.visible[1].at.1 = 6.01;
        assert_eq!(pick(&force, &f), Err("height_gap"));
        f.visible[0].range = 36.;
        assert_eq!(pick(&policy(), &f), Err("height_gap"));
        f.visible.reverse();
        assert_eq!(pick(&policy(), &f), Err("height_gap"));
        f.visible[0].at.1 = 6.;
        assert_eq!(pick(&force, &f), Ok(1));
    }

    #[test]
    fn weighted_switching_preserves_friends_and_chase_ceiling() {
        let mut f = Field {
            visible: (1..=5).map(enemy).collect(),
            ..Default::default()
        };
        f.visible[1].locked = true;
        f.visible[2].threat = Some(0);
        f.visible[3].fraction = 0.1;
        f.visible[4].hit_host = true;
        f.visible[4].range = 30.;
        let pick = |p: Policy, keep| {
            p.choose(&f, 2, (0., 0., 0.), &[who(1).0], keep)
                .ok()
                .map(|e| e.who.1)
        };
        assert_eq!(
            pick(
                Policy {
                    assist: 90,
                    ..policy()
                },
                None
            ),
            Some(2)
        );
        assert_eq!(
            pick(
                Policy {
                    protect: 90,
                    ..policy()
                },
                None
            ),
            Some(3)
        );
        assert_eq!(
            pick(
                Policy {
                    finish: 90,
                    ..policy()
                },
                None
            ),
            Some(4)
        );
        assert_eq!(
            pick(
                Policy {
                    spread: 90,
                    ..policy()
                },
                None
            ),
            Some(2)
        );
        assert_eq!(
            pick(
                Policy {
                    finish: 90,
                    ..policy()
                },
                Some(who(3))
            ),
            Some(3)
        );
        assert_eq!(
            pick(
                Policy {
                    mode: "force".into(),
                    enemy_id: Some("T5".into()),
                    ..policy()
                },
                None
            ),
            None
        );
        assert_eq!(
            pick(
                Policy {
                    mode: "force".into(),
                    enemy_id: Some("T1".into()),
                    finish: 100,
                    ..policy()
                },
                None
            ),
            Some(1)
        );
        assert_eq!(
            pick(
                Policy {
                    mode: "prefer".into(),
                    enemy_id: Some("T1".into()),
                    finish: 100,
                    ..policy()
                },
                None
            ),
            Some(4)
        );
    }
    #[test]
    fn change_signals_ignore_motion_but_notice_threat_switches() {
        let original = [enemy(1), enemy(2)];
        let mut next = [enemy(2), enemy(1)];
        next[0].range += 2.;
        assert!(!changed(&original, &next));
        next[0].threat = Some(0);
        assert!(changed(&original, &next));
        next[0].threat = None;
        next[1].engaged.push(2);
        assert!(changed(&original, &next));
    }
    #[test]
    fn relative_bearings_use_the_character_not_the_camera() {
        let host = (1., 0., 1.);
        assert_eq!(relative_heading(host, (2., 0., 1.), 0.), 90.);
        assert_eq!(relative_heading(host, (1., 7., 2.), 90.), -90.);
        assert_eq!(relative_heading(host, (1., 0., 0.), 180.), 0.);
    }
    #[test]
    fn damage_belongs_to_a_live_spawn_and_old_attribution_is_not_repeated() {
        let mut a = Health::default();
        let x = Some(who(8).0);
        a.note(who(1), 900, 900, None, 0);
        a.note(who(1), 612, 612, None, 10);
        assert!(a.damage.is_none());
        a.note(who(1), 600, 612, x, 20);
        assert_eq!(a.damage, Some((20, 12, x)));
        a.note(who(1), 580, 612, x, 40);
        assert_eq!(a.damage, Some((40, 20, None)));
        a.note(who(1), 580, 612, x, 5050);
        assert!(a.damage.is_none());
        a.note(who(2), 100, 612, x, 5051);
        assert!(a.damage.is_none());
    }
    #[test]
    fn permission_requires_visibility_at_both_observations() {
        let f: Value = serde_json::from_str(include_str!(
            "../../../tests/fixtures/agent/m2.snapshot.json"
        ))
        .unwrap();
        let frame = &f["frame"];
        let mut input = json!({"tool":"focus","arguments":{"targets":frame["grants"],"request_id":"mark",
            "context":frame["context"],"ttl_ms":3000,
            "policy":{"mode":"force","enemy_id":"T7","protect":0,"assist":0,"finish":0,"spread":0,"hold_ms":0,"chase_m":10}}});
        let a = parse(&input).unwrap();
        let config = Settings {
            port: 9999,
            directory: PathBuf::new(),
            slots: vec![2],
            perception: "shared".into(),
        };
        let mut s = Session {
            control: "ready",
            control_seq: a.context.control_seq,
            ..Default::default()
        };
        s.actors.push(Actor {
            target: a.targets[0].clone(),
            handle: who(2),
            hp: 5,
            pos: None,
        });
        s.history
            .push_back((a.context.clone(), a.targets.clone(), vec![]));
        let now = a.context.sample_ms;
        s.field.visible.push(enemy(7));
        assert_eq!(s.check_new(&a, &config, now), Err("not_found"));
        s.history[0].2.push("T7".into());
        assert_eq!(s.check_new(&a, &config, now), Ok(()));
        s.field.visible.clear();
        assert_eq!(s.check_new(&a, &config, now), Err("not_found"));
        input["arguments"]["policy"]["mode"] = json!("weights");
        assert!(parse(&input).is_none());
        input["arguments"]["policy"]["enemy_id"] = Value::Null;
        assert!(parse(&input).is_none());
        input["arguments"]["policy"]["finish"] = json!(100);
        assert!(parse(&input).is_some());
        input["arguments"]["policy"]["hold_ms"] = json!(5001);
        assert!(parse(&input).is_none());
        input["tool"] = json!("position");
        input["arguments"].as_object_mut().unwrap().remove("policy");
        input["arguments"]["plan"] =
            json!({"mode":"once","forward_m":4,"right_m":3,"near_m":1,"far_m":3,"chase_m":6});
        assert!(parse(&input).is_some());
        input["arguments"]["plan"]["right_m"] = json!(30);
        assert!(parse(&input).is_none());
        input["arguments"]["plan"] =
            json!({"mode":"scout","forward_m":16,"right_m":0,"near_m":2,"far_m":5,"chase_m":15});
        input["arguments"]["ttl_ms"] = json!(8001);
        assert!(parse(&input).is_none());
        input["arguments"]["ttl_ms"] = json!(8000);
        assert!(parse(&input).is_some());
        let mut extra = input.clone();
        extra["arguments"]["targets"] = json!([{"slot":1,"actor_id":"A1"},{"slot":2,"actor_id":"A2"}]);
        assert!(parse(&extra).is_none());
        input["arguments"]["plan"] =
            json!({"mode":"formation","forward_m":30,"right_m":0,"near_m":1,"far_m":2,"chase_m":50});
        assert!(parse(&input).is_some());
        input["arguments"]["targets"] = json!([{"slot":1,"actor_id":"A1"},{"slot":2,"actor_id":"A2"}]);
        assert!(parse(&input).is_none());
        input["arguments"]["plan"]["mode"] = json!("disband");
        input["arguments"]["plan"]["forward_m"] = json!(0);
        assert!(parse(&input).is_none());
    }
}
