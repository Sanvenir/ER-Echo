use std::collections::{HashMap, HashSet};
use std::hash::{BuildHasher, RandomState};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{LazyLock, Mutex};

use eldenring::cs::{
    CSEventFlagMan, CSFeManImp, ChrIns, ChrInsExt, FieldInsHandle, SpEffectParam, WorldChrMan,
};
use eldenring::param::SP_EFFECT_PARAM_ST;
use fromsoftware_shared::FromStatic;

use crate::companion_command::{grounded, living};
use crate::{dist3, world_pos};

#[path = "party_heal.rs"]
mod party_heal;
pub(crate) use party_heal::{healing_player, supporting};

const RETALIATE: i32 = 15513;
const WAKE: i32 = 15502;
// Short NPC animation signal, like the gesture signals. Each actor receives its own pulse.
const CASTER_WAKE: i32 = 15458;
// Unreferenced rows in the supported vanilla and Convergence param tables.
const HOST_HIT_SOURCE: i32 = 20011465;
const HOST_HIT_MARK: i32 = 20011472;
const ENABLED_FLAG: u32 = 6752;
const FRIENDLY_FIRE_FLAG: u32 = 6753;
const HIT_WINDOW: u64 = 8 * 60;
const RETALIATION: u64 = 4 * 60;
const RETALIATION_COOLDOWN: u64 = 8 * 60;
const CAMP_CLEAR_DELAY: u64 = 90;
const ENEMY_RANGE: f32 = 35.0;

static ENABLED: AtomicBool = AtomicBool::new(true);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Reaction {
    Death,
    Boss,
    Camp,
}

impl Reaction {
    fn name(self) -> &'static str {
        match self {
            Self::Death => "death",
            Self::Boss => "boss",
            Self::Camp => "camp",
        }
    }

    fn priority(self) -> u8 {
        match self {
            Self::Death => 3,
            Self::Boss => 2,
            Self::Camp => 1,
        }
    }

    fn delay(self) -> u64 {
        match self {
            Self::Death => 30,
            Self::Boss | Self::Camp => 120,
        }
    }

    fn gesture(self, roll: usize) -> i32 {
        let choices: &[i32] = match self {
            Self::Death => &[22, 90],
            Self::Boss | Self::Camp => &[60, 70, 71],
        };
        choices[roll % choices.len()]
    }
}

#[derive(Default)]
struct Actor {
    hp: i32,
    first_hit: u64,
    hits: u8,
    retaliating_until: u64,
    cooldown_until: u64,
    seen: u64,
}

impl Actor {
    fn observe(&mut self, hp: i32, host_hit: bool, friendly_fire: bool, frame: u64) -> bool {
        let previous_hp = self.hp;
        self.hp = hp;
        self.seen = frame;
        if !friendly_fire || hp <= 0 {
            self.first_hit = 0;
            self.hits = 0;
            self.retaliating_until = 0;
            self.cooldown_until = 0;
            return false;
        }
        if self.first_hit != 0 && frame.saturating_sub(self.first_hit) > HIT_WINDOW {
            self.first_hit = 0;
            self.hits = 0;
        }
        if previous_hp < 0 || hp >= previous_hp || !host_hit || frame < self.cooldown_until {
            return false;
        }
        if self.hits == 0 {
            self.first_hit = frame;
        }
        self.hits = self.hits.saturating_add(1);
        if self.hits < 3 {
            return false;
        }
        self.first_hit = 0;
        self.hits = 0;
        self.retaliating_until = frame + RETALIATION;
        self.cooldown_until = frame + RETALIATION_COOLDOWN;
        true
    }
}

#[derive(Default)]
struct Combat {
    bosses: HashSet<FieldInsHandle>,
    enemies: HashSet<FieldInsHandle>,
    camp_kills: u16,
    clear_since: Option<u64>,
}

impl Combat {
    fn dead(chr: &ChrIns) -> bool {
        unsafe { chr.modules.as_ref().data.as_ptr().as_ref() }.is_some_and(|data| data.hp <= 0)
    }

