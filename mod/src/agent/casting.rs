//! Finite, actor-local casts. Game AI owns selection, hand changes and input.
//! A rule evaluates on the game thread, even while the role host is thinking.
use super::*;
use crate::companion_command::focus_target as native;
use eldenring::cs::{
    CSBulletManager, CSEventFlagMan, ChrInsExt, SoloParamRepository, SpEffectParam,
};
use std::sync::atomic::AtomicBool;

// Neutral 0.1-second rows, matching the 13720 recall pulse in both editions.
// The four actor bits and enemy selector are on the recipient, not the party.
const SIGNAL: i32 = 13712;
const ENEMY: i32 = 13717;
const ACK: u32 = 6810;
const PLAYER_LEASH: f32 = 35.;
const HEAL_DISTANCE: f32 = 2.5;
static PLAYER_COVERED: AtomicBool = AtomicBool::new(false);

pub(crate) fn covers_player() -> bool {
    PLAYER_COVERED.load(Ordering::Relaxed)
}
pub(super) fn publish(session: &Session) {
    let protected = session.tasks.values().any(|t| {
        t.cast.as_ref().is_some_and(|c| {
            c.spell.aim == "player" && (c.rule.is_none() || c.triggered || c.reserved)
        })
    });
    PLAYER_COVERED.store(protected, Ordering::Relaxed);
}

pub(super) fn available() -> bool {
    position::available()
        && unsafe { SoloParamRepository::instance() }.is_ok_and(|repo| {
            (SIGNAL..=ENEMY).all(|id| repo.get::<SpEffectParam>(id as u32).is_some())
        })
}

#[derive(Debug, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    spell_id: i32,
    aim: String,
    pub(super) enemy_id: Option<String>,
}
impl Request {
    pub(super) fn rescue(&self) -> bool {
        self.aim == "rescue"
    }

    pub(super) fn valid(&self) -> bool {
        self.spell_id > 0
            && match self.aim.as_str() {
                "player" | "rescue" | "self" => self.enemy_id.is_none(),
                "enemy" => self.enemy_id.as_deref().is_some_and(valid_id),
                _ => false,
            }
    }
}

#[derive(Debug, Deserialize, Clone)]
#[serde(deny_unknown_fields)]
pub(super) struct Rule {
    pub(super) standing: Option<bool>,
    hp_pct: u8,
    spell_id: i32,
    cooldown_ms: u64,
}
impl Rule {
    pub(super) fn view(&self) -> Value {
        json!({"spell_id":self.spell_id, "hp_pct":self.hp_pct, "cooldown_ms":self.cooldown_ms})
    }
    pub(super) fn valid(&self) -> bool {
        (10..=90).contains(&self.hp_pct)
            && self.spell_id > 0
            && (1000..=30000).contains(&self.cooldown_ms)
    }
    fn low(&self, hp: i32, max: i32) -> bool {
        hp > 0 && max > 0 && i64::from(hp) * 100 <= i64::from(max) * i64::from(self.hp_pct)
    }
}

fn ack(slot: usize, clear: bool) -> Result<bool, &'static str> {
    let flags = unsafe { CSEventFlagMan::instance_mut() }.map_err(|_| "unavailable")?;
    let id = ACK + slot as u32 - 1;
    let bank = &mut flags.virtual_memory_flag;
    let value = bank.get_flag(id);
    if clear && value {
        bank.set_flag(id, false);
    }
    Ok(value)
}
fn packet(id: i32, memory: usize) -> Option<u32> {
    if !(0..16384).contains(&id) || memory >= 12 {
        return None;
    }
    let body = ((id as u32) << 4) | memory as u32;
    Some(body | ((1 + body % 7) << 18))
}
fn pulse(
    chr: &mut ChrIns,
    slot: usize,
    spell: Option<spells::Spell>,
    enemy: bool,
) -> Result<(), &'static str> {
    let bits = match spell {
        Some(s) => packet(s.id, s.slot),
        None => packet(0, 0), // Lua follows the live host, without sending spell input.
    }
    .ok_or("unsupported")?;
    let routing = (slot - 1) | ((enemy as usize) << 4);
    for i in 0..5 {
        let id = SIGNAL + 1 + i;
        let want = (routing & (1 << i)) != 0;
        if effect(chr, id) {
            chr.remove_speffect(id);
        }
        if want {
            chr.apply_speffect(id, true);
        }
        if effect(chr, id) != want {
            return Err("unavailable");
        }
    }
    position::send(chr, bits, SIGNAL)
        .then_some(())
        .ok_or("unavailable")
}

