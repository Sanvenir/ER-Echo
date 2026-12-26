//! 篝火菜单的队伍配置（人数 + 出场名单）。
//!
//! 菜单本身是原生 ESD（`t000001000` 的赐福对话菜单），通过事件标志或 DLL 内部动作传递选择。
//! 这里保存配置、把「第 i 个克隆体用哪个档案」算出来，并把人数
//! 落到 `BuddyParam.trigger_sp_effect_id` 上，超出所选人数的号位不参与召唤。

use fromsoftware_shared::FromStatic;
use serde::{Deserialize, Deserializer, Serialize};
use std::path::PathBuf;
use std::sync::Mutex;

pub const MAX_SLOTS: usize = 10;
const DEFAULT_COUNT: usize = 3;
const ROSTER_FILE: &str = "er_echo_roster.json";
static ARCHIVE_ROSTER: Mutex<Option<PathBuf>> = Mutex::new(None);

pub fn set_archive_file(path: &str) {
    *ARCHIVE_ROSTER.lock().unwrap() = Some(path.into());
}

pub(crate) fn archive_file() -> Option<PathBuf> {
    ARCHIVE_ROSTER.lock().ok()?.clone()
}

fn roster_file() -> PathBuf {
    archive_file().unwrap_or_else(|| ROSTER_FILE.into())
}

/// 菜单 → DLL 的事件标志（ESD 只置位，DLL 读完立刻清零）。
///
/// 必须用**真实存在的事件标志组**：`CSEventFlagMan` 只认识
/// `flag_block_descriptors` 里有的 group（group = id / 1000）。
/// 之前用的 69031xxx（group 69031）超出范围，`set/get` 静默失败，
/// 菜单点了等于没点。6700 段是社区常用的自定义菜单标志（Chat-with-Melina
/// 用 6700-6703）。旧版前三个席位的编号必须保留以支持根菜单 ESD。
/// 新增号位使用 DLL 内部动作编号，只由菜单回调发送，不读写存档的事件标志。
pub const LOCAL_ACTION: u32 = 0x10000;
pub const FLAG_COUNT_0: u32 = 6720;
pub const FLAG_COUNT_1: u32 = 6721;
pub const FLAG_COUNT_2: u32 = 6722;
pub const FLAG_COUNT_3: u32 = 6723;
pub const FLAG_SLOT: [u32; MAX_SLOTS] = [
    6724, 6725, 6726,
    LOCAL_ACTION, LOCAL_ACTION + 1, LOCAL_ACTION + 2, LOCAL_ACTION + 3,
    LOCAL_ACTION + 4, LOCAL_ACTION + 5, LOCAL_ACTION + 6,
];
pub const FLAG_APPLY: u32 = 6727;
/// 赐福列表里的「队伍人数」项：从 0 循环到 MAX_SLOTS。
pub const FLAG_COUNT_CYCLE: u32 = 6728;
/// 「友伤」开关项：点一次开/关。
pub const FLAG_FRIENDLY_FIRE: u32 = 6729;
pub const FLAG_INSTANT_RECOVERY: u32 = 6739;
/// 三级菜单「队友 AI」：每个号位一个，点一次切到下一个预设。
pub const FLAG_AI_SLOT: [u32; MAX_SLOTS] = [
    6730, 6731, 6732,
    LOCAL_ACTION + 10, LOCAL_ACTION + 11, LOCAL_ACTION + 12, LOCAL_ACTION + 13,
    LOCAL_ACTION + 14, LOCAL_ACTION + 15, LOCAL_ACTION + 16,
];

#[derive(Clone, Copy, Debug)]
pub enum LoadoutAction {
    ResetEquipment,
    CopyMagic,
    CopyWeapons,
    CopyEquipment,
}

impl LoadoutAction {
    pub const ALL: [Self; 4] = [
        Self::ResetEquipment, Self::CopyMagic, Self::CopyWeapons, Self::CopyEquipment,
    ];

    pub fn flag(self, slot: usize) -> u32 {
        let (base, index) = if slot < 3 { (6760, slot) } else { (LOCAL_ACTION + 20, slot - 3) };
        base + (index * Self::ALL.len()) as u32 + self as u32
    }
}

const PARTY_FLAGS: [u32; 8] = [
    FLAG_COUNT_0,
    FLAG_COUNT_1,
    FLAG_COUNT_2,
    FLAG_COUNT_3,
    FLAG_APPLY,
    FLAG_COUNT_CYCLE,
    FLAG_FRIENDLY_FIRE,
    FLAG_INSTANT_RECOVERY,
];

