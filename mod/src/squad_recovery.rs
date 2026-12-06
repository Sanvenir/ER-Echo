use std::sync::atomic::Ordering;
use std::sync::Mutex;

use eldenring::cs::{FieldInsHandle, WorldChrMan};
use fromsoftware_shared::FromStatic;

use crate::{companion_command, roster, spirit};

const RESUMMON_DELAY: u64 = 90;
const CLEAR_DEADLINE: u64 = 5 * 60;

struct Member {
    actor: FieldInsHandle,
    defeated: bool,
}

#[derive(Default)]
struct State {
    members: Vec<Member>,
    wipe_at: Option<u64>,
}

impl State {
    fn observe(&mut self, world: &WorldChrMan, expected: usize) -> bool {
        if self.members.len() != expected {
            let Ok(rows) = crate::BUDDY_ROWS.lock() else {
                return false;
            };
            let Some(manager) = spirit::manager(world) else {
                return false;
            };
            self.members = world
                .summon_buddy_chr_set
                .characters()
                .filter(|chr| companion_command::living(chr))
                .filter(|chr| {
                    manager
                        .groups
                        .iter()
                        .flat_map(|pair| pair.second.iter())
                        .any(|group| {
                            rows.contains(&(group.buddy_param_id as u32))
                                && std::ptr::eq(group.chr_ins.as_ptr(), *chr)
                        })
                })
                .map(|chr| Member {
                    actor: chr.field_ins_handle,
                    defeated: false,
                })
                .collect();
            return false;
        }

        for chr in world
            .summon_buddy_chr_set
            .characters()
            .filter(|chr| spirit::is_clone(chr))
        {
            let Some(data) = (unsafe { chr.modules.as_ref().data.as_ptr().as_ref() }) else {
                continue;
            };
            if let Some(member) = self
                .members
                .iter_mut()
                .find(|m| m.actor == chr.field_ins_handle)
            {
                member.defeated = data.hp <= 0;
            } else if data.hp > 0 {
                self.members.clear();
                return false;
            }
        }
        self.members.iter().all(|member| member.defeated)
    }
}

static STATE: Mutex<State> = Mutex::new(State {
    members: Vec::new(),
    wipe_at: None,
});

pub(super) fn tick(frame: u64) {
    let mut state = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let Some(expected) = roster::wipe_recovery_count().filter(|&count| count > 0) else {
        *state = State::default();
        return;
    };
    if crate::SAFE_MODE.load(Ordering::Acquire)
        || crate::world_busy()
        || crate::DISMISS_AT.load(Ordering::Acquire) != 0
        || crate::RESUMMON_AT.load(Ordering::Acquire) != 0
    {
        *state = State::default();
        return;
    }
    let Ok(world) = (unsafe { WorldChrMan::instance_mut() }) else {
        return;
    };
    if let Some(wipe) = state.wipe_at {
        if state.members.len() != expected {
            *state = State::default();
            return;
        }
        if frame.saturating_sub(wipe) >= CLEAR_DEADLINE {
            log::warn!("squad recovery: frame={frame} cancelled (no clear, grounded spawn window)");
            *state = State::default();
            return;
        }
        let (present, defeated) = spirit::summon_party_counts(world);
        if present > 0 {
            *state = State::default();
            return;
        }
        if defeated > 0
            || frame.saturating_sub(wipe) < RESUMMON_DELAY
            || crate::SUMMON_AT.load(Ordering::Acquire) != 0
            || !world
                .main_player
                .as_ref()
                .is_some_and(|p| companion_command::grounded(&p.chr_ins))
        {
            return;
        }
        *state = State::default();
        match crate::summon_force() {
            Ok(()) => log::info!("squad recovery: frame={frame} summoned after confirmed wipe"),
            Err(err) => log::warn!("squad recovery: frame={frame} summon failed: {err}"),
        }
    } else if state.observe(world, expected) {
        let defeated: Vec<_> = state.members.iter().map(|member| member.actor).collect();
        if let Ok(rows) = crate::BUDDY_ROWS.lock() {
            spirit::dismiss_wiped_groups(world, &rows, &defeated);
        }
        state.wipe_at = Some(frame);
        log::info!("squad recovery: frame={frame} confirmed all {expected} members defeated");
    }
}