fn effect(chr: &ChrIns, id: i32) -> bool {
    chr.special_effect.entries().any(|e| e.param_id == id)
}
fn buff(chr: &ChrIns, id: i32) -> bool {
    match id {
        6050 => effect(chr, 1605000),
        6600 => effect(chr, 1660000),
        _ => false,
    }
}
fn bullets(owner: Handle, spell: i32) -> Vec<Handle> {
    let Ok(manager) = (unsafe { CSBulletManager::instance() }) else {
        return vec![];
    };
    manager
        .bullets()
        .filter(|b| b.targeting_owner.owner_chr_handle == owner)
        // Only this spell's projectile. An unrelated attack or a passive
        // effect by the same actor must not certify a cast.
        .filter(|b| {
            let expected = 10_000_000 + spell * 100;
            [
                b.wait_state.base.param.param_id,
                b.fly_state.base.param.param_id,
                b.exp_state.base.param.param_id,
            ]
            .iter()
            .any(|&id| id == expected || (spell == 6900 && id == 10_690_050))
        })
        .map(|b| b.field_ins_handle)
        .collect()
}

fn enemy<'w>(
    world: &'w WorldChrMan,
    field: &battle::Field,
    target: Spawn,
) -> Result<&'w ChrIns, &'static str> {
    if !field.observed(target) || !native::valid(world, target.0) {
        return Err("target_lost");
    }
    world
        .chr_ins_by_handle(&target.0)
        .filter(|e| spawn(e) == target && senses::loaded(e))
        .ok_or("target_lost")
}

fn gap(chr: &ChrIns, other: &ChrIns) -> Result<f32, &'static str> {
    distance(pos(chr), pos(other)).ok_or("unavailable")
}

// Give the host a little room to move while the cast winds up. If a crowded
// formation prevents getting closer, the spell's own radius is still valid.
#[derive(Default)]
struct Approach {
    best: Option<f32>,
    progress: u64,
}
impl Approach {
    fn needed(&mut self, distance: f32, range: f32, now: u64) -> Result<bool, &'static str> {
        if distance > PLAYER_LEASH {
            return Err("out_of_range");
        }
        if self.best.is_none_or(|best| distance + 0.25 < best) {
            self.best = Some(distance);
            self.progress = now;
        }
        let stalled = now.saturating_sub(self.progress);
        if distance <= range && (distance <= HEAL_DISTANCE || stalled >= 900) {
            self.best = None;
            return Ok(false);
        }
        if stalled >= 3500 {
            return Err("no_progress");
        }
        Ok(true)
    }
}

// Compare the actual recipients of an area prayer without treating another
// character's HP gain as proof that the requested target was healed.
struct HealTrace {
    player: i32,
    caster: i32,
    allies: Vec<(usize, Spawn, i32)>,
}
impl HealTrace {
    fn ally(world: &WorldChrMan, who: Spawn, slot: usize) -> Option<&ChrIns> {
        let ally = world.chr_ins_by_handle(&who.0)?;
        (spawn(ally) == who
            && spirit::is_clone(ally)
            && spirit::companion_slot(world, ally)? + 1 == slot)
            .then_some(ally)
    }

    fn capture(
        world: &WorldChrMan,
        chr: &ChrIns,
        actors: &[Actor],
        player: i32,
        caster: i32,
    ) -> Self {
        // Use only the session's slot list and revalidate each live spawn on
        // both sides of the cast. Never log names, handles or spawn addresses.
        let allies = actors
            .iter()
            .filter_map(|actor| {
                if actor.handle.0 == chr.field_ins_handle {
                    return None;
                }
                let slot = actor.target.slot;
                let ally = Self::ally(world, actor.handle, slot)?;
                if gap(chr, ally).ok()? > 8.0 {
                    return None;
                }
                Some((slot, actor.handle, vitals(ally)?.0))
            })
            .collect();
        Self {
            player,
            caster,
            allies,
        }
    }