    fn boss_handles() -> HashSet<FieldInsHandle> {
        unsafe { CSFeManImp::instance() }
            .map(|fe| {
                fe.boss_health_displays
                    .iter()
                    .filter(|entry| entry.fmg_id > 0 && !entry.field_ins_handle.is_empty())
                    .map(|entry| entry.field_ins_handle)
                    .collect()
            })
            .unwrap_or_default()
    }

    fn observe(&mut self, world: &mut WorldChrMan, frame: u64) -> Option<Reaction> {
        // Check the previous live roster even if the HUD already hid its bar.
        let defeated = self
            .bosses
            .iter()
            .any(|handle| world.chr_ins_by_handle(handle).is_some_and(Self::dead));
        self.bosses = Self::boss_handles()
            .into_iter()
            .filter(|handle| {
                world
                    .chr_ins_by_handle(handle)
                    .is_some_and(|chr| !Self::dead(chr))
            })
            .collect();
        if defeated {
            self.enemies.clear();
            self.camp_kills = 0;
            self.clear_since = None;
            return Some(Reaction::Boss);
        }

        let Some(player) = world.main_player.as_ref() else {
            return None;
        };
        let player_team = player.chr_ins.team_type;
        let anchor = world_pos(&player.chr_ins)?;
        let mut nearby = HashSet::new();
        let mut dead = HashSet::new();
        for set in world.chr_sets.iter_mut() {
            let Some(set) = set.as_mut() else { continue };
            for chr in set.characters() {
                if matches!(chr.team_type, 0 | 1 | 8 | 12 | 14 | 15 | 47)
                    || chr.team_type == player_team
                {
                    continue;
                }
                // c0100 is an invisible event actor, including stubs placed around camps.
                if chr.npc_param_id <= 0 || chr.npc_id == 100 {
                    continue;
                }
                let handle = chr.field_ins_handle;
                let is_dead = Self::dead(chr);
                if is_dead && self.enemies.contains(&handle) {
                    dead.insert(handle);
                }
                if !is_dead && world_pos(chr).is_some_and(|pos| dist3(anchor, pos) <= ENEMY_RANGE) {
                    nearby.insert(handle);
                }
            }
        }
        let abandoned = self
            .enemies
            .iter()
            .any(|h| !nearby.contains(h) && !dead.contains(h));
        if abandoned {
            self.camp_kills = 0;
            self.clear_since = None;
        } else {
            self.camp_kills = self.camp_kills.saturating_add(dead.len() as u16);
        }
        self.enemies = nearby;
        if self.camp_kills >= 2 && self.enemies.is_empty() {
            let since = *self.clear_since.get_or_insert(frame);
            if frame.saturating_sub(since) >= CAMP_CLEAR_DELAY {
                self.camp_kills = 0;
                self.clear_since = None;
                return Some(Reaction::Camp);
            }
        } else {
            self.clear_since = None;
        }
        None
    }
}

#[derive(Default)]
struct State {
    actors: HashMap<FieldInsHandle, Actor>,
    combat: Combat,
    player_hp: Option<u32>,
    pending: Option<(Reaction, u64)>,
    reset_pending: bool,
    last_reaction: Option<Reaction>,
    reactions: u32,
    retaliations: u32,
    hit_rows: Option<[SP_EFFECT_PARAM_ST; 2]>,
}

static STATE: LazyLock<Mutex<State>> = LazyLock::new(|| Mutex::new(State::default()));

pub(crate) fn configure(enabled: bool) {
    ENABLED.store(enabled, Ordering::Release);
    log::info!("autonomy: random movement and reactions={enabled}");
}

fn schedule(st: &mut State, reaction: Reaction, frame: u64) {
    if st
        .pending
        .is_some_and(|(old, _)| old.priority() >= reaction.priority())
    {
        return;
    }
    st.pending = Some((reaction, frame + reaction.delay()));
}

