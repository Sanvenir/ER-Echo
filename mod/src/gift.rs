//! 丢装备给队友（模拟联机「放置」）：轮询主玩家背包，发现装备条目消失/减少，
//! 就把它交给离玩家最近的在场队友，并写回该队友的 profile 文件。
//!
//! 为什么用背包 diff 而不是 MapItemMan：crate 里的 `MapItemMan` 是空壳
//! （`cs/item.rs` 只有单例地址），地面光点的列表布局要逆向才有；背包则由
//! `EquipInventoryData` 完整暴露，零逆向、跨版本也更稳。
//!
//! 代价与对策：
//! * 「放置 / 丢弃 / 出售」都会让条目消失，都会触发 —— 地面物品本身由原生
//!   「放置」保留，本模块不碰它，玩家随时可以捡回来；
//! * **存仓库**：同一拍里仓库出现同 id 的新增/增加 → 排除；
//! * **铁匠强化**：旧 id 消失、同基底的新 id（+N）出现 → 排除；
//! * **箭/弩箭**：射击消耗的一定是正装备在玩家箭槽（ChrAsm 6..11）里的 id，按此排除
//!   （不能看 `EquipParamWeapon.max_arrow_quantity`，实测普通武器也是 1）；
//! * **读档/换图**：`world_busy` 时直接丢弃快照，恢复后第一拍只重建不 diff。
//!
//! 每次消失事件只触发一次（diff 天然一次性），同一个物品 id 另有 90 帧冷却，
//! 防止引擎把一次放置拆成「减数量 → 删条目」两步时重复换装。

use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicU32, Ordering};
use std::sync::{LazyLock, Mutex};

use eldenring::cs::{
    CSChrEventModule, CSChrTimeActModule, ChrIns, EquipInventoryData, EquipParamProtector,
    EquipParamWeapon, GaitemHandle, ItemCategory, ItemId, PlayerIns, SoloParamRepository, WorldChrMan,
};
use fromsoftware_shared::{FromStatic, Superclass};

use crate::{dist3, params, roster, world_pos};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Entry {
    item_id: u32,
    category: ItemCategory,
    quantity: u32,
}

type Snapshot = HashMap<GaitemHandle, Entry>;

/// 一次「装备从背包里没了」的事件（`item_id` 是 param id，武器含强化等级）。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Removal {
    item_id: u32,
    category: ItemCategory,
}

#[derive(Default)]
struct State {
    prev: Option<Snapshot>,
    prev_storage: Option<Snapshot>,
    /// (category, item_id) -> 上次触发的帧号（一次放置拆成多步变更时去重）
    cooldowns: HashMap<(ItemCategory, u32), u64>,
    /// 当前地面实体（(指针, item id)，用于识别「新出现」的实体）
    prev_ground: Vec<(usize, u32)>,
    /// 第一拍只建地面基线，不把地图上原有的物品当成新放置
    ground_ready: bool,
    /// 最近几拍新出现的地面实体（(指针, item id) 去重，15 秒过期）
    seen: VecDeque<SeenGround>,
    /// 背包已经少了、但地面实体还没出现的交付（实体生成比背包晚几拍）
    pending: Vec<Pending>,
    events: VecDeque<String>,
    gifts: u32,
    skipped: u32,
}

#[derive(Clone, Copy)]
struct SeenGround {
    key: (usize, u32),
    item_id: u32,
    pos: Option<(f32, f32, f32)>,
    frame: u64,
}

#[derive(Clone, Copy)]
struct Pending {
    slot: usize,
    item_id: u32,
    first_frame: u64,
}

