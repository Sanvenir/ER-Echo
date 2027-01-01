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
pub(crate) mod focus_target;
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
const EXTRA_SPACE_1: u32 = 6718;
const EXTRA_SPACE_2: u32 = 6719;
const HOME: f32 = 3.5;
const STALL: u64 = 5 * 60;
// Outside both the combat leash and normal follow range. Give native warp
// two full attempts before asking the summon manager to replace this actor.
const REMOTE: f32 = 45.0;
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

// Native steering leaves the outer ring of a full party 4–5 m from the host.
// Reserve room for that ring while staying inside the 7 m follow threshold.
fn extra_space(living_count: usize) -> u8 {
    match living_count {
        0..=3 => 0,
        4..=6 => 1,
        _ => 2,
    }
}

fn home_distance(living_count: usize) -> f32 {
    HOME + f32::from(extra_space(living_count))
}

pub(crate) fn arrived(distance: f32, height_delta: f32, living_count: usize) -> bool {
    // More floor space should not accept a companion on another storey.
    distance <= home_distance(living_count) && height_delta.abs() <= HOME
}

struct Progress {
    position: Position,
    since: u64,
    remote_since: Option<u64>,
}

impl Progress {
    fn new(position: Position, since: u64) -> Self {
        Self { position, since, remote_since: None }
    }

    fn stalled(&mut self, pos: Position, frame: u64, distance: f32) -> bool {
        if dist3(pos, self.position) >= 0.8 {
            *self = Self::new(pos, frame);
        }
        if distance > REMOTE {
            self.remote_since.get_or_insert(frame);
        } else {
            self.remote_since = None;
        }
        if frame.saturating_sub(self.since) < STALL {
            return false;
        }
        self.since = frame;
        true
    }

    fn rescue_due(&self, frame: u64) -> bool {
        self.since == frame && self.remote_since.is_some_and(|t| frame.saturating_sub(t) >= 3 * STALL)
    }
}

