use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{LazyLock, Mutex};

use eldenring::cs::{CSEventFlagMan, ChrIns, ChrInsExt, FieldInsHandle, LadderState, WorldChrMan};
use fromsoftware_shared::FromStatic;

use crate::{dist3, spirit, world_pos};

// Paired with ai/096720_logic.lua. Shared mode, per-actor fixed point and stall tracking.
const FORWARD: u32 = 6733;
const RETURN: u32 = 6734;
const SEQUENCE: u32 = 6735;
const WAKE: i32 = 15502;
// Both animation AI signals last 0.1s in 1.17.2 and fire a replan on application.
const WARP: i32 = 15452;
const NATIVE_ACK: u32 = 6736;
const NATIVE_BATTLE: u32 = 6737;
const NATIVE_WARP: u32 = 6738;
const HOME: f32 = 3.5;
const STALL: u64 = 5 * 60;
pub const LOGIC_ID: i32 = 96720;
static INSTALLED: AtomicBool = AtomicBool::new(false);

#[derive(Clone, Copy, Debug, Default, PartialEq)]
enum Order {
    #[default]
    Idle,
    Search,
    Return,
}

type Position = (f32, f32, f32);

struct Progress {
    position: Position,
    since: u64,
}

impl Progress {
    fn stalled(&mut self, pos: Position, frame: u64) -> bool {
        if dist3(pos, self.position) >= 0.8 {
            self.position = pos;
            self.since = frame;
        }
        if frame.saturating_sub(self.since) < STALL {
            return false;
        }
        self.since = frame;
        true
    }
}

#[derive(Default)]
struct State {
    order: Order,
    began: u64,
    seq: bool,
    initialized: bool,
    stalls: HashMap<FieldInsHandle, Progress>,
}
static STATE: LazyLock<Mutex<State>> = LazyLock::new(|| Mutex::new(State::default()));

pub fn configure(enabled: bool) {
    let root = crate::dll_dir().unwrap_or_default();
    let present = ["mod", "command-ai"].iter().any(|package| {
        root.join(package).join("script/096720_logic.luabnd.dcx").is_file()
    });
    INSTALLED.store(enabled && present, Ordering::Release);
    log::info!("gesture: command AI asset present={present}, enabled={enabled}");
}

pub fn installed() -> bool {
    INSTALLED.load(Ordering::Acquire)
}

fn publish(order: Order, seq: bool) -> Result<(), &'static str> {
    let flags = unsafe { CSEventFlagMan::instance_mut() }.map_err(|_| "event flags unavailable")?;
    let bank = &mut flags.virtual_memory_flag;
    bank.set_flag(SEQUENCE, seq);
    bank.set_flag(FORWARD, order == Order::Search);
    bank.set_flag(RETURN, order == Order::Return);
    Ok(())
}

pub fn reset() {
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    if st.initialized || st.order != Order::Idle {
        let _ = publish(Order::Idle, false);
        *st = State::default();
    }
}

pub(super) fn living(chr: &ChrIns) -> bool {
    spirit::is_clone(chr)
        && unsafe { chr.modules.as_ref().data.as_ptr().as_ref() }.is_some_and(|data| data.hp > 0)
}

pub(super) fn grounded(chr: &ChrIns) -> bool {
    let modules = chr.modules.as_ref();
    unsafe {
        modules
            .physics
            .as_ptr()
            .as_ref()
            .is_some_and(|p| p.is_touching_ground && !p.is_falling)
            && modules
                .ladder
                .as_ptr()
                .as_ref()
                .is_some_and(|l| l.state == LadderState::None)
    }
}

fn stop_attack(chr: &mut ChrIns) {
    let Some(request) = (unsafe { chr.modules.as_ref().action_request.as_ptr().as_mut() }) else {
        return;
    };
    request.npc_action_id = -1;
    // Drop only combat inputs. Keep locomotion, dodge and ladder controls available.
    for input in [
        &mut request.action_requests,
        &mut request.new_action_presses,
        &mut request.queued_action_inputs,
        &mut request.cancel_ready_actions,
    ] {
        input.set_r1(false);
        input.set_r2(false);
        input.set_l1(false);
        input.set_l2(false);
        input.set_magic_r(false);
        input.set_magic_l(false);
        input.set_magic_r2(false);
        input.set_magic_l2(false);
    }
}