static STATE: LazyLock<Mutex<State>> = LazyLock::new(|| Mutex::new(State::default()));
static ENABLED: AtomicBool = AtomicBool::new(true);
static WRITE_PROFILE: AtomicBool = AtomicBool::new(true);
/// 严格模式：只有「地面真的生成了这件物品的实体」才算放置（丢弃/出售不触发）。
static GROUND_CHECK: AtomicBool = AtomicBool::new(true);
static MAX_DIST_BITS: AtomicU32 = AtomicU32::new(40.0f32.to_bits());
static PICKUP_ANIM_ID: AtomicI32 = AtomicI32::new(60071);
static OBSERVE_PLAYER_ANIM: AtomicBool = AtomicBool::new(false);
static LAST_PLAYER_ANIM: AtomicI32 = AtomicI32::new(-1);
static LAST_TIME_ACT_ANIM: AtomicI32 = AtomicI32::new(-1);

/// 同一物品两次触发之间的最小间隔（帧）。90 帧 ≈ 1.5 秒。
const COOLDOWN_FRAMES: u64 = 90;
/// 地面实体出现的等待窗口：600 帧 ≈ 10 秒。
/// 实测 `+0xa0` 的更新比背包扣物品晚好几秒（2 秒窗口会误杀真实放置）。
const PENDING_FRAMES: u64 = 600;
/// 地面实体在 `seen` 里保留的时长（帧），要比 pending 窗口更长。
const SEEN_FRAMES: u64 = 900;
const MAX_EVENTS: usize = 8;

pub(crate) fn configure(
    enabled: bool,
    max_distance: f32,
    write_profile: bool,
    ground_check: bool,
    pickup_animation: i32,
) {
    WRITE_PROFILE.store(write_profile, Ordering::Release);
    GROUND_CHECK.store(ground_check, Ordering::Release);
    MAX_DIST_BITS.store(max_distance.max(1.0).to_bits(), Ordering::Release);
    PICKUP_ANIM_ID.store(pickup_animation.max(0), Ordering::Release);
    set_enabled(enabled);
    log::info!(
        "config: gift={} max_distance={:.0}m write_profile={write_profile} ground_check={ground_check} pickup_animation={pickup_animation}",
        if enabled { "on" } else { "off" },
        max_distance
    );
}

/// IPC `gift_ground`：运行时切换严格模式，不用改 ini 重启。
pub(crate) fn set_ground_check(on: bool) {
    GROUND_CHECK.store(on, Ordering::Release);
    log::info!("gift: ground_check={on} (on = only real ground drops, off = any inventory loss)");
}

pub(crate) fn set_enabled(on: bool) {
    ENABLED.store(on, Ordering::Release);
    if !on {
        reset();
    }
    log::info!("gift: {}", if on { "enabled" } else { "disabled" });
}

fn max_distance() -> f32 {
    f32::from_bits(MAX_DIST_BITS.load(Ordering::Acquire))
}

/// 丢掉基线快照（读档/换图/关闭功能时）。下一拍只重建，不产生事件。
pub(crate) fn reset() {
    if let Ok(mut st) = STATE.lock() {
        st.prev = None;
        st.prev_storage = None;
        st.cooldowns.clear();
        st.seen.clear();
        st.pending.clear();
        st.prev_ground.clear();
        st.ground_ready = false;
    }
}

fn find_ground(st: &State, item_id: u32) -> Option<SeenGround> {
    st.seen.iter().rev().find(|s| s.item_id == item_id).copied()
}

fn deliver(slot: usize, item_id: u32, source: &str) {
    match give_to_slot(slot, item_id, source) {
        Ok(msg) => {
            if let Ok(mut st) = STATE.lock() {
                st.gifts += 1;
                record(&mut st, msg);
            }
        }
        Err(err) => {
            if let Ok(mut st) = STATE.lock() {
                record(&mut st, format!("gift: {item_id} -> {err}"));
            }
        }
    }
}

