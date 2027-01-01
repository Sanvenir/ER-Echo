//! Companion movement and pickup for the game's live MapItemMan entries.

use std::collections::HashMap;
use std::ffi::c_void;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{LazyLock, Mutex, OnceLock};

use eldenring::cs::{CSEventFlagMan, ChrIns, ChrInsExt, FieldInsHandle, MapItemMan, WorldChrMan};
use fromsoftware_shared::FromStatic;

use crate::companion_command::{self, grounded, living};
use crate::mapitem::{self, MapItemNode, PICKUP_LISTS};
use crate::{dist3, world_pos};

type Position = (f32, f32, f32);
type Collect = unsafe extern "system" fn(*mut MapItemMan, u32);
type IsAvailable = unsafe extern "system" fn(*const u8) -> bool;
type ToWorld = unsafe extern "system" fn(*mut [f32; 3], *const u8, *const u8) -> bool;

struct Native {
    collect: Collect,
    is_available: IsAvailable,
    to_world: ToWorld,
}

#[link(name = "kernel32")]
extern "system" {
    fn GetModuleHandleA(name: *const u8) -> *mut c_void;
}

fn native() -> Option<&'static Native> {
    static NATIVE: OnceLock<Option<Native>> = OnceLock::new();
    NATIVE
        .get_or_init(|| unsafe {
            if !mapitem::lists_supported() {
                return None;
            }
            let base = GetModuleHandleA(std::ptr::null()) as usize;
            // 1.17.2 (WW 2.7.2.0). Check all entry points before using this layout.
            let address = |rva: usize, signature: &[u8]| {
                let addr = base.checked_add(rva)?;
                if base != 0
                    && crate::ezstate::memory_readable(addr, signature.len())
                    && std::slice::from_raw_parts(addr as *const u8, signature.len()) == signature
                {
                    Some(addr)
                } else {
                    None
                }
            };
            let collect = address(
                0x55cd10,
                b"\x48\x8b\xc4\x55\x41\x54\x41\x55\x41\x56\x41\x57\x48\x8d\x6c\x24\x80",
            )?;
            let is_available = address(
                0x560e40,
                b"\x48\x89\x5c\x24\x10\x57\x48\x83\xec\x20\x32\xdb\x48\x8b\xf9\xf6\x41\x30\x40",
            )?;
            let to_world = address(
                0x61f420,
                b"\x48\x89\x5c\x24\x10\x48\x89\x74\x24\x20\x55\x57\x41\x56\x48\x8b\xec",
            )?;
            Some(Native {
                collect: std::mem::transmute::<usize, Collect>(collect),
                is_available: std::mem::transmute::<usize, IsAvailable>(is_available),
                to_world: std::mem::transmute::<usize, ToWorld>(to_world),
            })
        })
        .as_ref()
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
struct ItemKey {
    node: usize,
    handle: u32,
}

#[derive(Clone, Copy)]
struct Item {
    key: ItemKey,
    pos: Position,
}

impl Native {
    fn nearby_item(&self, node: &MapItemNode, player: Position, radius: f32) -> Option<Item> {
        if !matches!(node.handle & 0xf, 2..=5) {
            return None;
        }
        let mut pos = [0.0; 3];
        let converted = unsafe {
            (self.to_world)(&mut pos, node.local_pos.as_ptr().cast(), (&node.block as *const u32).cast())
        };
        let pos = (pos[0], pos[1], pos[2]);
        let distance = dist3(pos, player);
        if !converted || !distance.is_finite() || distance > radius {
            return None;
        }
        let ptr = (node as *const MapItemNode).cast::<u8>();
        unsafe { (self.is_available)(ptr.add(0x20)) }.then_some(Item {
            key: ItemKey { node: ptr as usize, handle: node.handle },
            pos,
        })
    }

    fn nearby(&self, manager: *mut MapItemMan, player: Position, radius: f32) -> Vec<Item> {
        // Native only exists after the list layout has been checked. The
        // FrameBegin callback consumes these borrows before collecting anything.
        PICKUP_LISTS.into_iter()
            .flat_map(|head| unsafe { mapitem::nodes(&*manager, head) })
            .filter_map(|node| self.nearby_item(node, player, radius))
            .collect()
    }