pub fn issue(world: &mut WorldChrMan, recall: bool, frame: u64) -> Result<usize, &'static str> {
    if !installed() || crate::SAFE_MODE.load(Ordering::Acquire) {
        return Err("command AI is disabled or its logic binder is missing");
    }
    if !world
        .summon_buddy_chr_set
        .characters()
        .any(|chr| living(chr))
    {
        return Err("no living companion in the field");
    }
    let order = if recall { Order::Return } else { Order::Search };
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let flags = unsafe { CSEventFlagMan::instance_mut() }.map_err(|_| "event flags unavailable")?;
    for id in [NATIVE_ACK, NATIVE_BATTLE, NATIVE_WARP] {
        flags.virtual_memory_flag.set_flag(id, false);
    }
    let seq = !st.seq;
    publish(order, seq)?;
    *st = State {
        order,
        began: frame,
        seq,
        initialized: true,
        ..State::default()
    };
    let mut count = 0;
    for chr in world
        .summon_buddy_chr_set
        .characters()
        .filter(|chr| living(chr))
    {
        if recall {
            stop_attack(chr);
        }
        chr.apply_speffect(WAKE, true);
        count += 1;
    }
    log::info!("gesture: command {order:?} issued to {count} at frame {frame}");
    Ok(count)
}

pub(super) fn active() -> bool {
    STATE.lock().unwrap_or_else(|e| e.into_inner()).order != Order::Idle
}

pub fn tick(world: &mut WorldChrMan, frame: u64) {
    if !installed() {
        return;
    }
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    // Clear flags restored from a save before the first command after loading.
    if !st.initialized {
        st.initialized = publish(Order::Idle, false).is_ok();
    }
    if st.order == Order::Idle {
        return;
    }
    let Some(player) = world.main_player.as_ref() else {
        return;
    };
    let Some(anchor) = world_pos(&player.chr_ins) else {
        return;
    };
    let can_warp = grounded(&player.chr_ins) && !crate::movement::menu_open();
    let mut count = 0;
    let mut all_home = true;
    for chr in world
        .summon_buddy_chr_set
        .characters()
        .filter(|chr| living(chr))
    {
        count += 1;
        if st.order != Order::Return {
            continue;
        }
        stop_attack(chr);
        let id = chr.field_ins_handle;
        let Some(pos) = world_pos(chr) else {
            all_home = false;
            st.stalls.remove(&id);
            continue;
        };
        let home = dist3(pos, anchor) <= HOME;
        all_home &= home;
        if home || !can_warp || !grounded(chr) {
            st.stalls.remove(&id);
            continue;
        }
        let progress = st.stalls.entry(id).or_insert(Progress {
            position: pos,
            since: frame,
        });
        if progress.stalled(pos, frame) {
            chr.apply_speffect(WARP, true);
            log::info!("gesture: {id} stalled returning; requested individual native warp");
        }
    }
    let elapsed = frame.saturating_sub(st.began);
    if count == 0
        || (st.order == Order::Search && elapsed >= 20 * 60)
        || (st.order == Order::Return && all_home && elapsed >= 60)
    {
        if publish(Order::Idle, false).is_ok() {
            st.order = Order::Idle;
            st.stalls.clear();
            log::info!(
                "gesture: command finished after {elapsed} frames, {count} living companion(s)"
            );
        }
    }
}

pub fn status() -> serde_json::Value {
    let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let flags = unsafe { CSEventFlagMan::instance() }.ok();
    let seen = |id| flags.map(|f| f.virtual_memory_flag.get_flag(id));
    serde_json::json!({
        "mode": format!("{:?}", st.order),
        "installed": installed(),
        "native_ack": seen(NATIVE_ACK),
        "native_battle_goal": seen(NATIVE_BATTLE),
        "native_warp_goal": seen(NATIVE_WARP),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn detours_count_as_progress_and_warp_retries_are_spaced() {
        let mut p = Progress {
            position: (0., 0., 0.),
            since: 0,
        };
        assert!(!p.stalled((0., 0., 2.), STALL));
        assert!(!p.stalled((0.1, 0., 2.), STALL * 2 - 1));
        assert!(p.stalled((0., 0., 2.), STALL * 2));
        assert!(!p.stalled((0., 0., 2.), STALL * 2 + 1));
    }
}