/// 只在「需要」的时候扫地面：有待确认的交付、或这一拍背包刚少了东西。
/// 平时（没丢东西）完全不扫 —— 之前每 30 帧全量扫一遍会导致每秒一次的掉帧。
fn update_seen(frame: u64, force: bool) {
    let (ready, has_pending) = match STATE.lock() {
        Ok(st) => (st.ground_ready, !st.pending.is_empty()),
        Err(_) => return,
    };
    if ready && !force && !has_pending {
        return;
    }
    // 基线未建好、或等待交付期间：每 30 帧扫一次；刚发现背包变化时当拍就扫。
    if !force && frame % 30 != 0 {
        return;
    }
    let current = crate::mapitem::scan_ground();
    let Ok(mut st) = STATE.lock() else {
        return;
    };
    if !st.ground_ready {
        st.prev_ground = current.iter().map(|e| (e.ptr, e.item_id)).collect();
        st.ground_ready = true;
        return;
    }
    for e in &current {
        let key = (e.ptr, e.item_id);
        if st.prev_ground.contains(&key) {
            continue;
        }
        if !st.seen.iter().any(|s| s.key == key) {
            st.seen.push_back(SeenGround {
                key,
                item_id: e.item_id,
                pos: e.pos,
                frame,
            });
            while st.seen.len() > 16 {
                st.seen.pop_front();
            }
        }
    }
    st.prev_ground = current.iter().map(|e| (e.ptr, e.item_id)).collect();
    st.seen.retain(|s| frame.saturating_sub(s.frame) < SEEN_FRAMES);
}

/// 等待中的交付：地面实体出现就交付，超过 `PENDING_FRAMES` 还没出现才判为「不是放置」。
fn process_pending(frame: u64) {
    let mut ready = Vec::new();
    {
        let Ok(mut st) = STATE.lock() else {
            return;
        };
        let mut i = 0;
        while i < st.pending.len() {
            let p = st.pending[i];
            if find_ground(&st, p.item_id).is_some() {
                ready.push((p.slot, p.item_id));
                st.pending.remove(i);
            } else if frame.saturating_sub(p.first_frame) > PENDING_FRAMES {
                let latest = st.seen.back().map(|s| s.item_id);
                st.skipped += 1;
                record(
                    &mut st,
                    format!("gift: {} ignored (no ground entity after 10s; latest_ground={latest:?})", p.item_id),
                );
                st.pending.remove(i);
            } else {
                i += 1;
            }
        }
    }
    for (slot, item_id) in ready {
        deliver(slot, item_id, "drop+ground");
    }
}

fn record(st: &mut State, text: String) {
    log::info!("{text}");
    st.events.push_back(text);
    while st.events.len() > MAX_EVENTS {
        st.events.pop_front();
    }
}

pub(crate) fn status() -> String {
    let Ok(st) = STATE.lock() else {
        return "gift: state lock poisoned".into();
    };
    let events: Vec<String> = st.events.iter().cloned().collect();
    serde_json::json!({
        "enabled": ENABLED.load(Ordering::Acquire),
        "ground_check": GROUND_CHECK.load(Ordering::Acquire),
        "ground_latest": st.seen.back().map(|g| {
            serde_json::json!({"item_id": g.item_id, "pos": g.pos.map(|p| [p.0, p.1, p.2])})
        }),
        "ground_entities": st.prev_ground.len(),
        "pending": st.pending.len(),
        "write_profile": WRITE_PROFILE.load(Ordering::Acquire),
        "max_distance": max_distance(),
        "pickup_animation": PICKUP_ANIM_ID.load(Ordering::Acquire),
        "tracked": st.prev.as_ref().map(|s| s.len()).unwrap_or(0),
        "storage_tracked": st.prev_storage.as_ref().map(|s| s.len()).unwrap_or(0),
        "gifts": st.gifts,
        "skipped": st.skipped,
        "events": events,
    })
    .to_string()
}