    fn find_nearby(&self, manager: *mut MapItemMan, key: ItemKey, player: Position) -> Option<Item> {
        let node = PICKUP_LISTS.into_iter()
            .flat_map(|head| unsafe { mapitem::nodes(&*manager, head) })
            .find(|node| *node as *const MapItemNode as usize == key.node && node.handle == key.handle)?;
        self.nearby_item(node, player, RADIUS)
    }
}

// Paired with ai/096720_logic.lua. Only the signaled actor owns this goal.
pub(crate) const ACTIVE: u32 = 6772;
const PICKUP: u32 = 6773;
const READY: u32 = 6774;
const ANGLE_BITS: u32 = 6775;
const DISTANCE_BITS: u32 = 6784;
const SEQUENCE: u32 = 6792;
const SIGNAL: i32 = 15452; // Shared with warp. ACTIVE selects the loot handler in idle mode.
const PICKUP_ANIMATION: i32 = 60071;
const RADIUS: f32 = 12.0;
const ARRIVAL: f32 = 1.55;
pub(crate) const SCAN_INTERVAL: u64 = 20;

enum Phase {
    Approach,
    Stop { since: u64 },
    Animate { since: u64 },
}

struct Task {
    key: ItemKey,
    actor: FieldInsHandle,
    started: u64,
    phase: Phase,
}

#[derive(Default)]
struct State {
    initialized: bool,
    task: Option<Task>,
    retry_at: HashMap<(ItemKey, FieldInsHandle), u64>,
    nearby: Vec<Item>,
    collected: u32,
}

static ENABLED: AtomicBool = AtomicBool::new(true);
static STATE: LazyLock<Mutex<State>> = LazyLock::new(|| Mutex::new(State::default()));

pub(crate) fn configure(enabled: bool) {
    ENABLED.store(enabled, Ordering::Release);
    log::info!("loot: enabled={enabled}, native={}", native().is_some());
}

pub(crate) fn actor_busy(handle: FieldInsHandle) -> bool {
    let state = STATE.lock().unwrap_or_else(|e| e.into_inner());
    state.task.as_ref().is_some_and(|task| task.actor == handle)
}

fn free(chr: &ChrIns) -> bool {
    living(chr)
        && !crate::agent::controlled(chr.field_ins_handle)
        && grounded(chr)
        && !crate::autonomy::supporting(chr.field_ins_handle)
        && !crate::gesture::actor_busy(chr.field_ins_handle)
        && !crate::autonomy::retaliating(chr.field_ins_handle)
}

fn signal_approach(
    bank: &mut eldenring::cs::CSFD4VirtualMemoryFlag,
    chr: &mut ChrIns,
    pos: Position,
) -> bool {
    let Some(origin) = world_pos(chr) else {
        return false;
    };
    let (dx, dz) = (pos.0 - origin.0, pos.2 - origin.2);
    let axis = chr.chr_ctrl.as_ref().physics_model_matrix.2;
    // Characters face along the model's negative Z axis.
    let (fx, fz) = (-axis.0, -axis.2);
    let angle = (fz * dx - fx * dz).atan2(fx * dx + fz * dz).to_degrees();
    let distance = dx.hypot(dz);
    for (first, width, value) in [
        (ANGLE_BITS, 9, (angle.round() as i32 + 180) as u32),
        (DISTANCE_BITS, 8, (distance * 10.0).round() as u32),
    ] {
        for bit in 0..width {
            bank.set_flag(first + bit, value & (1 << bit) != 0);
        }
    }
    bank.set_flag(ACTIVE, true);
    bank.set_flag(SEQUENCE, !bank.get_flag(SEQUENCE));
    chr.apply_speffect(SIGNAL, true);
    true
}

