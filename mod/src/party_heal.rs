//! Pick one live companion to cast a memorized area heal. Lua owns all actions.
use std::sync::{LazyLock, Mutex};

use eldenring::cs::{
    CSEventFlagMan, ChrIns, EquipParamWeapon, FieldInsHandle, Magic, PlayerIns, WorldChrMan,
};
use fromsoftware_shared::FromStatic;

use crate::companion_command::{self, grounded, living};
use crate::{dist3, world_pos};

// 15459 has the same short, neutral animation signal as 15458 in both editions.
// Only this actor receives it. 096720_logic reads the slot and movement vector.
pub(super) const SIGNAL: i32 = 15459;
const CAST: u32 = 6754;
const MEMORY: u32 = 6755;
const ARMED: u32 = 6759;
const ANGLE: u32 = 6793;
const STEPS: u32 = 6800;

type Position = (f32, f32, f32);

#[derive(Default)]
struct State {
    pending: Option<(FieldInsHandle, i32)>,
    casting: Option<(FieldInsHandle, u64)>,
    pending_host: bool,
    casting_host: bool,
    attempts: u8,
    next: u64,
    regen_until: u64,
}

static STATE: LazyLock<Mutex<State>> = LazyLock::new(|| Mutex::new(State::default()));

// A movement goal for loot or an unrelated combat pulse can interrupt the
// prayer before its effect appears. Reserve just this actor until release.
pub(crate) fn supporting(actor: FieldInsHandle) -> bool {
    let state = STATE.lock().unwrap_or_else(|e| e.into_inner());
    state.pending.is_some_and(|(id, _)| id == actor)
        || state
            .casting
            .is_some_and(|(id, until)| id == actor && crate::frame() < until)
}

pub(crate) fn healing_player() -> bool {
    let state = STATE.lock().unwrap_or_else(|e| e.into_inner());
    (state.pending_host && state.pending.is_some())
        || (state.casting_host
            && state
                .casting
                .is_some_and(|(_, until)| crate::frame() < until))
}

pub(super) fn reset() {
    *STATE.lock().unwrap_or_else(|e| e.into_inner()) = State::default();
}

fn need(hp: i32, max: i32) -> Option<f32> {
    if hp <= 0 || max <= 0 {
        return None;
    }
    let ratio = hp as f32 / max as f32;
    (ratio <= 0.60).then_some(ratio)
}

fn prayer_rank(id: i32, regen: bool) -> Option<i32> {
    match id {
        6421..=6424 => Some(id),
        6430 | 6431 | 2006670 if regen => Some(1),
        _ => None,
    }
}

fn prayer(chr: &ChrIns, regen: bool) -> Option<(usize, i32)> {
    let player = <&PlayerIns>::try_from(chr).ok()?;
    let pgd = unsafe { player.player_game_data.as_ref() };
    let fp = unsafe { chr.modules.as_ref().data.as_ptr().as_ref()? }.fp;
    let repo = unsafe { crate::params::repo()? };
    let magic = unsafe { crate::ai::snapshot(pgd) };
    let (_, slot, id) = magic
        .slots
        .iter()
        .enumerate()
        .filter_map(|(slot, spell)| {
            let rank = prayer_rank(spell.id, regen)?;
            let row = repo.get::<Magic>(spell.id as u32)?;
            (fp >= i32::from(row.mp()) && crate::ai::meets_requirements(pgd, row))
                .then_some((rank, slot, spell.id))
        })
        .max_by_key(|s| s.0)?;
    // Reinforcement levels share the base row. Lua also checks the exact item.
    player.chr_asm.as_ref().equipment_param_ids[..6]
        .iter()
        .any(|&item| {
            item > 0
                && repo
                    .get::<EquipParamWeapon>((item / 100 * 100) as u32)
                    .is_some_and(|row| row.enable_miracle())
        })
        .then_some((slot, id))
}

struct Patient {
    actor: FieldInsHandle,
    pos: Position,
    ratio: f32,
}

fn patient(chr: &ChrIns) -> Option<Patient> {
    let data = unsafe { chr.modules.as_ref().data.as_ptr().as_ref()? };
    Some(Patient {
        actor: chr.field_ins_handle,
        ratio: need(data.hp, data.max_hp)?,
        pos: world_pos(chr)?,
    })
}

fn steps(distance: f32) -> Option<u32> {
    if !(0.0..=12.0).contains(&distance) {
        return None;
    }
    if distance <= 3.5 {
        return Some(0);
    }
    Some(((distance / 3.0).floor() as u32).min(3))
}

