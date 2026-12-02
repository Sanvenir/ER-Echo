//! Record the player's gains for the profiles currently represented by living companions.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::Path;
use std::sync::{LazyLock, Mutex, OnceLock};

use eldenring::cs::{
    EquipParamGoods, EquipParamProtector, EquipParamWeapon, ItemCategory, ItemId, Magic,
    PlayerGameData, PlayerIns, SoloParamRepository, WorldChrMan,
};
use fromsoftware_shared::{FromStatic, Superclass};

type Inventory = HashMap<ItemId, u32>;

#[derive(Default)]
struct Reward {
    runes: u64,
    items: BTreeMap<String, BTreeSet<i32>>,
}

#[derive(Default)]
struct State {
    player: Option<(usize, [u16; 17])>,
    runes: Option<u32>,
    inventory: Option<Inventory>,
    pending: HashMap<String, Reward>,
}

static STATE: LazyLock<Mutex<State>> = LazyLock::new(|| Mutex::new(State::default()));
static ARCHIVE: OnceLock<String> = OnceLock::new();

pub(crate) fn enable(roster_path: &str) {
    let _ = ARCHIVE.set(roster_path.to_owned());
}

fn inventory(pgd: &PlayerGameData) -> Inventory {
    let mut result = Inventory::new();
    let carried = &pgd.equipment.equip_inventory_data;
    // Moving an item between inventory and chest leaves its total unchanged.
    for inv in std::iter::once(carried).chain(pgd.storage.as_ref().map(|storage| storage.as_ref()))
    {
        for entry in inv.items_data.items() {
            let quantity = result.entry(entry.item_id).or_default();
            *quantity = quantity.saturating_add(entry.quantity);
        }
    }
    result
}

fn equipment_kind(repo: &SoloParamRepository, item: ItemId) -> Option<(&'static str, i32)> {
    let id = item.param_id();
    let kind = match item.category() {
        ItemCategory::Weapon => {
            let row = repo
                .get::<EquipParamWeapon>(id)
                .or_else(|| repo.get::<EquipParamWeapon>(id / 100 * 100))?;
            if row.arrow_slot_equipable() {
                "arrow"
            } else if row.bolt_slot_equipable() {
                "bolt"
            } else {
                "weapon"
            }
        }
        ItemCategory::Protector => {
            let row = repo.get::<EquipParamProtector>(id)?;
            ["head", "chest", "arms", "legs"]
                .get(row.protector_category() as usize)
                .copied()?
        }
        ItemCategory::Accessory => "talisman",
        ItemCategory::Goods => {
            let goods = repo.get::<EquipParamGoods>(id)?;
            // Base-game and DLC sorceries and incantations.
            if !matches!(goods.goods_type(), 5 | 16 | 17 | 18) {
                return None;
            }
            repo.get::<Magic>(id)?;
            "spell"
        }
        _ => return None,
    };
    Some((kind, id as i32))
}

fn recipients(world: &WorldChrMan, paths: &[Option<String>], archive: &Path) -> BTreeSet<usize> {
    world
        .summon_buddy_chr_set
        .characters()
        .filter(|chr| chr.team_type == 47)
        .filter_map(|chr| chr.as_subclass::<PlayerIns>())
        .enumerate()
        .filter_map(|(slot, clone)| {
            // Enumerate before checking HP so a fallen companion does not shift the roster.
            let data = unsafe { clone.player_game_data.as_ref() };
            if data.current_hp == 0 || data.level == 0 {
                return None;
            }
            let index = usize::try_from(crate::roster::slot_for_clone(slot, paths.len())).ok()?;
            let path = Path::new(paths.get(index)?.as_deref()?);
            (path.parent() == archive.parent()).then_some(index)
        })
        .collect()
}

pub(crate) fn tick(frame: u64) {
    let Some(archive) = ARCHIVE.get() else { return };
    let Ok(mut state) = STATE.lock() else { return };
    let player = if crate::world_busy() {
        None
    } else {
        unsafe { WorldChrMan::instance() }
            .ok()
            .and_then(|world| world.main_player.as_ref().map(|player| (world, player)))
    };
    let mut observed_reward = false;
    if let Some((world, player)) = player {
        let pgd = unsafe { player.player_game_data.as_ref() };
        let key = (
            player.player_game_data.as_ptr() as usize,
            pgd.character_name,
        );
        if state.player != Some(key) {
            state.inventory = None;
            state.runes = None;
        }
        state.player = Some(key);
        let runes = state
            .runes
            .replace(pgd.rune_count)
            .map_or(0, |previous| pgd.rune_count.saturating_sub(previous));
        let mut equipment = Vec::new();
        if frame % 15 == 0 || state.inventory.is_none() {
            let current = inventory(pgd);
            if let (Some(previous), Some(repo)) =
                (state.inventory.as_ref(), unsafe { crate::params::repo() })
            {
                equipment.extend(current.iter().filter_map(|(&item, &count)| {
                    (count > previous.get(&item).copied().unwrap_or_default())
                        .then(|| equipment_kind(repo, item))
                        .flatten()
                }));
            }
            state.inventory = Some(current);
        }
        if runes > 0 || !equipment.is_empty() {
            let paths = crate::profile_paths();
            for index in recipients(world, &paths, Path::new(archive)) {
                let path = paths[index].as_ref().expect("recipient has a profile path");
                let reward = state.pending.entry(path.clone()).or_default();
                reward.runes = reward.runes.saturating_add(u64::from(runes));
                for (kind, id) in &equipment {
                    reward.items.entry((*kind).into()).or_default().insert(*id);
                }
                observed_reward = true;
            }
        }
    } else {
        state.player = None;
        state.runes = None;
        state.inventory = None;
    }
    if (observed_reward || frame % 15 == 0) && !state.pending.is_empty() {
        persist(&mut state.pending);
    }
}

fn persist(pending: &mut HashMap<String, Reward>) {
    let Ok(mut profiles) = crate::CLONE_PROFILES.lock() else {
        return;
    };
    let paths = crate::profile_paths();
    pending.retain(|path, reward| {
        let current = paths
            .iter()
            .position(|candidate| candidate.as_ref() == Some(path))
            .and_then(|index| profiles.get_mut(index));
        let mut updated = match current
            .as_deref()
            .cloned()
            .map_or_else(|| crate::profile::Profile::load(path), Ok)
        {
            Ok(profile) => profile,
            Err(err) => {
                log::warn!("progression: {err}");
                return true;
            }
        };
        updated.runes = updated.runes.saturating_add(reward.runes);
        let mut new_items = 0;
        for (kind, items) in &reward.items {
            let owned = updated.owned.entry(kind.clone()).or_default();
            let previous = owned.len();
            owned.extend(items);
            new_items += owned.len() - previous;
        }
        if reward.runes != 0 || new_items != 0 {
            if let Err(err) = crate::save_profile(path, &updated) {
                log::warn!("progression: {err}");
                return true;
            }
            log::info!(
                "progression: '{}' +{} runes, +{new_items} equipment/spell entries",
                updated.name,
                reward.runes
            );
        }
        if let Some(current) = current {
            *current = updated;
        }
        false
    });
}
