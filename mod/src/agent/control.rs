//! Keep AI ownership and permission to fight separate. An idle actor can
//! defend itself without reopening looting, roaming or automatic support.
use super::*;
use eldenring::cs::ChrInsExt;

// Both editions have identical neutral 0.1 s signals here. Lua renews
// its own short timer so a missing release cannot leave an actor frozen.
const TAKE: i32 = 13718;
const DEFEND: i32 = 13703;
const RELEASE: i32 = 13719;
static OWNED: Mutex<Vec<(Spawn, usize, i32)>> = Mutex::new(Vec::new());

pub(crate) fn controlled(handle: Handle) -> bool {
    OWNED.lock().unwrap_or_else(|e| e.into_inner()).iter()
        .any(|(who, _, _)| who.0 == handle)
}

impl Session {
    pub(super) fn owns(&self, cfg: &Settings, slot: usize) -> bool {
        self.control == "ready" && cfg.slots.contains(&slot)
            && self.slot_mask.is_none_or(|mask| mask & (1 << slot) != 0)
    }

    pub(super) fn can_defend(&self, slot: usize, actor: &Target, _now: u64) -> bool {
        if self.cease.get(&slot).is_some_and(|(target, _)| target == actor)
            || self.formations.get(&slot).is_some_and(|f| f.moving(actor)) {
            return false;
        }
        // Waiting for a low-health trigger does not reserve a combat action.
        self.tasks.get(&slot).is_none_or(|task| {
            task.cast.as_ref().is_some_and(casting::Order::waiting_rule)
        })
    }
}

pub(super) fn sync(s: &Session, cfg: &Settings, frame: u64, now: u64) {
    let mut owned = OWNED.lock().unwrap_or_else(|e| e.into_inner());
    if owned.is_empty() && s.control != "ready" {
        return;
    }
    if crate::world_transition() {
        owned.clear();
        return;
    }
    let Ok(world) = (unsafe { WorldChrMan::instance() }) else {
        owned.clear();
        return;
    };
    owned.retain(|&(who, slot, _)| {
        if s.owns(cfg, slot) && s.actors.iter().any(|a|
            a.target.slot == slot && a.handle == who && a.hp > 0) {
            return true;
        }
        if let Some(chr) = resolve(world, who, slot) {
            chr.remove_speffect(TAKE);
            chr.remove_speffect(DEFEND);
            chr.apply_speffect(RELEASE, true);
        }
        log::info!("agent control: slot={slot} released");
        false
    });
    for a in &s.actors {
        let slot = a.target.slot;
        if a.hp <= 0 || !s.owns(cfg, slot) {
            continue;
        }
        let pulse = if s.can_defend(slot, &a.target, now) { DEFEND } else { TAKE };
        let previous = owned.iter_mut().find(|(who, n, _)| *who == a.handle && *n == slot);
        if previous.as_ref().is_some_and(|item| item.2 == pulse) && frame % 15 != 0 {
            continue;
        }
        if let Some(chr) = resolve(world, a.handle, slot) {
            if let Some((_, _, last)) = previous {
                if *last != pulse {
                    chr.remove_speffect(*last);
                    *last = pulse;
                    log::info!("agent control: slot={slot} native_combat={}", pulse == DEFEND);
                }
            } else {
                chr.remove_speffect(RELEASE);
                owned.push((a.handle, slot, pulse));
                log::info!("agent control: slot={slot} exclusive native_combat={}", pulse == DEFEND);
            }
            chr.apply_speffect(pulse, true);
        }
    }
}

pub(super) fn occupancy(chr: &ChrIns, task: Option<&Task>) -> &'static str {
    let actor = chr.field_ins_handle;
    if !companion_command::living(chr) { "dead" }
    else if !companion_command::grounded(chr) { "airborne" }
    else if crate::movement::menu_open() { "menu" }
    else if companion_command::active() { "player" }
    else if crate::autonomy::supporting(actor) { "healing" }
    else if crate::autonomy::retaliating(actor) { "retaliating" }
    else if crate::loot::actor_busy(actor) { "loot" }
    else if let Some(t) = task {
        if t.focus.is_some() { "focus" }
        else if t.position.is_some() { "position" }
        else if t.cast.is_some() { "spell" }
        else if t.gesture.is_some() { "gesture" }
        else { "recall" }
    }
    else if gesture::actor_busy(actor) { "gesture" }
    else if !gesture::clip(chr).is_some_and(|(clip, _)| gesture::locomotion(clip)) { "animation" }
    else { "free" }
}

pub(super) fn log_busy(slot: usize, chr: &ChrIns) {
    log::info!("agent busy: slot={slot} state={} clip={:?}", occupancy(chr, None),
        gesture::clip(chr).map(|clip| clip.0));
}

#[test]
fn cease_persists_but_does_not_transfer_to_a_new_actor_or_world() {
    let mut s = Session::default();
    let a = Target { slot: 2, actor_id: "A2".into() };
    let next = Target { slot: 2, actor_id: "A4".into() };
    assert!(s.can_defend(2, &a, 1));
    s.cease.insert(2, (a.clone(), "cease"));
    assert!(!s.can_defend(2, &a, 30_000));
    assert!(s.can_defend(2, &next, 2));
    assert!(!s.can_defend(2, &a, 300_001));
    s.change_world();
    assert!(s.cease.is_empty());
}