#[derive(Clone, Copy, Debug, Default, Serialize, Deserialize)]
#[serde(default)]
pub struct Loadout {
    pub equipment: [Option<i32>; crate::profile::SLOT_COUNT],
    pub magic: Option<[i32; crate::ai::MAGIC_SLOTS]>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Roster {
    pub v: u32,
    /// 出场人数 0..=MAX_SLOTS（0 = 不召唤）
    pub count: u8,
    /// 每个位置用 `CLONE_PROFILES` 里的第几个档案；-1 = 空
    #[serde(deserialize_with = "read_slots")]
    pub slots: [i32; MAX_SLOTS],
    /// 玩家与同伴互相能打中（赐福菜单「友伤」项，持久化到这里）
    #[serde(default)]
    pub friendly_fire: bool,
    #[serde(default)]
    pub instant_recovery: bool,
    #[serde(default, deserialize_with = "read_per_slot")]
    pub loadouts: [Loadout; MAX_SLOTS],
    /// 所用档案的来源，避免在原版/法魂版共用 roster 时混用装备参数。
    #[serde(default, deserialize_with = "read_per_slot")]
    loadout_sources: [Option<String>; MAX_SLOTS],
    #[serde(skip)]
    temporary_sources: [Option<String>; MAX_SLOTS],
    #[serde(skip)]
    temporary_equipment: [[Option<i32>; crate::profile::SLOT_COUNT]; MAX_SLOTS],
    #[serde(skip)]
    setup_revision: Option<String>,
}

// A version-1 file can contain three saved slots. Serde's fixed-array
// deserializer rejects those files, causing init() to overwrite the party.
fn read_per_slot<'de, D, T>(deserializer: D) -> Result<[T; MAX_SLOTS], D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de> + Default,
{
    let mut values = Vec::<T>::deserialize(deserializer)?.into_iter();
    Ok(std::array::from_fn(|_| values.next().unwrap_or_default()))
}

fn read_slots<'de, D: Deserializer<'de>>(deserializer: D) -> Result<[i32; MAX_SLOTS], D::Error> {
    // None becomes an empty slot. Zero is an explicit assignment to profile 0.
    let slots: [Option<i32>; MAX_SLOTS] = read_per_slot(deserializer)?;
    Ok(slots.map(|slot| slot.unwrap_or(-1)))
}

impl Default for Roster {
    fn default() -> Self {
        Self {
            v: 1,
            count: 0,
            slots: [-1; MAX_SLOTS],
            friendly_fire: false,
            instant_recovery: false,
            loadouts: Default::default(),
            loadout_sources: Default::default(),
            temporary_sources: Default::default(),
            temporary_equipment: Default::default(),
            setup_revision: None,
        }
    }
}

static ROSTER: Mutex<Option<Roster>> = Mutex::new(None);

fn normalize(mut r: Roster, profile_count: usize) -> Roster {
    r.v = 1;
    r.count = r.count.min(MAX_SLOTS as u8);
    // A missing profile directory tells us nothing about the saved indices.
    // The player can still persist friendly fire or recovery from this menu.
    if profile_count == 0 {
        return r;
    }
    for (i, slot) in r.slots.iter_mut().enumerate() {
        if *slot < 0 || *slot as usize >= profile_count {
            *slot = -1;
            r.loadouts[i] = Loadout::default();
            r.loadout_sources[i] = None;
            r.temporary_sources[i] = None;
            r.temporary_equipment[i].fill(None);
        }
    }
    // Fill newly activated slots in roster order, cycling if fewer profiles are available.
    for i in 0..r.count as usize {
        if r.slots[i] < 0 {
            r.slots[i] = (i % profile_count) as i32;
        }
    }
    r
}

/// 读 roster，同时告诉调用方「文件里有没有写过 `friendly_fire`」。
///
/// 旧版本的 `er_echo_roster.json` 没有这个字段；这时应该用 ini 里的默认值，
/// 而不是把 serde 的 `false` 当成玩家显式关掉了友伤。
fn load_file_with_meta(revision: &Option<String>) -> Option<(Roster, bool)> {
    let path = roster_file();
    if let Some(pending) = crate::storage::pending_roster(&path, revision) {
        return Some((pending, true));
    }
    let text = std::fs::read_to_string(path).ok()?;
    let value: serde_json::Value = serde_json::from_str(text.trim_start_matches('\u{feff}')).ok()?;
    let has_field = value.get("friendly_fire").is_some();
    let roster = serde_json::from_value(value).ok()?;
    Some((roster, has_field))
}

pub fn save_file(r: &Roster) {
    if let Err(err) = write_file(r) {
        log::warn!("roster: {err}");
    }
}

fn write_file(r: &Roster) -> Result<(), String> {
    crate::storage::save(&roster_file(),
                         crate::storage::Save::Roster(Box::new(r.clone()), r.setup_revision.clone()))
}

/// 启动时初始化：有 `er_echo_roster.json` 就用它，否则按 ini 档案数生成默认值。
///
/// `default_friendly_fire` 只在**没有 roster 文件**或旧文件里没有该字段时生效；
/// 文件里已有开关状态时以文件为准（玩家在赐福菜单里点过的状态不会被 ini 每次启动覆盖）。
pub fn init(profile_count: usize, default_friendly_fire: bool, setup_revision: Option<String>) -> Roster {
    let loaded = load_file_with_meta(&setup_revision);
    let has_friendly_field = loaded.as_ref().map(|(_, has)| *has).unwrap_or(false);
    let mut r = loaded.map(|(r, _)| r).unwrap_or_else(|| Roster::new_party(profile_count));
    if !has_friendly_field {
        // 老 roster 文件没有这个字段：用 ini 的默认值补上并写回。
        r.friendly_fire = default_friendly_fire;
    }
    r.setup_revision = setup_revision;
    r = normalize(r, profile_count);
    // An empty import (e.g. a missing profile directory) isn't a request to
    // dismiss the party. Don't persist a synthetic zero or erase saved slots.
    if profile_count > 0 {
        save_file(&r);
    }
    if let Ok(mut g) = ROSTER.lock() {
        *g = Some(r.clone());
    }
    log::info!(
        "roster: count={} slots={:?} friendly_fire={} (profiles={profile_count})",
        r.count,
        r.slots,
        r.friendly_fire
    );
    r
}

pub fn get() -> Roster {
    ROSTER
        .lock()
        .ok()
        .and_then(|g| g.clone())
        .unwrap_or_default()
}

pub fn set_count(count: u8, profile_count: usize) {
    let mut r = get();
    r.count = count.min(MAX_SLOTS as u8);
    r = normalize(r, profile_count);
    save_file(&r);
    if let Ok(mut g) = ROSTER.lock() {
        *g = Some(r.clone());
    }
    log::info!("roster: count -> {} (slots={:?})", r.count, r.slots);
}

pub fn cycle_slot(slot: usize, profile_count: usize) -> i32 {
    if slot >= MAX_SLOTS || profile_count == 0 {
        return -1;
    }
    let mut r = get();
    let cur = r.slots[slot];
    let next = if cur < 0 || cur as usize + 1 >= profile_count {
        0
    } else {
        cur + 1
    };
    r.slots[slot] = next;
    if next != cur {
        r.loadouts[slot] = Loadout::default();
        r.loadout_sources[slot] = None;
        r.temporary_sources[slot] = None;
        r.temporary_equipment[slot].fill(None);
    }
    save_file(&r);
    if let Ok(mut g) = ROSTER.lock() {
        *g = Some(r.clone());
    }
    log::info!("roster: slot {} -> profile {} (slots={:?})", slot + 1, next, r.slots);
    next
}

pub fn edit_loadout(
    slot: usize,
    source: &str,
    equipment: impl IntoIterator<Item = (usize, i32)>,
    magic: Option<[i32; crate::ai::MAGIC_SLOTS]>,
    persist: bool,
) -> Result<(), String> {
    let mut state = ROSTER.lock().map_err(|_| "roster lock")?;
    let mut r = state.as_ref().ok_or("roster unavailable")?.clone();
    let loadout = r.loadouts.get_mut(slot).ok_or("invalid companion slot")?;
    let temporary = &mut r.temporary_equipment[slot];
    let temporary_matches = r.temporary_sources[slot].as_deref() == Some(source);
    if persist {
        if r.loadout_sources[slot].as_deref() != Some(source) {
            *loadout = Loadout::default();
            r.loadout_sources[slot] = Some(source.to_string());
        }
        for (index, id) in equipment {
            loadout.equipment[index] = Some(id);
            if temporary_matches {
                temporary[index] = None;
            }
        }
        if let Some(magic) = magic {
            loadout.magic = Some(magic);
        }
        write_file(&r)?;
    } else {
        if !temporary_matches {
            r.temporary_sources[slot] = Some(source.to_string());
            temporary.fill(None);
        }
        for (index, id) in equipment {
            temporary[index] = Some(id);
        }
    }
    *state = Some(r);
    Ok(())
}

impl Roster {
    fn new_party(profile_count: usize) -> Self {
        // With no candidates active_count() returns zero. If another option is
        // saved first, keep one slot ready for the first import.
        Self {
            count: profile_count.clamp(1, DEFAULT_COUNT) as u8,
            ..Self::default()
        }
    }