fn request_gesture(world: &mut WorldChrMan, st: &mut State, frame: u64) {
    let Some((reaction, at)) = st.pending else {
        return;
    };
    if frame < at || crate::movement::menu_open() {
        return;
    }
    st.pending = None;
    let id = reaction.gesture(RandomState::new().hash_one(frame) as usize);
    match crate::gesture::automatic(world, id, frame) {
        Ok(count) => {
            st.last_reaction = Some(reaction);
            st.reactions += 1;
            log::info!(
                "autonomy: {} reaction -> gesture {id} on {count} companion(s)",
                reaction.name()
            );
        }
        Err(err) => log::info!("autonomy: {} gesture skipped: {err}", reaction.name()),
    }
}

fn configure_hit_signal(saved: &mut Option<[SP_EFFECT_PARAM_ST; 2]>, on: bool) {
    if on == saved.is_some() {
        return;
    }
    let Some(repo) = (unsafe { crate::params::repo() }) else {
        return;
    };
    let source = HOST_HIT_SOURCE as u32;
    let mark = HOST_HIT_MARK as u32;
    if on {
        let (Some(original_source), Some(original_mark), Some(neutral)) = (
            repo.get::<SpEffectParam>(source),
            repo.get::<SpEffectParam>(mark),
            repo.get::<SpEffectParam>(RETALIATE as u32),
        ) else {
            return;
        };
        *saved = Some([original_source.clone(), original_mark.clone()]);
        let mut outgoing = neutral.clone();
        let mut received = outgoing.clone();
        // State 152 is the native on-hit effect used by weapon buffs. Only
        // the host carries it, so another actor's attack can't create this mark.
        outgoing.set_state_info(152);
        outgoing.set_atk_occurrence_sp_effect_id(HOST_HIT_MARK);
        outgoing.set_effect_endurance(1.0);
        received.set_effect_target_self(false);
        received.set_effect_target_enemy(false);
        received.set_effect_target_friend(true);
        received.set_effect_target_friendly_target(true);
        *repo.get_mut::<SpEffectParam>(source).unwrap() = outgoing;
        *repo.get_mut::<SpEffectParam>(mark).unwrap() = received;
    } else if repo.get::<SpEffectParam>(source).is_some()
        && repo.get::<SpEffectParam>(mark).is_some()
    {
        if let Some([source_row, mark_row]) = saved.take() {
            *repo.get_mut::<SpEffectParam>(source).unwrap() = source_row;
            *repo.get_mut::<SpEffectParam>(mark).unwrap() = mark_row;
        }
    }
}

pub(crate) fn retaliating(handle: FieldInsHandle) -> bool {
    STATE
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .actors
        .get(&handle)
        .is_some_and(|actor| crate::frame() < actor.retaliating_until)
}

