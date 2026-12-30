use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{LazyLock, Mutex};

use eldenring::cs::{CSEventFlagMan, CSMenuManImp, WorldChrMan};
use fromsoftware_shared::FromStatic;

use crate::spirit;

static MENU_STOP: AtomicBool = AtomicBool::new(true);
static MENU_OPEN: AtomicBool = AtomicBool::new(false);
static INVENTORY_OPEN: AtomicBool = AtomicBool::new(false);
const AUTONOMY_MENU: u32 = 6751;
const START_UI: usize = 28;
const INVENTORY_UI: [usize; 2] = [31, 32];

#[derive(Default)]
struct State {
    // ChrIns 指针 -> 我们介入前 disabled_movement 的原值。
    frozen: HashMap<usize, bool>,
    active: bool,
}

static STATE: LazyLock<Mutex<State>> = LazyLock::new(|| Mutex::new(State::default()));

pub(crate) fn configure(menu_stop: bool) {
    MENU_STOP.store(menu_stop, Ordering::Release);
    log::info!("movement: stop in inventory={menu_stop}");
}

pub(crate) fn menu_open() -> bool {
    MENU_OPEN.load(Ordering::Acquire)
}

// Opening the start menu is how the player selects a gesture. Only the
// inventory actually freezes the party and interrupts an existing order.
pub(crate) fn inventory_open() -> bool {
    INVENTORY_OPEN.load(Ordering::Acquire)
}

fn item_menu_selected() -> bool {
    let Ok(menu) = (unsafe { CSMenuManImp::instance_mut() }) else {
        return false;
    };
    menu.player_menu_ctrl
        .selected_goods_item
        .as_valid()
        .is_some()
        || menu
            .player_menu_ctrl
            .selected_magic_item
            .as_valid()
            .is_some()
}

fn menu_visibility() -> (bool, bool) {
    let Ok(menu) = (unsafe { CSMenuManImp::instance() }) else {
        return (false, false);
    };
    let inventory = INVENTORY_UI.into_iter().any(|id| menu.ui_states[id].visible());
    (menu.ui_states[START_UI].visible() || inventory, inventory)
}

fn key(chr: &eldenring::cs::ChrIns) -> usize {
    chr as *const eldenring::cs::ChrIns as usize
}

fn restore(world: Option<&mut WorldChrMan>, reason: &str) {
    let Ok(mut st) = STATE.lock() else {
        return;
    };
    if st.frozen.is_empty() {
        st.active = false;
        return;
    }
    if let Some(world) = world {
        for chr in world.summon_buddy_chr_set.characters() {
            if let Some(original) = st.frozen.remove(&key(chr)) {
                chr.debug_flags.set_disabled_movement(original);
            }
        }
    }
    st.frozen.clear();
    if st.active {
        log::info!("movement: {reason}; companion movement restored");
    }
    st.active = false;
}

pub(crate) fn tick() {
    let (menu_open, inventory_open) = menu_visibility();
    MENU_OPEN.store(menu_open, Ordering::Release);
    INVENTORY_OPEN.store(inventory_open, Ordering::Release);
    if let Ok(flags) = unsafe { CSEventFlagMan::instance_mut() } {
        flags.virtual_memory_flag.set_flag(AUTONOMY_MENU, menu_open);
    }
    if !MENU_STOP.load(Ordering::Acquire)
        || !inventory_open
        || crate::SAFE_MODE.load(Ordering::Acquire)
        || crate::world_busy()
    {
        restore(unsafe { WorldChrMan::instance_mut() }.ok(), "inventory movement lock ended");
        return;
    }

    let Ok(world) = (unsafe { WorldChrMan::instance_mut() }) else {
        restore(None, "world unavailable");
        return;
    };
    let Ok(mut st) = STATE.lock() else {
        return;
    };
    let mut present = Vec::with_capacity(st.frozen.len());
    for chr in world.summon_buddy_chr_set.characters() {
        let id = key(chr);
        if !spirit::is_clone(chr) {
            if let Some(original) = st.frozen.remove(&id) {
                chr.debug_flags.set_disabled_movement(original);
            }
            continue;
        }
        present.push(id);
        st.frozen
            .entry(id)
            .or_insert_with(|| chr.debug_flags.disabled_movement());
        chr.debug_flags.set_disabled_movement(true);
    }
    st.frozen.retain(|id, _| present.contains(id));
    if !st.active {
        log::info!(
            "movement: inventory opened; movement stopped on {} companion(s)",
            st.frozen.len()
        );
    }
    st.active = true;
}

pub(crate) fn status() -> serde_json::Value {
    let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let (goods, magic, ui_states) = match unsafe { CSMenuManImp::instance_mut() } {
        Ok(menu) => (
            menu.player_menu_ctrl.selected_goods_item.into_inner(),
            menu.player_menu_ctrl.selected_magic_item.into_inner(),
            menu.ui_states
                .iter()
                .enumerate()
                .filter(|(_, state)| state.created() || state.visible())
                .map(|(id, state)| {
                    serde_json::json!({
                        "id": id,
                        "created": state.created(),
                        "visible": state.visible(),
                    })
                })
                .collect::<Vec<_>>(),
        ),
        Err(_) => (0, 0, Vec::new()),
    };
    serde_json::json!({
        "enabled": MENU_STOP.load(Ordering::Acquire),
        "menu_open": MENU_OPEN.load(Ordering::Acquire),
        "inventory_open": INVENTORY_OPEN.load(Ordering::Acquire),
        "item_selected": item_menu_selected(),
        "selected_goods_raw": goods,
        "selected_magic_raw": magic,
        "ui_states": ui_states,
        "active": st.active,
        "frozen": st.frozen.len(),
        "reduce_avoidance": crate::params::reduce_avoidance(),
    })
}
