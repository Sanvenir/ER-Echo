use std::sync::{atomic::Ordering, Mutex};
use std::time::{Duration, Instant};

use eldenring::cs::{FieldInsHandle, SummonBuddyGroup, WorldChrMan};
use fromsoftware_shared::FromStatic;

use crate::{companion_command, roster, spirit};

// HP reaches zero before c0000 switches from the previous action to ExecDeath.
// Wait for the last animation frame, including longer status deaths. If the
// engine leaves a stale group with no usable clip, don't block recovery forever.
fn death_finished(elapsed: Duration, clip: Option<(i32, f32, f32)>) -> bool {
    match clip {
        Some((17000..=17199, time, length))
            if length.is_finite() && length > 0.0 && time.is_finite() =>
        {
            // Short falling clips can transition into a second death clip.
            (elapsed >= Duration::from_secs(3) && time + 1.0 / 30.0 >= length)
                || elapsed >= Duration::from_secs(30)
        }
        _ => elapsed >= Duration::from_secs(7),
    }
}

#[derive(Clone, Copy)]
struct SpawnHealth {
    hp: i32,
    until: u64,
    initialized: bool,
}

impl SpawnHealth {
    fn apply(&mut self, current: i32, maximum: i32) -> i32 {
        if current <= 0 || maximum <= 0 {
            return current;
        }
        // Before equipment loads the temporary body can have a smaller pool.
        // Restore once the target fits, then only prevent spawn-time refills.
        if !self.initialized && maximum >= self.hp {
            self.initialized = true;
            return self.hp;
        }
        current.min(self.hp)
    }
}

#[derive(Clone, Copy, Default)]
struct Member {
    living: Option<FieldInsHandle>,
    died: Option<Instant>,
    rescue_hp: Option<i32>,
    spawn_cap: Option<SpawnHealth>,
    attempted: Option<Instant>,
}

impl Member {
    fn pending(&self) -> bool {
        self.died.is_some() || self.rescue_hp.is_some()
    }

    fn ready(&self, now: Instant, immediate: bool) -> bool {
        (self.rescue_hp.is_some() || self.died
            .is_some_and(|death| immediate || now.duration_since(death) >= Duration::from_secs(60)))
            && self
                .attempted
                .is_none_or(|last| now.duration_since(last) >= Duration::from_secs(5))
    }
}

// The native summon request replaces the owner's group list. Hold the existing
// records for that update, then return them to the same owner and manager.
struct Survivor {
    group: SummonBuddyGroup,
    actor: FieldInsHandle,
}

// Moved under STATE's mutex. The engine pointer is only compared to registered
// characters on the game's frame callback, never dereferenced from the record.
unsafe impl Send for Survivor {}

#[derive(Default)]
struct State {
    members: [Member; roster::MAX_SLOTS],
    restore_chain: bool,
    survivors: Vec<Survivor>,
    manager: usize,
    requested_at: u64,
}

static STATE: Mutex<State> = Mutex::new(State {
    members: [Member {
        living: None,
        died: None,
        rescue_hp: None,
        spawn_cap: None,
        attempted: None,
    }; roster::MAX_SLOTS],
    restore_chain: false,
    survivors: Vec::new(),
    manager: 0,
    requested_at: 0,
});

pub(super) fn pending() -> bool {
    STATE
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .members
        .iter()
        .any(Member::pending)
}

pub(super) fn recovering_slots() -> [bool; roster::MAX_SLOTS] {
    STATE
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .members
        .map(|member| member.pending())
}

pub(super) fn rescue_pending() -> bool {
    STATE.lock().unwrap_or_else(|e| e.into_inner())
        .members.iter().any(|member| member.rescue_hp.is_some())
}

pub(super) fn held_slot(actor: FieldInsHandle) -> Option<usize> {
    let state = STATE.lock().ok()?;
    if state.survivors.is_empty() {
        return None;
    }
    state
        .members
        .iter()
        .position(|member| member.living == Some(actor))
}

impl State {
    fn hold_survivors(&mut self, world: &mut WorldChrMan, rows: &[u32]) -> bool {
        let Some(manager) = spirit::manager(world) else {
            return false;
        };
        self.manager = manager as *const _ as usize;
        let Some(groups) = manager.groups.find(&0) else {
            return true;
        };
        let mut actors = Vec::with_capacity(groups.len());
        for group in groups.iter() {
            let Some(chr) = world
                .summon_buddy_chr_set
                .characters()
                .find(|chr| std::ptr::eq(group.chr_ins.as_ptr(), *chr))
            else {
                return false;
            };
            if !rows.contains(&(group.buddy_param_id as u32)) || !companion_command::living(chr) {
                return false;
            }
            actors.push(chr.field_ins_handle);
        }
        let groups = spirit::manager_mut(world)
            .unwrap()
            .groups
            .find_mut(&0)
            .unwrap();
        for actor in actors {
            self.survivors.push(Survivor {
                actor,
                group: groups.pop_front().unwrap(),
            });
        }
        true
    }