#[derive(Default)]
struct State {
    order: Order,
    living_count: usize,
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

fn publish(order: Order, seq: bool, living_count: usize) -> Result<(), &'static str> {
    let flags = unsafe { CSEventFlagMan::instance_mut() }.map_err(|_| "event flags unavailable")?;
    let bank = &mut flags.virtual_memory_flag;
    let space = extra_space(living_count);
    for (flag, expected) in [
        (SEQUENCE, seq), (FORWARD, order == Order::Search),
        (RETURN, order == Order::Return), (FOCUS, order == Order::Attack),
        (EXTRA_SPACE_1, space >= 1), (EXTRA_SPACE_2, space >= 2),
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
        let _ = publish(Order::Idle, false, 0);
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

pub(super) fn stop_attack(chr: &mut ChrIns) {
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
    let count = world
        .summon_buddy_chr_set
        .characters()
        .filter(|chr| living(chr))
        .count();
    if count == 0 {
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
        publish(Order::Idle, seq, count)?;
        st.order = Order::Idle;
        return Err("could not bind the locked enemy to the companion AI");
    }
    publish(order, seq, count)?;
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
        living_count: count,
        began: frame,
        seq,
        initialized: true,
        recall: trace,
        focus,
        ..State::default()
    };
    for chr in world
        .summon_buddy_chr_set
        .characters()
        .filter(|chr| living(chr))
    {
        if recall {
            stop_attack(chr);
        }
        chr.apply_speffect(WAKE, true);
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

pub(crate) fn player_focus() -> bool {
    STATE.lock().unwrap_or_else(|e| e.into_inner()).focus.is_some()
}

// Read after the command tick. Only offer a candidate on a fresh stall
// sample, so losing ground, opening a menu or changing orders cancels it.
pub(super) fn rescue_candidate(frame: u64) -> Option<FieldInsHandle> {
    let st = STATE.lock().ok()?;
    if !matches!(st.order, Order::Idle | Order::Return) {
        return None;
    }
    st.stalls.iter().find_map(|(&id, p)| p.rescue_due(frame).then_some(id))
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
            .filter(|&p| living(chr) && !crate::agent::controlled(id)
                && grounded(chr) && dist3(p, anchor) > 7.0)
        else {
            stalls.remove(&id);
            continue;
        };
        let progress = stalls.entry(id).or_insert_with(|| Progress::new(pos, frame));
        if !sent && progress.stalled(pos, frame, dist3(pos, anchor)) {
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
    // The engine clears force_update every frame. Keep remote companions
    // processing the short AI signals even when outside the active room.
    let anchor = world.main_player.as_ref().and_then(|p| world_pos(&p.chr_ins));
    let mut count = 0;
    for chr in world.summon_buddy_chr_set.characters().filter(|c| living(c)) {
        count += 1;
        if anchor.is_some_and(|a| world_pos(chr).is_some_and(|p| dist3(p, a) > REMOTE)) {
            chr.chr_flags1c4.set_force_update(true);
        }
    }
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    // A load can restore the previous squad's flags after the first idle publish.
    // Reconcile before the Lua wake pulse, including while no order is active.
    if !st.initialized || st.living_count != count || frame % 15 == 0 {
        st.living_count = count;
        st.initialized = publish(st.order, st.order != Order::Idle && st.seq, count).is_ok();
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
            if publish(Order::Idle, false, count).is_ok() {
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
    let Some(anchor) = anchor else {
        return;
    };
    let mut all_home = true;
    if st.order == Order::Return {
        let can_warp = grounded(&player.chr_ins) && !crate::movement::menu_open();
        for chr in world.summon_buddy_chr_set.characters().filter(|chr| living(chr)) {
            stop_attack(chr);
            let id = chr.field_ins_handle;
            let Some(pos) = world_pos(chr) else {
                all_home = false;
                st.stalls.remove(&id);
                continue;
            };
            let distance = dist3(pos, anchor);
            let home = arrived(distance, pos.1 - anchor.1, count);
            all_home &= home;
            if home || !can_warp || !grounded(chr) {
                st.stalls.remove(&id);
                continue;
            }
            let progress = st.stalls.entry(id).or_insert_with(|| Progress::new(pos, frame));
            if progress.stalled(pos, frame, distance) {
                if let Some(trace) = &st.recall {
                    trace.warp_request(frame, id, distance);
                }
                chr.apply_speffect(WARP, true);
                log::info!("gesture: {id} stalled returning; requested individual native warp");
            }
        }
    }
    let elapsed = frame.saturating_sub(st.began);
    // During single-slot replacement the retiring companion disappears
    // before the new one enters the summon set. Don't count that as arrival.
    if st.order == Order::Return && all_home && crate::squad_recovery::rescue_pending() {
        return;
    }
    if count == 0
        || (st.order == Order::Search && elapsed >= 20 * 60)
        || (st.order == Order::Return && all_home && elapsed >= 60)
    {
        if publish(Order::Idle, false, count).is_ok() {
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
        "living_count": st.living_count,
        "home_distance": home_distance(st.living_count),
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
    fn crowded_parties_have_room_to_stop_inside_the_follow_leash() {
        for count in 0..=3 {
            assert!(arrived(3.5, 0.0, count));
            assert!(!arrived(3.58, 0.0, count));
        }
        for count in 4..=6 {
            assert!(arrived(3.87, 0.0, count));
            assert!(!arrived(4.6, 0.0, count));
        }
        for count in 7..=10 {
            assert!(arrived(4.86, 0.4, count));
            assert!(arrived(5.5, 0.0, count));
            assert!(!arrived(6.0, 0.0, count));
            assert!(!arrived(4.5, -4.0, count));
            assert!(!arrived(4.5, 4.0, count));
        }
    }

    #[test]
    fn detours_count_as_progress_and_warp_retries_are_spaced() {
        let mut p = Progress::new((0., 0., 0.), 0);
        assert!(!p.stalled((0., 0., 2.), STALL, 90.));
        assert!(!p.stalled((0.1, 0., 2.), STALL * 2 - 1, 90.));
        assert!(p.stalled((0., 0., 2.), STALL * 2, 90.));
        assert!(!p.stalled((0., 0., 2.), STALL * 2 + 1, 90.));
    }

    #[test]
    fn rescue_requires_continuous_remote_stall_after_native_retries() {
        let pos = (1., 0., 1.);
        let mut p = Progress::new(pos, 0);
        for n in 0..=3 {
            assert_eq!(p.stalled(pos, n * STALL, 89.5), n != 0);
            assert_eq!(p.rescue_due(n * STALL), n == 3);
        }
        assert!(!p.rescue_due(3 * STALL + 1));
        p.stalled(pos, 3 * STALL + 1, 12.);
        assert!(p.stalled(pos, 4 * STALL, 89.5));
        assert!(!p.rescue_due(4 * STALL));
        p.stalled((2., 0., 1.), 6 * STALL, 88.);
        assert!(!p.rescue_due(6 * STALL));
    }
}