/// 背包里「武器 / 防具 / 护符」的快照，键是 gaitem handle（每件装备实例一个）。
fn snapshot(inv: &EquipInventoryData) -> Snapshot {
    let mut out = Snapshot::new();
    for e in inv.items_data.items() {
        let item = e.item_id;
        let category = item.category();
        if !matches!(
            category,
            ItemCategory::Weapon | ItemCategory::Protector | ItemCategory::Accessory
        ) {
            continue;
        }
        out.insert(
            e.gaitem_handle,
            Entry {
                item_id: item.param_id(),
                category,
                quantity: e.quantity,
            },
        );
    }
    out
}

fn added_ids(prev: &Snapshot, cur: &Snapshot) -> Vec<(ItemCategory, u32)> {
    let mut out = Vec::new();
    for (handle, now) in cur {
        match prev.get(handle) {
            None => out.push((now.category, now.item_id)),
            Some(old) => {
                if now.quantity > old.quantity || now.item_id != old.item_id {
                    out.push((now.category, now.item_id));
                }
            }
        }
    }
    out
}

/// 强化判别：同类别、同基底（id 末两位是强化等级）、新 id 比旧 id 高 1..=25。
fn is_upgrade(old: (ItemCategory, u32), new: (ItemCategory, u32)) -> bool {
    old.0 == new.0 && new.1 > old.1 && new.1 - old.1 <= 25 && new.1 / 100 == old.1 / 100
}

/// 从快照算出「这一拍被玩家拿出背包的装备」。纯函数，方便单元测试。
///
/// 仓库判定用的是**仓库自己的 diff**（这一拍新进了什么），不是「仓库里有没有同款」——
/// 否则仓库里本来就有一把同款武器时，玩家再放置一把会被误判成存仓库。
fn removals(
    prev: &Snapshot,
    cur: &Snapshot,
    prev_storage: Option<&Snapshot>,
    storage: Option<&Snapshot>,
) -> Vec<Removal> {
    let added = added_ids(prev, cur);
    let storage_added: Vec<(ItemCategory, u32)> = match (prev_storage, storage) {
        (Some(before), Some(now)) => added_ids(before, now),
        _ => Vec::new(),
    };

    let mut out = Vec::new();
    for (handle, old) in prev {
        let gone = match cur.get(handle) {
            None => true,
            Some(now) => now.quantity < old.quantity || now.item_id != old.item_id,
        };
        if !gone {
            continue;
        }
        let id = (old.category, old.item_id);
        // 存仓库：仓库这一拍里出现了同 id（数量增加也算）。
        if storage_added.contains(&id) {
            continue;
        }
        // 强化：同基底的新 id 出现。
        if added.iter().any(|new| is_upgrade(id, *new)) {
            continue;
        }
        out.push(Removal {
            item_id: old.item_id,
            category: old.category,
        });
    }
    out
}

/// 这件装备该进队友的哪个槽位；不支持给队友的（箭矢/查不到 param）返回 None。
fn target_slot(repo: &SoloParamRepository, r: Removal) -> Option<usize> {
    match r.category {
        ItemCategory::Weapon => {
            repo.get::<EquipParamWeapon>(r.item_id)?;
            Some(1)
        }
        ItemCategory::Protector => {
            let row = repo.get::<EquipParamProtector>(r.item_id)?;
            Some(12 + row.protector_category().min(3) as usize)
        }
        ItemCategory::Accessory => {
            let item = ItemId::new(ItemCategory::Accessory, r.item_id).ok()?;
            repo.get_equip_param(item)?;
            Some(17)
        }
        _ => None,
    }
}