    fn return_survivors(&mut self, world: &mut WorldChrMan) {
        self.survivors.retain(|saved| {
            world.summon_buddy_chr_set.characters().any(|chr| {
                saved.actor == chr.field_ins_handle
                    && std::ptr::eq(saved.group.chr_ins.as_ptr(), chr)
            })
        });
        if self.survivors.is_empty() {
            return;
        }
        let Some(manager) = spirit::manager_mut(world) else {
            return;
        };
        if manager as *mut _ as usize != self.manager {
            self.survivors.clear();
            return;
        }
        if manager.groups.find(&0).is_none() {
            manager
                .groups
                .insert(0, eldenring::DLList::new_in(manager.groups.allocator));
        }
        if let Some(groups) = manager.groups.find_mut(&0) {
            for survivor in self.survivors.drain(..) {
                if !groups.iter().any(|g| g.chr_ins == survivor.group.chr_ins) {
                    groups.push_back(survivor.group);
                }
            }
        }
    }
}

pub(super) fn tick(frame: u64) {
    let candidate = companion_command::rescue_candidate(frame);
    let mut state = STATE.lock().unwrap_or_else(|e| e.into_inner());
    if crate::world_busy() {
        state.members = Default::default();
        return;
    }
    let Ok(world) = (unsafe { WorldChrMan::instance_mut() }) else {
        return;
    };
    let Some((count, immediate)) = roster::recovery_settings() else {
        return;
    };
    let Ok(rows) = crate::BUDDY_ROWS.lock() else {
        return;
    };
    let count = count.min(rows.len()).min(state.members.len());
    let trigger = crate::SUMMON_SP.load(Ordering::Relaxed);
    let Some(manager) = spirit::manager(world) else {
        return;
    };
    let request_idle = manager.request_summon_speffect_id < 0;
    if state.restore_chain {
        let same_manager = manager as *const _ as usize == state.manager;
        if same_manager && !request_idle && frame.saturating_sub(state.requested_at) < 120 {
            return;
        }
        if same_manager && !request_idle {
            if let Some(mgr) = spirit::manager_mut(world) {
                if mgr.request_summon_speffect_id == trigger {
                    mgr.request_summon_speffect_id = -1
                }
            }
        }
        state.return_survivors(world);
        unsafe { spirit::sync_trigger_chain(world, trigger, &rows, count.max(1)) };
        state.restore_chain = !state.survivors.is_empty();
        if state.restore_chain {
            return;
        }
    }
    if crate::SAFE_MODE.load(Ordering::Acquire)
        || crate::DISMISS_AT.load(Ordering::Acquire) != 0
        || crate::RESUMMON_AT.load(Ordering::Acquire) != 0
    {
        state.members = Default::default();
        return;
    }
    state.members[count..].fill(Member::default());
    let now = Instant::now();
    let Some(manager) = spirit::manager(world) else {
        return;
    };
    let mut occupied = [false; roster::MAX_SLOTS];
    let mut bodies = Vec::new();
    let mut rescue = None;
    for group in manager.groups.iter().flat_map(|pair| pair.second.iter()) {
        let Some(slot) = rows[..count]
            .iter()
            .position(|&r| r == group.buddy_param_id as u32)
        else {
            continue;
        };
        occupied[slot] = true;
        let Some(chr) = world
            .summon_buddy_chr_set
            .characters()
            .find(|chr| std::ptr::eq(group.chr_ins.as_ptr(), *chr))
        else {
            continue;
        };
        if !spirit::is_clone(chr) {
            continue;
        }
        let member = &mut state.members[slot];
        if member.rescue_hp.is_some() && member.living == Some(chr.field_ins_handle) {
            // Wait for the retiring group to leave the manager. Its fade
            // must not start a death timer or cancel the replacement.
            continue;
        }
        if companion_command::living(chr) {
            // The native mimic initializes its pools again after registration.
            // Limit HP only for this new handle during the first second.
            let mut cap = member.spawn_cap.filter(|cap| {
                member.living == Some(chr.field_ins_handle) && frame < cap.until
            });
            if let Some(hp) = member.rescue_hp {
                cap = Some(SpawnHealth { hp, until: frame + 60, initialized: false });
                log::info!("follow: restored slot={} actor={} hp={hp}", slot + 1, chr.field_ins_handle);
            }
            if let Some(health) = &mut cap {
                if let Some(data) = unsafe { chr.modules.as_ref().data.as_ptr().as_mut() } {
                    data.hp = health.apply(data.hp, data.max_hp);
                }
            }
            *member = Member {
                living: Some(chr.field_ins_handle),
                spawn_cap: cap,
                ..Member::default()
            };
            if candidate == member.living && companion_command::grounded(chr)
                && !chr.debug_flags.disabled_movement() && !chr.debug_flags.character_disabled()
                && !(group.disappear_requested && group.disappear_delay_sec <= 0.0)
            {
                if let Some(data) = unsafe { chr.modules.as_ref().data.as_ptr().as_ref() } {
                    rescue = Some((slot, group.chr_ins, data.hp));
                }
            }
        } else if member.living == Some(chr.field_ins_handle)
            && unsafe { chr.modules.as_ref().data.as_ptr().as_ref() }.is_some_and(|d| d.hp <= 0)
        {
            let died = *member.died.get_or_insert_with(|| {
                log::info!("death recovery: frame={frame} slot={} defeated", slot + 1);
                now
            });
            let clip = crate::gesture::current_animation(chr)
                .map(|anim| (anim.anim_id, anim.play_time, anim.anim_length));
            if death_finished(now.duration_since(died), clip)
                && (!group.disappear_requested || group.disappear_delay_sec != 0.0)
            {
                bodies.push(chr.field_ins_handle);
            }
        }
    }
    if !bodies.is_empty() {
        spirit::dismiss_defeated_groups(world, &rows, &bodies);
    }
    if !request_idle
        || !world
            .main_player
            .as_ref()
            .is_some_and(|p| companion_command::grounded(&p.chr_ins))
    {
        return;
    }
    // Serialize replacements. Never dismiss a second stranded actor while
    // waiting for the first one to appear, or replace the rest of the squad.
    if let Some((slot, ptr, hp)) = rescue {
        if !state.members.iter().any(|m| m.rescue_hp.is_some())
            && !crate::movement::menu_open() && !crate::clone_profiles().is_empty()
        {
            if let Some(group) = spirit::manager_mut(world)
                .and_then(|mgr| mgr.groups.find_mut(&0))
                .and_then(|groups| groups.iter_mut().find(|g| g.chr_ins == ptr))
            {
                state.members[slot].rescue_hp = Some(hp);
                spirit::request_group_dismissal(group, "follow_recovery");
                log::info!("follow: replacing stalled slot={} hp={hp}", slot + 1);
                return;
            }
        }
    }
    if let Some(slot) = (0..count).find(|&i| !occupied[i] && state.members[i].ready(now, immediate))
    {
        let reason = if state.members[slot].rescue_hp.is_some() { "follow" } else { "death" };
        state.members[slot].attempted = Some(now);
        if unsafe { spirit::sync_trigger_chain(world, trigger, &rows[slot..=slot], 1) } {
            if !state.hold_survivors(world, &rows) {
                unsafe { spirit::sync_trigger_chain(world, trigger, &rows, count) };
                return;
            }
            state.restore_chain = true;
            state.requested_at = frame;
            // Spawn setup reads BUDDY_ROWS again. Finish bookkeeping and release
            // both guards before calling back into the shared summon path.
            drop(rows);
            drop(state);
            match crate::submit_summon(world, &crate::clone_profiles()) {
                Ok(()) => log::info!("{reason} recovery: frame={frame} requested slot={}", slot + 1),
                Err(err) => log::warn!("{reason} recovery: request failed: {err}"),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wait_for_native_death_including_transitions_and_long_clips() {
        let done = |seconds, clip| death_finished(Duration::from_secs(seconds), Some(clip));
        assert!(!done(0, (80600, 4.0, 4.0)));
        assert!(!done(2, (17080, 1.66, 1.67)));
        assert!(!done(5, (17002, 5.0, 6.67)));
        assert!(done(6, (17002, 6.65, 6.67)));
        assert!(!done(8, (17160, 8.0, 10.0)));
        assert!(done(30, (17002, 1.0, 6.67)));
        assert!(death_finished(Duration::from_secs(7), None));
    }

    #[test]
    fn rescue_waits_for_equipped_pool_and_does_not_undo_damage() {
        let mut cap = SpawnHealth { hp: 663, until: 60, initialized: false };
        assert_eq!(cap.apply(522, 522), 522);
        assert_eq!(cap.apply(522, 870), 663);
        assert_eq!(cap.apply(870, 870), 663);
        assert_eq!(cap.apply(410, 870), 410);
        assert_eq!(cap.apply(0, 870), 0);
    }

    #[test]
    fn rescue_does_not_wait_for_death_or_bypass_retry_delay() {
        let now = Instant::now();
        let mut member = Member { rescue_hp: Some(65), ..Member::default() };
        assert!(member.pending());
        assert!(member.ready(now, false));
        member.attempted = Some(now);
        assert!(!member.ready(now, true));
        assert!(member.ready(now + Duration::from_secs(5), false));
    }

    #[test]
    fn cooldown_counts_from_defeat_including_playback() {
        let start = Instant::now();
        let member = Member { died: Some(start), ..Member::default() };
        assert!(member.ready(start + Duration::from_secs(7), true));
        assert!(!member.ready(start + Duration::from_secs(59), false));
        assert!(member.ready(start + Duration::from_secs(60), false));
    }
}