pub(crate) fn tick(frame: u64) {
    if !companion_command::installed()
        || crate::SAFE_MODE.load(Ordering::Acquire)
        || crate::world_busy()
    {
        let mut state = STATE.lock().unwrap_or_else(|e| e.into_inner());
        if state.initialized {
            if let Ok(flags) = unsafe { CSEventFlagMan::instance_mut() } {
                flags.virtual_memory_flag.set_flag(ACTIVE, false);
            }
            *state = State::default();
        }
        return;
    }
    let Some(native) = native() else { return };
    let mut state = STATE.lock().unwrap_or_else(|e| e.into_inner());
    if !state.initialized || state.task.is_some() || frame % SCAN_INTERVAL == 0 {
        let Ok(flags) = (unsafe { CSEventFlagMan::instance_mut() }) else {
            return;
        };
        let bank = &mut flags.virtual_memory_flag;
        if !state.initialized {
            for flag in ACTIVE..=SEQUENCE {
                bank.set_flag(flag, false);
            }
            state.initialized = true;
        }
        let Ok(world) = (unsafe { WorldChrMan::instance_mut() }) else {
            return;
        };
        let manager = MapItemMan::instance_ptr().ok();
        let player = world
            .main_player
            .as_ref()
            .and_then(|p| world_pos(&p.chr_ins));
        let allowed = ENABLED.load(Ordering::Acquire)
            && !crate::movement::menu_open()
            && !companion_command::active()
            && world.summon_buddy_chr_set.characters().any(|chr| free(chr));
        if let (Some(manager), Some(player)) = (manager, player) {
            if allowed {
                update(&mut state, bank, native, manager, world, player, frame);
                return;
            }
        }
        if state.task.take().is_some() {
            bank.set_flag(ACTIVE, false);
            bank.set_flag(PICKUP, false);
            bank.set_flag(READY, false);
        }
        state.nearby.clear();
    }
}

fn update(
    state: &mut State,
    bank: &mut eldenring::cs::CSFD4VirtualMemoryFlag,
    native: &Native,
    manager: *mut MapItemMan,
    world: &mut WorldChrMan,
    player: Position,
    frame: u64,
) {
    if frame % SCAN_INTERVAL == 0 {
        state.nearby = native.nearby(manager, player, RADIUS);
        state.retry_at.retain(|_, time| frame < *time);
    }
    if let Some(mut task) = state.task.take() {
        let item = state.nearby.iter().find(|i| i.key == task.key);
        let actor = world
            .summon_buddy_chr_set
            .characters()
            .find(|chr| chr.field_ins_handle == task.actor);
        if let (Some(item), Some(chr)) = (item.copied(), actor.filter(|chr| free(chr))) {
            if frame.saturating_sub(task.started) < 6 * 60 {
                match advance(&mut task, chr, item.pos, bank, frame) {
                    Progress::Pending => {
                        state.task = Some(task);
                        return;
                    }
                    Progress::Collect => {
                        // A player may have picked it up, left the area, or changed its
                        // state during the animation. Resolve the live entry again.
                        if native.find_nearby(manager, task.key, player)
                            .is_some_and(|item| within_reach(chr, item.pos))
                        {
                            unsafe { (native.collect)(manager, task.key.handle) };
                            if native.find_nearby(manager, task.key, player).is_none() {
                                state.nearby.retain(|item| item.key != task.key);
                                state.collected += 1;
                                log::info!(
                                    "loot: {} picked up map item {:#x}",
                                    task.actor,
                                    task.key.handle
                                );
                            }
                        }
                    }
                    Progress::Cancel => {}
                }
            }
        }
        bank.set_flag(ACTIVE, false);
        bank.set_flag(PICKUP, false);
        bank.set_flag(READY, false);
        state
            .retry_at
            .insert((task.key, task.actor), frame + 10 * 60);
        return;
    }
    if frame % SCAN_INTERVAL != 0 || state.nearby.is_empty() {
        return;
    }
    let mut nearest = None;
    for chr in world
        .summon_buddy_chr_set
        .characters()
        .filter(|chr| free(chr))
    {
        let Some(pos) = world_pos(chr) else { continue };
        for item in state
            .nearby
            .iter()
            .filter(|i| !state.retry_at.contains_key(&(i.key, chr.field_ins_handle)))
        {
            let distance = dist3(pos, item.pos);
            if distance <= RADIUS
                && (item.pos.1 - pos.1).abs() <= 2.5
                && (item.pos.1 - player.1).abs() <= 2.5
                && nearest.as_ref().is_none_or(|&(best, _, _)| distance < best)
            {
                nearest = Some((distance, chr.field_ins_handle, *item));
            }
        }
    }
    if let Some((_, actor, item)) = nearest {
        if let Some(chr) = world
            .summon_buddy_chr_set
            .characters()
            .find(|chr| chr.field_ins_handle == actor)
        {
            if signal_approach(bank, chr, item.pos) {
                log::info!(
                    "loot: {actor} approaching map item {:#x} at {:?}",
                    item.key.handle,
                    item.pos
                );
                state.task = Some(Task {
                    key: item.key,
                    actor,
                    started: frame,
                    phase: Phase::Approach,
                });
            }
        }
    }
}