/// 主循环入口：每 15 帧一次（和 auto_apply 同拍）。
pub(crate) fn tick_frame() {
    if !ENABLED.load(Ordering::Acquire) {
        return;
    }
    if crate::world_busy() {
        reset();
        return;
    }
    let Ok(world) = (unsafe { WorldChrMan::instance_mut() }) else {
        reset();
        return;
    };
    let Some(player) = world.main_player.as_ref() else {
        reset();
        return;
    };
    let pgd = unsafe { player.player_game_data.as_ref() };
    let cur = snapshot(&pgd.equipment.equip_inventory_data);
    let storage = pgd
        .storage
        .as_ref()
        .map(|s| snapshot(s.as_ref()));

    // 射击消耗的排除：被消耗的箭/弩箭一定正装备在玩家的箭槽（ChrAsm 6..11）里。
    // 不能用 `EquipParamWeapon.max_arrow_quantity` 判别 —— 实测普通武器（2000000）也是 1。
    // 代价：把正装备着的箭「放置」到地上也会被当成消耗跳过（箭矢本来就不支持交付）。
    let mut ammo_ids = Vec::with_capacity(12);
    for i in 6..12 {
        ammo_ids.push(player.chr_asm.as_ref().equipment_param_ids[i]);
        ammo_ids.push(pgd.equipment.chr_asm.equipment_param_ids[i]);
    }

    let removed = {
        let Ok(mut st) = STATE.lock() else {
            return;
        };
        let removed = match (st.prev.as_ref(), st.prev_storage.as_ref()) {
            (Some(prev), Some(prev_storage)) => {
                removals(prev, &cur, Some(prev_storage), storage.as_ref())
            }
            _ => Vec::new(),
        };
        st.prev = Some(cur);
        st.prev_storage = storage;
        removed
    };
    let frame = crate::FRAME.load(Ordering::Relaxed);
    update_seen(frame, !removed.is_empty());
    process_pending(frame);
    if removed.is_empty() {
        return;
    }
    let Some(repo) = (unsafe { params::repo() }) else {
        return;
    };
    for r in removed {
        if r.category == ItemCategory::Weapon && ammo_ids.contains(&(r.item_id as i32)) {
            if let Ok(mut st) = STATE.lock() {
                st.skipped += 1;
                record(
                    &mut st,
                    format!("gift: {} skipped (equipped in an arrow/bolt slot)", r.item_id),
                );
            }
            continue;
        }
        let Some(slot) = target_slot(repo, r) else {
            // 每条都留痕：实机排查时要能分清「没检测到」和「被过滤掉」。
            if let Ok(mut st) = STATE.lock() {
                st.skipped += 1;
                record(
                    &mut st,
                    format!("gift: {:?} {} skipped (ammo or no param row)", r.category, r.item_id),
                );
            }
            continue;
        };
        {
            let Ok(mut st) = STATE.lock() else {
                return;
            };
            let key = (r.category, r.item_id);
            if let Some(last) = st.cooldowns.get(&key) {
                if frame.saturating_sub(*last) < COOLDOWN_FRAMES {
                    continue;
                }
            }
            st.cooldowns.insert(key, frame);
        }

        // 交叉验证：背包里少了这件装备的同时，地面上必须真的生成了它的实体。
        // 实体生成比背包扣物品晚几拍，所以先 matched 交付、matched 不到就排队等 2 秒；
        // 「丢弃（销毁）」「出售给商人」永远不会在 seen 里出现，等不到就跳过。
        if !GROUND_CHECK.load(Ordering::Acquire) {
            deliver(slot, r.item_id, "drop");
            continue;
        }
        let matched = {
            let Ok(st) = STATE.lock() else {
                return;
            };
            find_ground(&st, r.item_id).is_some()
        };
        if matched {
            deliver(slot, r.item_id, "drop+ground");
        } else {
            if let Ok(mut st) = STATE.lock() {
                st.pending.push(Pending {
                    slot,
                    item_id: r.item_id,
                    first_frame: frame,
                });
                log::info!("gift: {:?} {} pending (waiting for ground entity)", r.category, r.item_id);
            }
        }
    }
}

