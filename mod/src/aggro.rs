use std::collections::HashMap;
use std::sync::{LazyLock, Mutex};

use eldenring::cs::{ChrInsExt, FieldInsHandle, WorldChrMan};

use crate::{companion_command, roster, spirit};

// Native six-second target-priority bonus, with no damage or HP modifiers.
const ATTACKER_PRIORITY: i32 = 20011234;
// The pre-transform summon has a direct penalty. The mimic's 298010
// periodically applies the same penalty through 298011.
const ASH_PENALTIES: [i32; 3] = [298010, 298011, 296010];

#[derive(Clone, Copy)]
struct Hit {
    attacker: FieldInsHandle,
    hp: i32,
    max_hp: i32,
    frame: u64,
}

static HITS: LazyLock<Mutex<HashMap<FieldInsHandle, Hit>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));

impl Hit {
    fn fresh(&self, previous: &Self) -> bool {
        self.attacker != previous.attacker
            || (self.max_hp == previous.max_hp && self.hp < previous.hp)
    }
}

pub(super) fn tick(world: &mut WorldChrMan, frame: u64) {
    let mut party = [None; roster::MAX_SLOTS];
    for chr in world.summon_buddy_chr_set.characters() {
        if !companion_command::living(chr) {
            continue;
        }
        let Some(slot) = spirit::companion_slot(world, chr).and_then(|i| party.get_mut(i)) else {
            continue;
        };
        *slot = Some(chr.field_ins_handle);
        for id in ASH_PENALTIES {
            if chr.special_effect.entries().any(|e| e.param_id == id) {
                chr.remove_speffect(id);
            }
        }
    }
    let mut hits = HITS.lock().unwrap_or_else(|err| err.into_inner());
    let Some(player) = world
        .main_player
        .as_ref()
        .filter(|_| party.iter().any(Option::is_some))
    else {
        hits.clear();
        return;
    };

    let mut landed = [false; roster::MAX_SLOTS];
    for set in world.chr_sets.iter().flatten() {
        for target in set.characters() {
            if target.last_hit_by.is_empty()
                || target.team_type == player.chr_ins.team_type
                || matches!(target.team_type, 0 | 1 | 8 | 12 | 14 | 15 | 47)
            {
                continue;
            }
            let Some(slot) = party.iter().position(|h| *h == Some(target.last_hit_by)) else {
                continue;
            };
            let Some(data) = (unsafe { target.modules.as_ref().data.as_ptr().as_ref() }) else {
                continue;
            };
            if data.hp <= 0 || data.hp >= data.max_hp {
                continue;
            }
            let hit = Hit {
                attacker: target.last_hit_by,
                hp: data.hp,
                max_hp: data.max_hp,
                frame,
            };
            let previous = hits.insert(target.field_ins_handle, hit);
            landed[slot] |= previous.is_none_or(|old| hit.fresh(&old));
        }
    }
    hits.retain(|_, hit| hit.frame == frame);
    for (handle, hit) in party.into_iter().zip(landed) {
        if hit {
            if let Some(chr) = handle.and_then(|h| world.chr_ins_by_handle_mut(&h)) {
                chr.apply_speffect(ATTACKER_PRIORITY, true);
            }
        }
    }
}