enum Progress {
    Pending,
    Collect,
    Cancel,
}

fn within_reach(chr: &ChrIns, pos: Position) -> bool {
    world_pos(chr).is_some_and(|p| dist3(p, pos) <= ARRIVAL)
}

fn advance(
    task: &mut Task,
    chr: &mut ChrIns,
    pos: Position,
    bank: &mut eldenring::cs::CSFD4VirtualMemoryFlag,
    frame: u64,
) -> Progress {
    let ready = bank.get_flag(READY);
    let close = within_reach(chr, pos);
    match task.phase {
        Phase::Approach if ready && close => {
            bank.set_flag(PICKUP, true);
            bank.set_flag(READY, false);
            chr.apply_speffect(SIGNAL, true);
            task.phase = Phase::Stop { since: frame };
        }
        Phase::Approach if !ready && frame.saturating_sub(task.started) >= 40 => {
            return Progress::Cancel
        }
        Phase::Stop { since } if !close || frame.saturating_sub(since) >= 40 => {
            return Progress::Cancel
        }
        Phase::Stop { .. } if ready => {
            let Some(event) = crate::gift::event_mut(chr) else {
                return Progress::Cancel;
            };
            if event.request_animation_id <= 0 {
                event.request_animation_id = PICKUP_ANIMATION;
                task.phase = Phase::Animate { since: frame };
            }
        }
        Phase::Animate { since } => {
            if !ready || !close || frame.saturating_sub(since) >= 105 {
                return Progress::Cancel;
            }
            if crate::gesture::clip(chr)
                .is_some_and(|(anim, time)| anim == PICKUP_ANIMATION && time >= 0.28)
            {
                return Progress::Collect;
            }
        }
        _ => {}
    }
    Progress::Pending
}

pub(crate) fn status(radius: Option<f32>) -> serde_json::Value {
    let state = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let task = state.task.as_ref().map(|t| serde_json::json!({
        "actor": t.actor.to_string(),
        "handle": t.key.handle,
        "phase": match t.phase { Phase::Approach => "approach", Phase::Stop { .. } => "stop", Phase::Animate { .. } => "animate" },
    }));
    let scan = radius.and_then(|radius| {
        if crate::world_busy() {
            return None;
        }
        let native = native()?;
        let manager = MapItemMan::instance_ptr().ok()?;
        let world = unsafe { WorldChrMan::instance() }.ok()?;
        let player = world
            .main_player
            .as_ref()
            .and_then(|p| world_pos(&p.chr_ins))?;
        Some(native.nearby(manager, player, radius.clamp(1.0, 400.0)))
    });
    serde_json::json!({
        "enabled": ENABLED.load(Ordering::Acquire),
        "native": native().is_some(),
        "ready": unsafe { CSEventFlagMan::instance() }.ok().is_some_and(|f| f.virtual_memory_flag.get_flag(READY)),
        "task": task,
        "nearby": scan.as_ref().unwrap_or(&state.nearby).iter().map(|i| (i.key.handle, i.pos)).collect::<Vec<_>>(),
        "collected": state.collected,
    })
}