/// IPC `gift_simulate`：不用真的丢装备，直接走一遍「给最近队友」的链路。
///
/// `category` 留空时按 Weapon → Protector → Accessory 猜（param id 跨表会重号，
/// 实测 2000000 同时是武器和防具，所以测防具/护符时最好显式指定）。
pub(crate) fn simulate(item_id: u32, category: Option<ItemCategory>) -> Result<String, String> {
    let repo = unsafe { params::repo() }.ok_or("no SoloParamRepository (in-game only)")?;
    let categories: Vec<ItemCategory> = match category {
        Some(c) => vec![c],
        None => vec![
            ItemCategory::Weapon,
            ItemCategory::Protector,
            ItemCategory::Accessory,
        ],
    };
    for c in categories {
        let r = Removal {
            item_id,
            category: c,
        };
        if let Some(slot) = target_slot(repo, r) {
            return give_to_slot(slot, item_id, "simulate");
        }
    }
    Err(format!("item {item_id} is not a weapon/protector/accessory"))
}

fn event_mut(chr: &mut ChrIns) -> Option<&mut CSChrEventModule> {
    let modules = chr.modules.as_ptr();
    if modules.is_null() {
        return None;
    }
    let event = unsafe { (*modules).event.as_ptr() };
    if event.is_null() {
        return None;
    }
    Some(unsafe { &mut *event })
}

fn time_act_mut(chr: &mut ChrIns) -> Option<&mut CSChrTimeActModule> {
    let modules = chr.modules.as_ptr();
    if modules.is_null() {
        return None;
    }
    let time_act = unsafe { (*modules).time_act.as_ptr() };
    if time_act.is_null() {
        return None;
    }
    Some(unsafe { &mut *time_act })
}

fn request_animation(
    world: &mut WorldChrMan,
    clone_index: usize,
    animation_id: i32,
) -> Result<i32, String> {
    if animation_id <= 0 {
        return Err("animation id must be positive".into());
    }
    let mut n = 0usize;
    for chr in world.summon_buddy_chr_set.characters() {
        if chr.team_type != 47 || chr.as_subclass_mut::<PlayerIns>().is_none() {
            continue;
        }
        let index = n;
        n += 1;
        if index != clone_index {
            continue;
        }
        let event = event_mut(chr).ok_or("companion has no event module")?;
        let previous = event.request_animation_id;
        if previous > 0 && previous != animation_id {
            return Err(format!("animation {previous} is already pending"));
        }
        event.request_animation_id = animation_id;
        return Ok(previous);
    }
    Err(format!("clone {clone_index} is not in the field"))
}

pub(crate) fn test_animation(clone_index: usize, animation_id: i32) -> Result<String, String> {
    if crate::world_busy() {
        return Err("world is busy".into());
    }
    let world = unsafe { WorldChrMan::instance_mut() }.map_err(|_| "no WorldChrMan")?;
    let previous = request_animation(world, clone_index, animation_id)?;
    Ok(format!(
        "gift: clone {clone_index} animation {animation_id} requested (previous={previous})"
    ))
}

pub(crate) fn observe_player_animation(on: bool) {
    OBSERVE_PLAYER_ANIM.store(on, Ordering::Release);
    LAST_PLAYER_ANIM.store(-1, Ordering::Release);
    LAST_TIME_ACT_ANIM.store(-1, Ordering::Release);
    log::info!("gift: observe native player animation={on}");
}

pub(crate) fn tick_animation_observer() {
    if !OBSERVE_PLAYER_ANIM.load(Ordering::Acquire) {
        return;
    }
    let Ok(world) = (unsafe { WorldChrMan::instance_mut() }) else {
        return;
    };
    let Some(player) = world.main_player.as_mut() else {
        return;
    };
    let Some(event) = event_mut(&mut player.chr_ins) else {
        return;
    };
    let id = event.request_animation_id;
    let previous = LAST_PLAYER_ANIM.swap(id, Ordering::AcqRel);
    if id > 0 && id != previous {
        log::info!("gift: native player animation request={id}");
    }
    let Some(time_act) = time_act_mut(&mut player.chr_ins) else {
        return;
    };
    let index = (time_act.read_idx as usize) % time_act.anim_queue.len();
    let current = &time_act.anim_queue[index];
    let anim_id = current.anim_id;
    let previous = LAST_TIME_ACT_ANIM.swap(anim_id, Ordering::AcqRel);
    if anim_id > 0 && anim_id != previous {
        log::info!(
            "gift: native player time_act anim={anim_id} play_time={:.2} length={:.2} index={index}",
            current.play_time,
            current.anim_length
        );
    }
}