    fn report(
        &self,
        world: &WorldChrMan,
        slot: usize,
        aim: &str,
        player: i32,
        caster: i32,
        result: &str,
    ) {
        let changes: Vec<_> = self
            .allies
            .iter()
            .filter_map(|&(slot, who, before)| {
                let ally = Self::ally(world, who, slot)?;
                Some(format!("{slot}:{before}->{}", vitals(ally)?.0))
            })
            .collect();
        log::info!(
            "agent heal: slot={slot} aim={aim} result={result} player_hp={}->{player} caster_hp={}->{caster} allies=[{}]",
            self.player, self.caster, changes.join(",")
        );
    }
}

// A shared low-health episode must not race a second rule on another member.
#[derive(Default)]
pub(super) struct Rescue {
    owner: Option<Spawn>,
    until: u64,
}
impl Rescue {
    pub(super) fn refresh(&mut self, tasks: &HashMap<usize, Task>, now: u64) {
        if self.owner.is_some_and(|who| {
            !tasks
                .values()
                .any(|t| t.handle == who && t.cast.as_ref().is_some_and(|o| o.triggered))
        }) {
            self.owner = None;
        }
        if now >= self.until {
            self.until = 0;
        }
    }
    fn finish(&mut self, until: u64) {
        self.owner = None;
        self.until = until;
    }
    fn claim(&mut self, who: Spawn, now: u64) -> bool {
        if self.owner == Some(who) {
            return true;
        }
        if self.owner.is_some() || now < self.until {
            return false;
        }
        self.owner = Some(who);
        true
    }
}

pub(super) struct Order {
    slot: usize,
    spell: Request,
    rule: Option<Rule>,
    target: Option<Spawn>,
    triggered: bool,
    cooldown: u64,
    reserved: bool,
    bound: bool,
    since: u64,
    next: u64,
    approach: Approach,
    heal_trace: Option<HealTrace>,
    sent: bool,
    input: Option<u64>,
    hit_points: i32,
    fp: i32,
    buff_before: bool,
    bullets: Vec<Handle>,
    launched: bool,
    started: bool,
    last_clip: i32,
    hit_source: Option<Handle>,
}

impl Order {
    pub(super) fn waiting_rule(&self) -> bool {
        self.rule.is_some() && !self.reserved && self.input.is_none()
    }

