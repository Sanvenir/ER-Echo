use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{LazyLock, Mutex};

use eldenring::cs::{CSEventFlagMan, ChrIns, ChrInsExt, FieldInsHandle, LadderState, WorldChrMan};
use fromsoftware_shared::FromStatic;

use crate::{dist3, spirit, world_pos};

#[path = "recall_trace.rs"]
mod recall_trace;
use recall_trace::RecallTrace;
#[path = "focus_target.rs"]
mod focus_target;
use focus_target::Focus;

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
const NATIVE_SEARCH_GOAL: u32 = 6802;
const NATIVE_SEARCH_PAST_END: u32 = 6803;
const NATIVE_PATH_REJECTED: u32 = 6804;
const NATIVE_NO_FORWARD_POINT: u32 = 6805;
const FOCUS: u32 = 6806;
const HOME: f32 = 3.5;
const STALL: u64 = 5 * 60;
pub const LOGIC_ID: i32 = 96720;
static INSTALLED: AtomicBool = AtomicBool::new(false);

#[derive(Clone, Copy, Debug, Default, PartialEq)]
enum Order {
    #[default]
    Idle,
    Search,
    Attack,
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
    recall: Option<RecallTrace>,
    focus: Option<Focus>,
    logged_path_rejection: bool,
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
    for (flag, expected) in [
        (SEQUENCE, seq), (FORWARD, order == Order::Search),
        (RETURN, order == Order::Return), (FOCUS, order == Order::Attack),
    ] {
        if bank.get_flag(flag) != expected {
            bank.set_flag(flag, expected);
        }
    }
    Ok(())
}

pub fn reset(world: &WorldChrMan, frame: u64) {
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(trace) = st.recall.take() {
        trace.close(frame, "command_reset");
    }
    if st.initialized || st.order != Order::Idle {
        let _ = publish(Order::Idle, false);
        if let Some(focus) = st.focus.take() {
            focus.release(world);
        }
        *st = State::default();
    }
}