/// 把一件装备交给离玩家最近的在场队友：改档案 → 写回 profile → 立即注入。
///
/// 落点和 F12 一致：武器 → 右手 1，防具按类别 → 12..15，护符 → 17。
/// 只改**档案**（auto_apply 每 15 帧按档案重写克隆体，直写 ChrAsm 会被覆盖回去）。
fn give_to_slot(slot: usize, item_id: u32, source: &str) -> Result<String, String> {
    let world = unsafe { WorldChrMan::instance_mut() }.map_err(|_| "no WorldChrMan")?;
    // 装备就落在玩家脚边，按**玩家位置**选最近队友。
    // 不能用落地坐标：玩家放完会跑远，按落地算会把队友判成上百米外（实测 112.8m 被拒）。
    let anchor = world
        .main_player
        .as_ref()
        .and_then(|p| world_pos(&p.chr_ins))
        .ok_or("no player position")?;

    // 最近的在场队友。计数口径和 auto_apply_clones 一致（team 47 + PlayerIns），
    // 这样 clone 序号 → roster 号位 → profile 的映射不会错位。
    let mut best: Option<(usize, f32)> = None;
    let mut n = 0usize;
    for chr in world.summon_buddy_chr_set.characters() {
        if chr.team_type != 47 {
            continue;
        }
        if chr.as_subclass_mut::<PlayerIns>().is_none() {
            continue;
        }
        let index = n;
        n += 1;
        let Some(pos) = world_pos(chr) else {
            continue;
        };
        let d = dist3(pos, anchor);
        if best.map(|(_, best_d)| d < best_d).unwrap_or(true) {
            best = Some((index, d));
        }
    }
    let (clone_index, dist) = best.ok_or("no companion in the field")?;
    if dist > max_distance() {
        return Err(format!(
            "nearest companion is {dist:.1}m away (> {:.0}m)",
            max_distance()
        ));
    }

    let mut profiles = crate::clone_profiles();
    if profiles.is_empty() {
        return Err("no clone profiles loaded".into());
    }
    let roster_slot = roster::slot_for_clone(clone_index, profiles.len());
    if roster_slot < 0 {
        return Err(format!("clone {clone_index} has no roster slot"));
    }
    let profile_index = (roster_slot as usize) % profiles.len();

    let old = profiles[profile_index].equipment_param_ids[slot];
    profiles[profile_index].equipment_param_ids[slot] = item_id as i32;
    let name = profiles[profile_index].name.clone();

    // 原始快照同步：F12「恢复档案原样」不应把这次交付冲掉（和队友 AI 写回同款处理）。
    if let Ok(mut originals) = crate::ORIGINAL_PROFILES.lock() {
        if let Some(p) = originals.get_mut(profile_index) {
            p.equipment_param_ids[slot] = item_id as i32;
        }
    }

    let write_profile = WRITE_PROFILE.load(Ordering::Acquire);
    let mut written = false;
    if write_profile {
        let paths = crate::profile_paths();
        match paths.get(profile_index).cloned().flatten() {
            Some(path) => match crate::save_profile(&path, &profiles[profile_index]) {
                Ok(()) => written = true,
                Err(err) => log::warn!("gift: write '{path}' failed: {err}"),
            },
            None => log::warn!("gift: profile {profile_index} has no source path; kept in memory only"),
        }
    }

    *crate::CLONE_PROFILES.lock().map_err(|_| "profile lock")? = profiles;
    crate::apply_to_clones(false)?;

    let animation_id = PICKUP_ANIM_ID.load(Ordering::Acquire);
    let mut animation = "off".to_string();
    if animation_id > 0 {
        match request_animation(world, clone_index, animation_id) {
            Ok(previous) => animation = format!("{animation_id} (previous={previous})"),
            Err(err) => {
                animation = "skipped".into();
                log::warn!("gift: pickup animation for clone {clone_index} skipped: {err}");
            }
        }
    }

    Ok(format!(
        "gift[{source}]: item {item_id} -> slot {slot} of '{name}' (clone {clone_index}, {dist:.1}m, was {old}, write_back={written}, animation={animation})"
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use eldenring::cs::GaitemCategory;

    fn handle(selector: u32) -> GaitemHandle {
        GaitemHandle::from_parts(selector, GaitemCategory::Weapon)
    }

    fn entry(item_id: u32) -> Entry {
        Entry {
            item_id,
            category: ItemCategory::Weapon,
            quantity: 1,
        }
    }

    fn snap(items: &[(u32, u32)]) -> Snapshot {
        items
            .iter()
            .map(|(selector, id)| (handle(*selector), entry(*id)))
            .collect()
    }

    #[test]
    fn plain_drop_is_reported_once() {
        let prev = snap(&[(1, 30080000), (2, 30090000)]);
        let cur = snap(&[(2, 30090000)]);
        let out = removals(&prev, &cur, None, None);
        assert_eq!(out.len(), 1);
        assert_eq!(out[0].item_id, 30080000);
    }

    #[test]
    fn quantity_decrease_counts() {
        let prev = snap(&[(1, 30080000)]);
        let mut cur = prev.clone();
        cur.get_mut(&handle(1)).unwrap().quantity = 0;
        // quantity 0 但条目还在 = 减少
        let out = removals(&prev, &cur, None, None);
        assert_eq!(out.len(), 1);
    }

    #[test]
    fn storing_in_box_is_ignored() {
        let prev = snap(&[(1, 30080000)]);
        let cur = snap(&[]);
        let prev_storage = Snapshot::new();
        let storage = snap(&[(9, 30080000)]);
        assert!(removals(&prev, &cur, Some(&prev_storage), Some(&storage)).is_empty());
    }

    #[test]
    fn drop_still_counts_when_box_already_has_same_item() {
        let prev = snap(&[(1, 30080000)]);
        let cur = snap(&[]);
        // 仓库里**本来就**有一把同款：这一拍仓库没有新进，不能当成存仓库。
        let prev_storage = snap(&[(9, 30080000)]);
        let storage = prev_storage.clone();
        let out = removals(&prev, &cur, Some(&prev_storage), Some(&storage));
        assert_eq!(out.len(), 1);
    }

    #[test]
    fn upgrading_at_smith_is_ignored() {
        let prev = snap(&[(1, 30080000)]);
        let cur = snap(&[(1, 30080001)]);
        assert!(removals(&prev, &cur, None, None).is_empty());
    }

    #[test]
    fn unrelated_new_item_does_not_mask_drop() {
        let prev = snap(&[(1, 30080000)]);
        let cur = snap(&[(2, 41000000)]);
        let out = removals(&prev, &cur, None, None);
        assert_eq!(out.len(), 1);
        assert_eq!(out[0].item_id, 30080000);
    }

    #[test]
    fn upgrade_rule_needs_same_base() {
        assert!(is_upgrade(
            (ItemCategory::Weapon, 30080000),
            (ItemCategory::Weapon, 30080001)
        ));
        assert!(!is_upgrade(
            (ItemCategory::Weapon, 30080000),
            (ItemCategory::Weapon, 30090000)
        ));
        assert!(!is_upgrade(
            (ItemCategory::Weapon, 30080001),
            (ItemCategory::Weapon, 30080000)
        ));
    }
}