pub(crate) fn tick() {
    let enabled = ENABLED.load(Ordering::Acquire)
        && crate::companion_command::installed()
        && !crate::SAFE_MODE.load(Ordering::Acquire);
    let transition = crate::world_transition();
    let friendly_fire = crate::friendly_fire_enabled();
    if let Ok(flags) = unsafe { CSEventFlagMan::instance_mut() } {
        let bank = &mut flags.virtual_memory_flag;
        for (id, on) in [
            (ENABLED_FLAG, enabled && !transition),
            (FRIENDLY_FIRE_FLAG, friendly_fire),
        ] {
            if bank.get_flag(id) != on {
                bank.set_flag(id, on);
            }
        }
    }
    if transition {
        party_heal::reset();
        let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
        st.reset_pending = true;
        return;
    }
    let frame = crate::frame();
    let Ok(world) = (unsafe { WorldChrMan::instance_mut() }) else {
        return;
    };
    // Combat weapon changes use the same per-actor pulse as idle replanning.
    if frame % 30 == 0
        && crate::companion_command::installed()
        && !crate::SAFE_MODE.load(Ordering::Acquire)
    {
        let healer = party_heal::pulse(world, frame);
        let profiles = crate::CLONE_PROFILES
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        for chr in world.summon_buddy_chr_set.characters() {
            if living(chr) && grounded(chr) && !crate::agent::controlled(chr.field_ins_handle) {
                if healer == Some(chr.field_ins_handle) {
                    chr.apply_speffect(party_heal::SIGNAL, true);
                    continue;
                }
                if supporting(chr.field_ins_handle) {
                    continue;
                }
                let caster = crate::spirit::companion_slot(world, chr)
                    .map(|slot| crate::roster::slot_for_clone(slot, profiles.len()))
                    .and_then(|index| profiles.get(index as usize))
                    .and_then(|profile| profile.ai)
                    .is_some_and(|ai| ai.preset == crate::ai::AiPreset::Caster);
                chr.apply_speffect(if caster { CASTER_WAKE } else { WAKE }, true);
            }
        }
    }
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let arm_hits =
        enabled && friendly_fire && crate::spirit::player_hp(world).is_some_and(|hp| hp > 0);
    if let Some(player) = world.main_player.as_mut() {
        let chr = &mut player.chr_ins;
        if !arm_hits && st.hit_rows.is_some() {
            chr.remove_speffect(HOST_HIT_SOURCE);
        }
        configure_hit_signal(&mut st.hit_rows, arm_hits);
        if arm_hits
            && st.hit_rows.is_some()
            && (frame % 30 == 0
                || !chr
                    .special_effect
                    .entries()
                    .any(|entry| entry.param_id == HOST_HIT_SOURCE))
        {
            chr.apply_speffect(HOST_HIT_SOURCE, true);
        }
    }
    if !enabled {
        st.reset_pending = true;
        return;
    }
    if st.reset_pending {
        st.actors.clear();
        st.combat = Combat::default();
        st.player_hp = None;
        st.pending = None;
        st.reset_pending = false;
    }
    let Some(player_hp) = crate::spirit::player_hp(world) else {
        return;
    };
    if let Some(previous) = st.player_hp {
        if previous > 0 && player_hp == 0 {
            schedule(&mut st, Reaction::Death, frame);
        } else if previous == 0 && player_hp > 0 {
            st.actors.clear();
            st.combat = Combat::default();
            st.pending = None;
        }
    }
    st.player_hp = Some(player_hp);

    let can_retaliate = friendly_fire
        && player_hp > 0
        && !crate::movement::menu_open()
        && !crate::companion_command::active();
    for chr in world.summon_buddy_chr_set.characters() {
        if !living(chr) || crate::agent::controlled(chr.field_ins_handle) {
            continue;
        }
        let hp = unsafe { chr.modules.as_ref().data.as_ptr().as_ref() }
            .map(|data| data.hp)
            .unwrap_or(-1);
        let marked = st.hit_rows.is_some()
            && chr
                .special_effect
                .entries()
                .any(|entry| entry.param_id == HOST_HIT_MARK);
        if marked {
            chr.remove_speffect(HOST_HIT_MARK);
        }
        let actor = st
            .actors
            .entry(chr.field_ins_handle)
            .or_insert_with(|| Actor {
                hp: -1,
                ..Actor::default()
            });
        if actor.retaliating_until != 0 && frame >= actor.retaliating_until {
            actor.retaliating_until = 0;
            if can_retaliate {
                crate::gesture::end_retaliation(chr, frame);
            }
        }
        if actor.observe(hp, marked, can_retaliate, frame) {
            let signal_ready = unsafe { crate::params::repo() }
                .and_then(|repo| repo.get::<SpEffectParam>(RETALIATE as u32))
                .is_some();
            if signal_ready {
                chr.apply_speffect(RETALIATE, true);
                st.retaliations += 1;
                log::info!(
                    "autonomy: {} retaliates against the host for 4 seconds after 3 hits",
                    chr.field_ins_handle
                );
            } else {
                log::warn!("autonomy: SpEffectParam {RETALIATE} unavailable; retaliation skipped");
            }
        }
    }
    st.actors.retain(|_, actor| actor.seen == frame);

    if player_hp > 0 && frame % 15 == 0 {
        if let Some(reaction) = st.combat.observe(world, frame) {
            schedule(&mut st, reaction, frame);
        }
    }
    request_gesture(world, &mut st, frame);
}