pub(super) fn pulse(world: &mut WorldChrMan, frame: u64) -> Option<FieldInsHandle> {
    let mut state = STATE.lock().unwrap_or_else(|e| e.into_inner());
    if state.pending.is_some_and(|(id, _)| crate::agent::controlled(id)) {
        state.pending = None;
        state.attempts = 0;
    }
    if state.casting.is_some_and(|(id, _)| crate::agent::controlled(id)) {
        state.casting = None;
    }
    let flags = unsafe { CSEventFlagMan::instance_mut() }.ok()?;
    let bank = &mut flags.virtual_memory_flag;
    if bank.get_flag(ARMED) {
        bank.set_flag(ARMED, false);
    }
    if bank.get_flag(CAST) {
        bank.set_flag(CAST, false);
        if let Some((actor, id)) = state.pending.take() {
            log::info!("party heal: {actor} requested prayer {id}");
            state.casting = Some((actor, frame + 3 * 60));
            state.casting_host = state.pending_host;
            state.next = frame + 8 * 60;
            if prayer_rank(id, true) == Some(1) {
                state.regen_until = frame + 30 * 60;
            }
            state.attempts = 0;
        }
    }
    if frame < state.next
        || companion_command::active()
        || crate::movement::menu_open()
        || !crate::spirit::player_hp(world).is_some_and(|hp| hp > 0)
    {
        state.pending = None;
        state.attempts = 0;
        return None;
    }
    let mut patients = Vec::with_capacity(4);
    let host = &world.main_player.as_ref()?.chr_ins;
    let host_id = host.field_ins_handle;
    if !crate::agent::covers_player() {
        patients.extend(patient(host));
    }
    for chr in world.summon_buddy_chr_set.characters() {
        if living(chr) {
            patients.extend(patient(chr));
        }
    }
    // Stable order breaks equal-HP ties in the host's favor, then by distance.
    let mut best = None;
    let mut key = (f32::INFINITY, usize::MAX, f32::INFINITY);
    if !patients.is_empty() {
        for chr in world.summon_buddy_chr_set.characters() {
            let actor = chr.field_ins_handle;
            if !living(chr)
                || crate::agent::controlled(actor)
                || !grounded(chr)
                || crate::gesture::actor_busy(actor)
                || super::retaliating(actor)
            {
                continue;
            }
            let Some(origin) = world_pos(chr) else {
                continue;
            };
            let Some((slot, id)) = prayer(chr, frame >= state.regen_until) else {
                continue;
            };
            for (index, target) in patients.iter().enumerate() {
                if target.actor == actor {
                    continue;
                }
                let distance = dist3(origin, target.pos);
                let Some(step) = steps(distance) else {
                    continue;
                };
                let priority = (target.ratio, index, distance);
                if priority >= key {
                    continue;
                }
                key = priority;
                let dx = target.pos.0 - origin.0;
                let dz = target.pos.2 - origin.2;
                let axis = chr.chr_ctrl.as_ref().physics_model_matrix.2;
                let angle = (axis.0 * dz - axis.2 * dx).atan2(-axis.0 * dx - axis.2 * dz);
                // The host is directly addressable by Lua. Reserve 127 for
                // native tracking, including routes around intervening props.
                let heading = if target.actor == host_id {
                    127
                } else {
                    ((angle.to_degrees() + 180.0) * 127.0 / 360.0).round() as u32 % 127
                };
                best = Some((actor, id, slot, heading, step));
            }
        }
    }
    let Some((actor, id, slot, heading, step)) = best else {
        state.pending = None;
        state.attempts = 0;
        return None;
    };
    // Bound pursuit if the target keeps running or the route is obstructed.
    if state.pending != Some((actor, id)) {
        state.attempts = 0;
    }
    if state.attempts >= 12 {
        state.next = frame + 5 * 60;
        state.pending = None;
        return None;
    }
    state.pending = Some((actor, id));
    state.pending_host = heading == 127;
    state.attempts += 1;
    for (first, width, value) in [
        (MEMORY, 4, slot as u32),
        (ANGLE, 7, heading),
        (STEPS, 2, step),
    ] {
        for bit in 0..width {
            bank.set_flag(first + bit, value & (1 << bit) != 0);
        }
    }
    bank.set_flag(ARMED, true);
    Some(actor)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn living_and_injured_only() {
        assert_eq!(need(60, 100), Some(0.6));
        for hp in [0, -1, 61, 100] {
            assert_eq!(need(hp, 100), None);
        }
        assert_eq!(need(1, 0), None);
    }

    #[test]
    fn group_prayers_only() {
        for id in [6420, 6780, 2006400, 4000] {
            assert_eq!(prayer_rank(id, true), None);
        }
        assert!(prayer_rank(6421, false) > prayer_rank(6431, true));
        assert!(prayer_rank(6424, true) > prayer_rank(6421, true));
        assert_eq!(prayer_rank(6431, false), None);
    }

    #[test]
    fn approach_before_casting() {
        assert_eq!(steps(3.5), Some(0));
        assert_eq!(steps(3.6), Some(1));
        assert_eq!(steps(12.0), Some(3));
        assert_eq!(steps(12.1), None);
        assert_eq!(steps(f32::NAN), None);
    }
}