    pub fn loadout(&self, slot: usize, source: &str) -> Loadout {
        let mut loadout = if self.loadout_sources[slot].as_deref() == Some(source) {
            self.loadouts[slot]
        } else {
            Loadout::default()
        };
        if self.temporary_sources[slot].as_deref() == Some(source) {
            for (id, temporary) in loadout.equipment.iter_mut().zip(self.temporary_equipment[slot]) {
                if temporary.is_some() {
                    *id = temporary;
                }
            }
        }
        loadout
    }
}

/// 赐福菜单「友伤」项：翻转开关并持久化，返回新状态。
pub fn toggle_friendly_fire() -> bool {
    let mut r = get();
    r.friendly_fire = !r.friendly_fire;
    save_file(&r);
    if let Ok(mut g) = ROSTER.lock() {
        *g = Some(r.clone());
    }
    log::info!("roster: friendly_fire -> {}", r.friendly_fire);
    r.friendly_fire
}

pub fn recovery_settings() -> Option<(usize, bool)> {
    let roster = ROSTER.lock().ok()?;
    let roster = roster.as_ref()?;
    Some((roster.count as usize, roster.instant_recovery))
}

pub fn toggle_instant_recovery() -> bool {
    let mut roster = ROSTER.lock().unwrap_or_else(|e| e.into_inner());
    let state = roster.get_or_insert_with(Roster::default);
    state.instant_recovery = !state.instant_recovery;
    save_file(state);
    state.instant_recovery
}

/// 显式设置友伤开关（IPC 用），持久化。
pub fn set_friendly_fire(on: bool) {
    let mut r = get();
    if r.friendly_fire == on {
        return;
    }
    r.friendly_fire = on;
    save_file(&r);
    if let Ok(mut g) = ROSTER.lock() {
        *g = Some(r.clone());
    }
    log::info!("roster: friendly_fire -> {on}");
}

/// 第 `i` 个克隆体用哪个档案（`-1` = 没有可用档案）。
pub fn slot_for_clone(i: usize, profile_count: usize) -> i32 {
    if profile_count == 0 {
        return -1;
    }
    let Ok(guard) = ROSTER.lock() else { return -1 };
    let Some(r) = guard.as_ref() else { return -1 };
    if i >= r.count as usize || i >= MAX_SLOTS {
        return -1;
    }
    let slot = r.slots[i];
    if slot < 0 {
        (i % profile_count) as i32
    } else {
        (slot as usize % profile_count) as i32
    }
}

/// 当前实际要召唤几个。
pub fn active_count(profile_count: usize) -> usize {
    if profile_count == 0 {
        return 0;
    }
    ROSTER.lock().ok()
        .and_then(|guard| guard.as_ref().map(|r| r.count as usize))
        .unwrap_or(0)
        .min(MAX_SLOTS)
}

/// 清除菜单标志（上一局崩溃可能留下置位的标志）。
pub unsafe fn clear_flags() {
    crate::ezstate::take_local_action();
    if let Ok(man) = eldenring::cs::CSEventFlagMan::instance_mut() {
        for flag in menu_flags() {
            man.virtual_memory_flag.set_flag(flag, false);
        }
    }
}

/// 有任意一个菜单标志被置位 → 返回它（并清零）。
pub unsafe fn take_flag() -> Option<u32> {
    if let Some(action) = crate::ezstate::take_local_action() {
        return Some(action);
    }
    let man = eldenring::cs::CSEventFlagMan::instance_mut().ok()?;
    for flag in menu_flags() {
        if man.virtual_memory_flag.get_flag(flag) {
            man.virtual_memory_flag.set_flag(flag, false);
            return Some(flag);
        }
    }
    None
}

fn menu_flags() -> impl Iterator<Item = u32> {
    all_actions().filter(|&id| id < LOCAL_ACTION)
}

fn all_actions() -> impl Iterator<Item = u32> {
    PARTY_FLAGS.into_iter()
        .chain(FLAG_SLOT)
        .chain(FLAG_AI_SLOT)
        .chain((0..MAX_SLOTS).flat_map(|slot| {
            LoadoutAction::ALL.into_iter().map(move |action| action.flag(slot))
        }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn new_party_defaults_to_three_and_extra_slots_cycle_available_profiles() {
        for (available, count) in [(1, 1), (2, 2), (3, 3), (10, 3), (23, 3)] {
            let roster = normalize(Roster::new_party(available), available);
            assert_eq!(roster.count, count);
            assert!(roster.slots[count as usize..].iter().all(|i| *i == -1));
        }
        let mut roster = normalize(Roster::new_party(3), 3);
        roster.count = 11;
        let expanded = normalize(roster, 3);
        assert_eq!(expanded.count, 10);
        assert_eq!(expanded.slots, [0, 1, 2, 0, 1, 2, 0, 1, 2, 0]);
    }

    #[test]
    fn legacy_roster_retains_assignments_options_and_loadouts_when_expanded() {
        let mut equipment = [None; crate::profile::SLOT_COUNT];
        equipment[1] = Some(3100010);
        let original = serde_json::json!({
            "v": 1, "count": 2, "slots": [1, 0, 2],
            "friendly_fire": true, "instant_recovery": true,
            "loadouts": [{ "equipment": equipment }, {}, {}],
            "loadout_sources": ["old.json", null, null]
        });
        let mut roster = normalize(serde_json::from_value(original).unwrap(), 10);
        assert_eq!(roster.count, 2);
        assert!(roster.friendly_fire && roster.instant_recovery);
        assert_eq!(roster.slots, [1, 0, 2, -1, -1, -1, -1, -1, -1, -1]);
        roster.count = 10;
        roster = normalize(roster, 10);
        assert_eq!(roster.slots, [1, 0, 2, 3, 4, 5, 6, 7, 8, 9]);
        roster.loadouts[9].equipment[1] = Some(3030000);
        roster.loadout_sources[9] = Some("new.json".into());
        let reloaded: Roster = serde_json::from_value(serde_json::to_value(&roster).unwrap()).unwrap();
        assert_eq!(reloaded.loadout(0, "old.json").equipment, equipment);
        assert_eq!(reloaded.loadout(9, "new.json").equipment[1], Some(3030000));
    }

    #[test]
    fn menu_flags_are_unique_and_do_not_use_ai_or_loot_signals() {
        let flags: std::collections::HashSet<_> = all_actions().collect();
        assert_eq!(flags.len(), PARTY_FLAGS.len() + MAX_SLOTS * (2 + LoadoutAction::ALL.len()));
        assert_eq!(menu_flags().count(), 26);
        assert!(menu_flags().all(|id| matches!(id, 6720..=6732 | 6739 | 6760..=6771)));
    }

    #[test]
    fn an_empty_import_keeps_the_saved_party_for_the_next_load() {
        let mut roster: Roster =
            serde_json::from_str(r#"{"v":1,"count":2,"slots":[1,0,-1]}"#).unwrap();
        roster.loadout_sources[0] = Some("friend.json".into());
        roster.loadouts[0].equipment[1] = Some(3100010);
        let mut empty = normalize(roster, 0);
        empty.instant_recovery = true;
        let saved = serde_json::to_string(&empty).unwrap();
        let mut restored = normalize(serde_json::from_str(&saved).unwrap(), 2);
        assert_eq!(restored.count, 2);
        assert_eq!(restored.slots, [1, 0, -1, -1, -1, -1, -1, -1, -1, -1]);
        assert_eq!(restored.loadout(0, "friend.json").equipment[1], Some(3100010));
        restored.count = 0;
        assert_eq!(normalize(normalize(restored, 0), 2).count, 0);
    }

    #[test]
    fn saved_loadout_is_scoped_to_its_slot_and_profile_source() {
        let mut roster: Roster =
            serde_json::from_str(r#"{"v":1,"count":2,"slots":[0,0,-1]}"#).unwrap();
        assert_eq!(roster.loadout(0, "vanilla/profile.json").magic, None);
        roster.loadout_sources[0] = Some("vanilla/profile.json".into());
        roster.loadouts[0].magic = Some([-1; crate::ai::MAGIC_SLOTS]);
        roster.loadouts[0].equipment[3] = Some(3030000);
        roster.temporary_sources[0] = Some("vanilla/profile.json".into());
        roster.temporary_equipment[0][3] = Some(2020000);
        assert_eq!(roster.loadout(0, "vanilla/profile.json").equipment[3], Some(2020000));
        let restored: Roster = serde_json::from_str(&serde_json::to_string(&roster).unwrap()).unwrap();
        let saved = restored.loadout(0, "vanilla/profile.json");
        assert_eq!(saved.equipment[3], Some(3030000));
        assert_eq!(saved.magic, Some([-1; crate::ai::MAGIC_SLOTS]));
        assert_eq!(restored.loadout(0, "convergence/profile.json").equipment[3], None);
        assert_eq!(restored.loadout(1, "vanilla/profile.json").equipment[3], None);
    }
}