pub(crate) fn test(event: &str) -> Result<String, String> {
    let reaction = match event {
        "death" => Reaction::Death,
        "boss" => Reaction::Boss,
        "camp" => Reaction::Camp,
        _ => return Err("event must be death, boss or camp".into()),
    };
    if !ENABLED.load(Ordering::Acquire)
        || !crate::companion_command::installed()
        || crate::SAFE_MODE.load(Ordering::Acquire)
        || crate::world_transition()
    {
        return Err("companion autonomy unavailable or world loading".into());
    }
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    st.pending = Some((reaction, crate::frame()));
    Ok(format!("autonomy: queued {} reaction", reaction.name()))
}

pub(crate) fn status() -> serde_json::Value {
    let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let frame = crate::frame();
    serde_json::json!({
        "enabled": ENABLED.load(Ordering::Acquire),
        "retaliation_signal": RETALIATE,
        "host_hit_signal_ready": st.hit_rows.is_some(),
        "retaliations": st.retaliations,
        "reactions": st.reactions,
        "last_reaction": st.last_reaction.map(Reaction::name),
        "pending": st.pending.map(|(reaction, at)| serde_json::json!({
            "event": reaction.name(), "in_frames": at.saturating_sub(frame),
        })),
        "bosses": st.combat.bosses.len(),
        "nearby_enemies": st.combat.enemies.len(),
        "camp_kills": st.combat.camp_kills,
        "actors": st.actors.iter().map(|(handle, actor)| serde_json::json!({
            "actor": handle.to_string(), "hits": actor.hits,
            "retaliating": frame < actor.retaliating_until,
            "cooldown_frames": actor.cooldown_until.saturating_sub(frame),
        })).collect::<Vec<_>>(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn actor() -> Actor {
        Actor {
            hp: 100,
            ..Actor::default()
        }
    }

    #[test]
    fn retaliation_requires_three_real_host_hits_inside_the_window() {
        let mut actor = actor();
        assert!(!actor.observe(90, true, true, 10));
        assert!(!actor.observe(85, false, true, 20));
        assert!(!actor.observe(75, true, true, 30));
        assert!(actor.observe(65, true, true, 40));
        assert_eq!(actor.retaliating_until, 40 + RETALIATION);
    }

    #[test]
    fn hostile_hits_disabled_friendly_fire_and_old_hits_do_not_trigger() {
        let mut actor = actor();
        assert!(!actor.observe(90, false, true, 10));
        assert!(!actor.observe(80, true, false, 20));
        assert!(!actor.observe(70, true, true, 30));
        assert!(!actor.observe(60, true, true, HIT_WINDOW + 100));
        assert_eq!(actor.hits, 1);
        assert!(!actor.observe(50, true, true, HIT_WINDOW + 110));
    }

    #[test]
    fn retaliation_has_a_fixed_duration_and_cooldown() {
        let mut actor = actor();
        for (hp, frame) in [(90, 10), (80, 20), (70, 30)] {
            actor.observe(hp, true, true, frame);
        }
        assert!(!actor.observe(60, true, true, 40));
        assert!(!actor.observe(50, true, true, RETALIATION + 40));
        assert!(!actor.observe(40, true, true, RETALIATION + 50));
        assert!(!actor.observe(30, true, true, RETALIATION_COOLDOWN + 40));
        assert!(!actor.observe(25, true, true, RETALIATION_COOLDOWN + 50));
        assert!(actor.observe(20, true, true, RETALIATION_COOLDOWN + 60));
    }

    #[test]
    fn reaction_gestures_cover_requested_funny_and_cheering_actions() {
        assert_eq!(Reaction::Death.gesture(0), 22);
        assert_eq!(Reaction::Death.gesture(1), 90);
        for reaction in [Reaction::Boss, Reaction::Camp] {
            for frame in 0..6 {
                assert!([60, 70, 71].contains(&reaction.gesture(frame)));
            }
        }
    }
}