    pub(super) fn casting(&self) -> bool {
        self.input.is_some()
    }
    pub(super) fn prepare(
        a: &Args,
        slot: usize,
        world: &WorldChrMan,
        chr: &ChrIns,
        field: &battle::Field,
        now: u64,
    ) -> Result<Self, &'static str> {
        if !available() {
            return Err("unavailable");
        }
        let rule = a.rule.clone();
        let mut spell = match &rule {
            Some(r) => Request {
                spell_id: r.spell_id,
                aim: "player".into(),
                enemy_id: None,
            },
            None => a.spell.clone().ok_or("unsupported")?,
        };
        // The session owns the cease-fire that accompanies a withdrawal.
        // Actual spell validation and evidence always target the host.
        if spell.rescue() {
            spell.aim = "player".into();
        }
        let target = spell
            .enemy_id
            .as_ref()
            .map(|id| field.instance(id).ok_or("target_lost"))
            .transpose()?;
        match spells::check(chr, spell.spell_id, &spell.aim) {
            Ok(s) => {
                if rule.is_none() {
                    let range = match target {
                        Some(id) => gap(chr, enemy(world, field, id)?)?,
                        None if spell.aim == "player" => gap(
                            chr,
                            &world.main_player.as_ref().ok_or("unavailable")?.chr_ins,
                        )?,
                        None => 0.,
                    };
                    let limit = if spell.aim == "player" {
                        PLAYER_LEASH
                    } else {
                        s.range_m
                    };
                    if range > limit {
                        return Err("out_of_range");
                    }
                }
            }
            Err("no_fp") if rule.is_some() => (),
            Err(e) => return Err(e),
        }
        Ok(Self {
            slot,
            spell,
            rule,
            target,
            triggered: false,
            cooldown: 0,
            reserved: false,
            bound: false,
            since: now,
            next: 0,
            approach: Approach::default(),
            heal_trace: None,
            sent: false,
            input: None,
            hit_points: 0,
            fp: 0,
            buff_before: false,
            bullets: vec![],
            launched: false,
            started: false,
            last_clip: -1,
            hit_source: None,
        })
    }

    pub(super) fn stop(&mut self, chr: &mut ChrIns, frame: u64) {
        if self.reserved {
            let _ = ack(self.slot, true);
            gesture::agent_stop(chr, None, frame);
            self.reserved = false;
        }
        if self.bound {
            if !companion_command::player_focus() {
                native::assign(chr, None);
            }
            self.bound = false;
        }
    }
    fn reset(&mut self, chr: &mut ChrIns, frame: u64, now: u64) {
        self.stop(chr, frame);
        self.input = None;
        self.sent = false;
        self.started = false;
        self.launched = false;
        self.approach = Approach::default();
        self.heal_trace = None;
        self.since = now;
        self.next = now;
    }

    pub(super) fn tick(
        &mut self,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        field: &battle::Field,
        frame: u64,
        now: u64,
        rescue: &mut Rescue,
        actors: &[Actor],
    ) -> Option<Status> {
        let status = match self.update(world, chr, field, frame, now, rescue, actors) {
            Ok(status) => status,
            Err(code) => {
                if let Some(trace) = self.heal_trace.take() {
                    if let (Some((hp, ..)), Some((caster, ..))) = (
                        world
                            .main_player
                            .as_ref()
                            .and_then(|host| vitals(&host.chr_ins)),
                        vitals(chr),
                    ) {
                        trace.report(world, self.slot, &self.spell.aim, hp, caster, code);
                    }
                }
                ("failed", code)
            }
        };
        Some(status)
    }

    fn update(
        &mut self,
        world: &WorldChrMan,
        chr: &mut ChrIns,
        field: &battle::Field,
        frame: u64,
        now: u64,
        rescue: &mut Rescue,
        actors: &[Actor],
    ) -> Result<Status, &'static str> {
        let host = &world.main_player.as_ref().ok_or("unavailable")?.chr_ins;
        let (hp, max, ..) = vitals(host).ok_or("unavailable")?;
        let in_menu = crate::movement::menu_open();
        if self.rule.is_some() && self.input.is_none() {
            let low = self.rule.as_ref().unwrap().low(hp, max);
            if !low {
                self.triggered = false;
                if self.reserved {
                    self.reset(chr, frame, now);
                }
                return Ok((
                    "running",
                    if now < self.cooldown {
                        "cooldown"
                    } else {
                        "armed"
                    },
                ));
            }
            if !self.triggered {
                if now < self.cooldown {
                    return Ok(("running", "cooldown"));
                }
                if in_menu
                    || !companion_command::grounded(chr)
                    || crate::autonomy::supporting(chr.field_ins_handle)
                    || crate::autonomy::retaliating(chr.field_ins_handle)
                    || crate::loot::actor_busy(chr.field_ins_handle)
                    || gesture::actor_busy(chr.field_ins_handle)
                    || crate::autonomy::healing_player()
                {
                    return Ok(("running", "armed"));
                }
                // A dry caster must not reserve the rescue or block a
                // teammate's ordinary prayer. Recheck after FP recovery.
                if now < self.next {
                    return Ok(("running", "waiting_fp"));
                }
                match spells::check(chr, self.spell.spell_id, "player") {
                    Err("no_fp") => {
                        self.next = now + 200;
                        return Ok(("running", "waiting_fp"));
                    }
                    other => {
                        other?;
                    }
                }
                if !rescue.claim(spawn(chr), now) {
                    return Ok(("running", "cooldown"));
                }
                self.triggered = true;
                self.reset(chr, frame, now);
            }
        }
        if in_menu || !companion_command::grounded(chr) {
            return Err("interrupted");
        }
        if !self.reserved {
            ack(self.slot, true)?;
            gesture::reserve_position(chr, SIGNAL, frame)?;
            self.reserved = true;
        }
        gesture::keep_position(chr, SIGNAL, frame, false)?;
        let id = self.spell.spell_id;
        let owner = chr.field_ins_handle;
        let target = self
            .target
            .map(|who| enemy(world, field, who))
            .transpose()?;
        let is_player = self.spell.aim == "player";
        let distance = if is_player {
            gap(chr, host)?
        } else if let Some(t) = target {
            gap(chr, t)?
        } else {
            0.
        };
        if self.input.is_none() && self.sent && ack(self.slot, false)? {
            self.input = Some(now);
            log::info!("agent cast: slot={} spell={id} input", self.slot);
        }
        let actor_hp = vitals(chr).ok_or("unavailable")?;
        if let Some(at) = self.input {
            let elapsed = now.saturating_sub(at);
            let clip = gesture::clip(chr).map_or(-1, |c| c.0);
            if self.last_clip != clip {
                log::info!(
                    "agent cast: slot={} spell={id} clip={clip} fp={} elapsed={elapsed}",
                    self.slot,
                    actor_hp.2
                );
                self.last_clip = clip;
            }
            if !self.launched && bullets(owner, id).iter().any(|b| !self.bullets.contains(b)) {
                self.launched = true;
                log::info!("agent cast: slot={} spell={id} projectile", self.slot);
            }
            let spent = actor_hp.2 < self.fp;
            self.started |= spent || self.launched;
            let heal = if is_player { hp } else { actor_hp.0 };
            let effect_seen = if let Some(t) = target {
                self.launched
                    && vitals(t).is_some_and(|v| v.0 < self.hit_points)
                    && (senses::attacker(t) == Some(owner) && self.hit_source != Some(owner))
            } else if matches!(id, 6050 | 6600) {
                self.started && !self.buff_before && buff(chr, id)
            } else {
                let gained = heal > self.hit_points;
                self.hit_points = heal;
                self.started && gained && distance <= 3.5
            };
            if effect_seen {
                if let Some(trace) = self.heal_trace.take() {
                    trace.report(
                        world,
                        self.slot,
                        &self.spell.aim,
                        hp,
                        actor_hp.0,
                        "effect_observed",
                    );
                }
                log::info!(
                    "agent cast: slot={} spell={id} observed hp={heal} fp={} elapsed={elapsed}",
                    self.slot,
                    actor_hp.2
                );
                if let Some(rule) = &self.rule {
                    self.cooldown = now + rule.cooldown_ms;
                    // An observed heal can leave a badly hurt player below
                    // the threshold. Re-evaluate only after the shared delay.
                    rescue.finish(self.cooldown);
                    self.triggered = false;
                    self.reset(chr, frame, now);
                    return Ok(("running", "healed"));
                }
                return Ok(("completed", "effect_observed"));
            }
            if let Some(t) = target {
                if !self.launched && native::current_enemy(chr) != Some(t.field_ins_handle) {
                    return Err("target_lost");
                }
            }
            // An acknowledged prayer cannot be steered. Even if the host
            // moves away, finish observing it instead of issuing new input.
            if elapsed > 4200 {
                if !self.started {
                    return Err("interrupted");
                }
                if let Some(trace) = self.heal_trace.take() {
                    trace.report(
                        world,
                        self.slot,
                        &self.spell.aim,
                        hp,
                        actor_hp.0,
                        "effect_unknown",
                    );
                }
                return Ok(("completed", "effect_unknown"));
            }
            return Ok(("running", "casting"));
        }
        if now < self.next {
            return Ok((
                "running",
                if self.rule.is_some() && self.approach.best.is_some() {
                    "returning"
                } else {
                    "preparing"
                },
            ));
        }
        let spell = match spells::check(chr, id, &self.spell.aim) {
            Err("no_fp") if self.rule.is_some() => {
                self.reset(chr, frame, now);
                self.triggered = false;
                rescue.owner = None;
                self.next = now + 200;
                return Ok(("running", "waiting_fp"));
            }
            other => other?,
        };
        if is_player && (!self.sent || distance > spell.range_m || self.approach.best.is_some()) {
            let returning = self.approach.best.is_some();
            if self.approach.needed(distance, spell.range_m, now)? {
                if !returning {
                    log::info!(
                        "agent heal: slot={} approach distance={distance:.1}m",
                        self.slot
                    );
                }
                pulse(chr, self.slot, None, false)?;
                self.next = now + 550;
                return Ok((
                    "running",
                    if self.rule.is_some() {
                        "returning"
                    } else {
                        "preparing"
                    },
                ));
            }
            if returning {
                self.since = now;
                log::info!(
                    "agent heal: slot={} in_range distance={distance:.1}m",
                    self.slot
                );
            }
        }
        if distance > spell.range_m {
            return Err("out_of_range");
        }
        if now.saturating_sub(self.since) > 5200 {
            return Err("busy");
        }
        if let Some(t) = target {
            if !self.bound || native::current_enemy(chr) != Some(t.field_ins_handle) {
                if !native::assign(chr, Some(t)) {
                    return Err("unavailable");
                }
                self.bound = true;
                self.next = now + 110;
                return Ok(("running", "preparing"));
            }
        }
        self.hit_points = if let Some(t) = target {
            vitals(t).ok_or("target_lost")?.0
        } else if is_player {
            hp
        } else {
            actor_hp.0
        };
        self.hit_source = target.and_then(senses::attacker);
        if spell.kind == "heal" {
            self.heal_trace = Some(HealTrace::capture(world, chr, actors, hp, actor_hp.0));
        }
        self.fp = actor_hp.2;
        self.buff_before = buff(chr, id);
        self.bullets = bullets(owner, id);
        if !self.sent {
            log::info!(
                "agent cast: slot={} spell={id} memory={} fp={} cost={} distance={distance:.1} aim={}",
                self.slot,
                spell.slot,
                self.fp,
                spell.fp_cost,
                self.spell.aim
            );
        }
        pulse(chr, self.slot, Some(spell), target.is_some())?;
        self.sent = true;
        self.next = now + 600;
        Ok(("running", "preparing"))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use eldenring::cs::{BlockId, FieldInsSelector};
    fn actor(i: usize) -> Spawn {
        Spawn(
            Handle {
                block_id: BlockId(1),
                selector: FieldInsSelector(i as u32),
            },
            i,
        )
    }
    #[test]
    fn same_low_hp_event_only_has_one_local_healer() {
        let mut group = Rescue::default();
        assert!(group.claim(actor(1), 10));
        assert!(!group.claim(actor(2), 11));
        group.finish(1200);
        group.refresh(&HashMap::new(), 1100);
        assert!(!group.claim(actor(2), 1150));
        group.refresh(&HashMap::new(), 1200);
        assert!(group.claim(actor(2), 1200));
    }
    #[test]
    fn withdrawal_heal_must_not_target_an_enemy() {
        let mut spell = Request {
            spell_id: 6421,
            aim: "rescue".into(),
            enemy_id: None,
        };
        assert!(spell.valid() && spell.rescue());
        spell.enemy_id = Some("E1".into());
        assert!(!spell.valid());
    }
    #[test]
    fn direct_heal_approaches_after_recall_and_tracks_player() {
        let mut path = Approach::default();
        assert_eq!(path.needed(35.1, 3., 0), Err("out_of_range"));
        assert_eq!(path.needed(35., 3., 0), Ok(true));
        assert_eq!(path.needed(3.4, 3., 3050), Ok(true));
        assert_eq!(path.needed(2.5, 3., 3600), Ok(false));
        assert_eq!(path.needed(5., 3., 4200), Ok(true));
        assert_eq!(path.needed(2.9, 3., 4800), Ok(true));
        assert_eq!(path.needed(2.9, 3., 5800), Ok(false));
        assert_eq!(path.needed(3.4, 3., 6300), Ok(true));
        assert_eq!(path.needed(3.4, 3., 9900), Err("no_progress"));
    }
    #[test]
    fn rescue_can_repeat_only_after_shared_cooldown() {
        let mut group = Rescue::default();
        assert!(group.claim(actor(2), 1000));
        group.finish(6100);
        assert!(!group.claim(actor(2), 6099));
        assert!(!group.claim(actor(1), 6099));
        assert!(group.claim(actor(2), 6100));
        assert!(!group.claim(actor(1), 6100));
    }
    #[test]
    fn exact_threshold_and_live_only() {
        let rule = Rule {
            standing: None,
            spell_id: 6422,
            hp_pct: 60,
            cooldown_ms: 5000,
        };
        assert!(rule.low(3, 5));
        assert!(!rule.low(0, 5));
        assert!(!rule.low(4, 5));
        assert!(rule.valid());
    }
    #[test]
    fn memory_packet_has_independent_check_and_no_truncation() {
        for id in [0, 4000, 6050, 6422, 6900] {
            for memory in 0..12 {
                let word = packet(id, memory).unwrap();
                assert_eq!((word >> 4) & 16383, id as u32);
                assert_eq!(word & 15, memory as u32);
                assert_eq!(word >> 18, 1 + ((word & 262143) % 7));
            }
        }
        assert!(packet(16384, 0).is_none());
        assert!(packet(4000, 12).is_none());
    }
}