pub(super) fn world_transition(frame: u64) {
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(trace) = st.recall.take() {
        trace.close(frame, "world_transition");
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

pub fn issue(
    world: &mut WorldChrMan,
    recall: bool,
    frame: u64,
    source: &str,
) -> Result<usize, &'static str> {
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
    let target = world.main_player.as_ref()
        .filter(|p| !recall && p.chr_ins.is_locked_on)
        .map(|p| p.locked_on_enemy)
        .filter(|h| focus_target::valid(world, *h));
    let order = if recall { Order::Return } else if target.is_some() { Order::Attack } else { Order::Search };
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let flags = unsafe { CSEventFlagMan::instance_mut() }.map_err(|_| "event flags unavailable")?;
    for id in [NATIVE_ACK, NATIVE_BATTLE, NATIVE_WARP, NATIVE_SEARCH_GOAL, NATIVE_SEARCH_PAST_END,
               NATIVE_PATH_REJECTED, NATIVE_NO_FORWARD_POINT] {
        flags.virtual_memory_flag.set_flag(id, false);
    }
    let seq = !st.seq;
    if let Some(old) = st.focus.take() {
        old.release(world);
    }
    let mut focus = target.map(Focus::new);
    if focus.as_mut().is_some_and(|f| !f.bind(world)) {
        focus.take().unwrap().release(world);
        publish(Order::Idle, seq)?;
        st.order = Order::Idle;
        return Err("could not bind the locked enemy to the companion AI");
    }
    publish(order, seq)?;
    let mut trace = st.recall.take();
    if recall {
        if let Some(old) = trace.take() {
            old.close(frame, "next_recall");
        }
        trace = Some(RecallTrace::start(world, frame, source, st.order));
    } else if let Some(trace) = &mut trace {
        trace.finish(frame, if target.is_some() { "superseded_by_attack" } else { "superseded_by_search" });
    }
    *st = State {
        order,
        began: frame,
        seq,
        initialized: true,
        recall: trace,
        focus,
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
    if let Some(target) = target {
        log::info!("gesture: focus frame={frame} source={source} target={target} recipients={count}");
    } else if !recall {
        if let Some(player) = world.main_player.as_ref() {
            let axis = player.chr_ins.chr_ctrl.as_ref().physics_model_matrix.2;
            log::info!("gesture: search frame={frame} source={source} origin={:?} player_forward_xz=({:.3},{:.3})",
                world_pos(&player.chr_ins), -axis.0, -axis.2);
        }
    }
    Ok(count)
}

pub(super) fn active() -> bool {
    STATE.lock().unwrap_or_else(|e| e.into_inner()).order != Order::Idle
}

// Only Lua knows whether this actor is actively regrouping. Send a hint
// for stationary actors, never a group warp or a change of squad order.
fn check_follow_progress(
    world: &mut WorldChrMan,
    frame: u64,
    stalls: &mut HashMap<FieldInsHandle, Progress>,
) {
    // Sample between loot scans so the shared signal cannot start a pickup.
    if frame % crate::loot::SCAN_INTERVAL != 5 {
        return;
    }
    let signal_free = unsafe { CSEventFlagMan::instance() }
        .is_ok_and(|f| !f.virtual_memory_flag.get_flag(crate::loot::ACTIVE));
    let anchor = world.main_player.as_ref()
        .filter(|p| signal_free && grounded(&p.chr_ins) && !crate::movement::menu_open())
        .filter(|_| spirit::player_hp(world).is_some_and(|hp| hp > 0))
        .and_then(|p| world_pos(&p.chr_ins));
    let Some(anchor) = anchor else {
        stalls.clear();
        return;
    };
    stalls.retain(|id, _| {
        world.summon_buddy_chr_set.characters().any(|c| c.field_ins_handle == *id)
    });
    let mut sent = false;
    for chr in world.summon_buddy_chr_set.characters() {
        let id = chr.field_ins_handle;
        let Some(pos) = world_pos(chr)
            .filter(|&p| living(chr) && grounded(chr) && dist3(p, anchor) > 7.0)
        else {
            stalls.remove(&id);
            continue;
        };
        let progress = stalls.entry(id).or_insert(Progress { position: pos, since: frame });
        if !sent && progress.stalled(pos, frame) {
            chr.apply_speffect(WARP, true);
            sent = true;
            log::info!("follow: {id} stationary at {:.1} m, checking regroup goal", dist3(pos, anchor));
        }
    }
}

pub fn tick(world: &mut WorldChrMan, frame: u64) {
    if !installed() {
        return;
    }
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    // A load can restore the previous squad's flags after the first idle publish.
    // Reconcile before the Lua wake pulse, including while no order is active.
    if !st.initialized || frame % 15 == 0 {
        st.initialized = publish(st.order, st.order != Order::Idle && st.seq).is_ok();
    }
    if let Some(trace) = &mut st.recall {
        if !trace.tick(world, frame) {
            st.recall = None;
        }
    }
    if st.order == Order::Idle {
        check_follow_progress(world, frame, &mut st.stalls);
        return;
    }
    if let Some(focus) = &mut st.focus {
        if !focus_target::valid(world, focus.target) || (frame % 15 == 0 && !focus.bind(world)) {
            log::info!("gesture: focus finished frame={frame} target={}", focus.target);
            if publish(Order::Idle, false).is_ok() {
                st.focus.take().unwrap().release(world);
                st.order = Order::Idle;
                for chr in world.summon_buddy_chr_set.characters().filter(|c| living(c)) {
                    chr.apply_speffect(WAKE, true);
                }
            }
            return;
        }
    }
    if st.order == Order::Search && !st.logged_path_rejection {
        if let Ok(flags) = unsafe { CSEventFlagMan::instance() } {
            let bank = &flags.virtual_memory_flag;
            if bank.get_flag(NATIVE_PATH_REJECTED) {
                st.logged_path_rejection = true;
                log::info!("gesture: search frame={} forward path rejected; checking nearer points; any_goal={} any_without_point={}",
                    st.began, bank.get_flag(NATIVE_SEARCH_GOAL), bank.get_flag(NATIVE_NO_FORWARD_POINT));
            }
        }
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
        let distance = dist3(pos, anchor);
        let home = distance <= HOME;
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
            if let Some(trace) = &st.recall {
                trace.warp_request(frame, id, distance);
            }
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
            if let Some(focus) = st.focus.take() {
                focus.release(world);
            }
            if st.order == Order::Return {
                if let Some(trace) = &mut st.recall {
                    trace.finish(frame, if count == 0 { "no_living_companions" } else { "arrived" });
                }
            }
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
        "attack_target": st.focus.as_ref().map(|f| f.target.to_string()),
        "native_attack_target_matches": st.focus.as_ref().map(|f| f.confirmed),
        "installed": installed(),
        "native_ack": seen(NATIVE_ACK),
        "native_battle_goal": seen(NATIVE_BATTLE),
        "native_warp_goal": seen(NATIVE_WARP),
        "native_search_goal": seen(NATIVE_SEARCH_GOAL),
        "native_search_past_end": seen(NATIVE_SEARCH_PAST_END),
        "native_search_path_rejected": seen(NATIVE_PATH_REJECTED),
        "native_search_no_forward_point": seen(NATIVE_NO_FORWARD_POINT),
        "search_angle": (st.order == Order::Search).then_some(0),
        "recall_watch": st.recall.as_ref().map(RecallTrace::status),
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
