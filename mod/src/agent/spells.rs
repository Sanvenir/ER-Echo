//! Read-only spell capabilities for the current summon. Re-evaluate the
//! same facts on dispatch, since casting and changing gear invalidate a list.
use super::*;
use eldenring::cs::{EquipParamWeapon, Magic, PlayerGameData, PlayerIns, SoloParamRepository};

// The game stores 14 entries, but this protocol addresses 12 memory slots.
const SLOTS: usize = 12;

#[derive(Clone, Copy, Debug)]
pub(super) struct Spell {
    pub(super) id: i32,
    pub(super) slot: usize,
    pub(super) kind: &'static str,
    pub(super) fp_cost: i32,
    pub(super) range_m: f32,
}

// Match both the memorized ID and the live spell's casting school and primary
// effect/projectile. Convergence uses the alternate projectile for Lightning
// Spear. Ranges are conservative command limits, not spell damage radii.
fn recipe(id: i32, school: u8, effect: i32) -> (&'static str, u8) {
    match (id, school, effect) {
        (6421..=6424, 1, _) if effect == 10_000_000 + id * 100 => ("heal", 3),
        (6050, 1, 1_605_000) | (6600, 1, 10_660_000) => ("buff", 0),
        (4000, 0, 10_400_000) => ("sorcery", 20),
        (6010, 1, 10_601_000) => ("incantation", 12),
        (6900, 1, 10_690_000 | 10_690_050) => ("incantation", 20),
        _ => ("unsupported", 0),
    }
}

#[derive(Clone, Copy, Default)]
struct Catalyst {
    equipped: bool,
    usable: bool,
}

fn catalysts(repo: &SoloParamRepository, pgd: &PlayerGameData, hands: &[i32]) -> [Catalyst; 2] {
    let mut result = [Catalyst::default(); 2];
    for &id in hands {
        if id <= 0 || id == 110_000 {
            continue;
        }
        // Strip the reinforcement level, preserving the affinity.
        let Some(row) = repo.get::<EquipParamWeapon>((id / 100 * 100) as u32) else {
            continue;
        };
        let usable = pgd.effective_strength >= u32::from(row.proper_strength())
            && pgd.effective_dexterity >= u32::from(row.proper_agility())
            && pgd.effective_intelligence >= u32::from(row.proper_magic())
            && pgd.effective_faith >= u32::from(row.proper_faith())
            && pgd.effective_arcane >= u32::from(row.proper_luck());
        for (tool, matches) in result
            .iter_mut()
            .zip([row.enable_magic(), row.enable_miracle()])
        {
            if matches {
                tool.equipped = true;
                tool.usable |= usable;
            }
        }
    }
    result
}

fn reason(spell: Spell, stats_ok: bool, tool: Catalyst, fp: i32) -> &'static str {
    if spell.kind == "unsupported" {
        "unsupported"
    } else if !stats_ok || (tool.equipped && !tool.usable) {
        "requirements"
    } else if !tool.equipped {
        "no_catalyst"
    } else if fp < spell.fp_cost {
        // Rules can wait for FP only when every other prerequisite is met.
        "no_fp"
    } else {
        "ready"
    }
}

fn inspect(chr: &ChrIns, only: Option<i32>) -> Option<Vec<(Spell, &'static str)>> {
    let player = <&PlayerIns>::try_from(chr).ok()?;
    // Called on the game thread for a resolved actor. No game pointer escapes.
    let pgd = unsafe { player.player_game_data.as_ref() };
    let memory = unsafe { crate::ai::snapshot(pgd) };
    if memory.ptr == 0 {
        return None;
    }
    let fp = vitals(chr)?.2;
    let repo = unsafe { SoloParamRepository::instance() }.ok()?;
    let hands = &player.chr_asm.as_ref().equipment_param_ids[..crate::kit::HAND_SLOTS];
    let tools = catalysts(repo, pgd, hands);
    let mut rows = Vec::new();
    for (slot, entry) in memory.slots.iter().take(SLOTS).enumerate() {
        let id = entry.id;
        if id <= 0 || only.is_some_and(|wanted| wanted != id) {
            continue;
        }
        let row = repo.get::<Magic>(id as u32);
        let fp_cost = row.map_or(0, |r| i32::from(r.mp()).max(0));
        let (kind, range) = row
            .filter(|r| {
                r.mp() >= 0
                    && r.slot_length() == 1
                    && !r.disable_offline()
                    && entry.charges != 0
                    && slot < memory.effective_unlocked as usize
            })
            .map(|r| recipe(id, r.ez_state_behavior_type(), r.ref_id1()))
            .unwrap_or(("unsupported", 0));
        let spell = Spell {
            id,
            slot,
            kind,
            fp_cost,
            range_m: f32::from(range),
        };
        let stats_ok = row.is_some_and(|r| crate::ai::meets_requirements(pgd, r));
        let tool = tools[usize::from(kind != "sorcery")];
        rows.push((spell, reason(spell, stats_ok, tool, fp)));
    }
    Some(rows)
}

pub(super) fn list(chr: &ChrIns) -> Vec<Value> {
    inspect(chr, None)
        .unwrap_or_default()
        .into_iter()
        .map(|(s, why)| {
            json!({"spell_id":s.id, "slot":s.slot, "kind":s.kind, "fp_cost":s.fp_cost,
               "range_m":s.range_m as u8, "reason":why})
        })
        .collect()
}

fn authorize(spell: Spell, why: &'static str, aim: &str) -> Result<Spell, &'static str> {
    if why == "unsupported" {
        return Err(why);
    }
    if !matches!(
        (spell.kind, aim),
        ("heal", "player" | "self") | ("buff", "self") | ("sorcery" | "incantation", "enemy")
    ) {
        return Err("wrong_target");
    }
    if why != "ready" {
        return Err(why);
    }
    Ok(spell)
}

fn select(rows: Vec<(Spell, &'static str)>, aim: &str) -> Result<Spell, &'static str> {
    // A duplicate in an exhausted or locked slot must not hide a usable one,
    // including when a healing rule needs to wait for FP.
    let (spell, why) = rows
        .into_iter()
        .min_by_key(|(_, why)| (*why == "unsupported", *why != "ready"))
        .ok_or("not_equipped")?;
    authorize(spell, why, aim)
}

pub(super) fn check(chr: &ChrIns, id: i32, aim: &str) -> Result<Spell, &'static str> {
    select(inspect(chr, Some(id)).ok_or("unavailable")?, aim)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample(kind: &'static str) -> Spell {
        Spell {
            id: 6422,
            slot: 1,
            kind,
            fp_cost: 45,
            range_m: 3.,
        }
    }

    #[test]
    fn only_recognized_live_recipes_are_addressable() {
        for id in 6421..=6424 {
            assert_eq!(recipe(id, 1, 10_000_000 + id * 100), ("heal", 3));
        }
        for effect in [10_690_000, 10_690_050] {
            assert_eq!(recipe(6900, 1, effect), ("incantation", 20));
        }
        assert_eq!(recipe(6010, 1, 10_601_000), ("incantation", 12));
        assert_eq!(recipe(4000, 0, 10_400_000), ("sorcery", 20));
        assert_eq!(recipe(6600, 1, 10_660_000), ("buff", 0));
        assert_eq!(recipe(6050, 1, 1_605_000), ("buff", 0));
        for (id, school, effect) in [
            (6420, 1, 10_642_000),
            (4000, 1, 10_400_000),
            (6050, 1, 0),
            (2_006_670, 1, 1_605_000),
            (i32::MAX, 1, 0),
        ] {
            assert_eq!(recipe(id, school, effect), ("unsupported", 0));
        }
    }

    #[test]
    fn requirements_and_target_validity_precede_waiting_for_fp() {
        let spell = sample("heal");
        let mut tool = Catalyst::default();
        assert_eq!(reason(spell, true, tool, 0), "no_catalyst");
        tool.equipped = true;
        assert_eq!(reason(spell, true, tool, 0), "requirements");
        tool.usable = true;
        assert_eq!(reason(spell, false, tool, 0), "requirements");
        assert_eq!(reason(spell, true, tool, 44), "no_fp");
        assert_eq!(reason(spell, true, tool, 45), "ready");
        assert_eq!(
            authorize(spell, "no_fp", "enemy").unwrap_err(),
            "wrong_target"
        );
        assert_eq!(authorize(spell, "no_fp", "player").unwrap_err(), "no_fp");
        assert_eq!(
            authorize(sample("unsupported"), "unsupported", "player").unwrap_err(),
            "unsupported"
        );
    }

    #[test]
    fn missing_and_unusable_slots_are_distinct() {
        let unavailable = (sample("unsupported"), "unsupported");
        let valid = Spell {
            slot: 7,
            ..sample("heal")
        };
        assert_eq!(select(vec![], "player").unwrap_err(), "not_equipped");
        assert_eq!(
            select(vec![unavailable], "player").unwrap_err(),
            "unsupported"
        );
        assert_eq!(
            select(vec![unavailable, (valid, "no_fp")], "player").unwrap_err(),
            "no_fp"
        );
        assert_eq!(
            select(vec![unavailable, (valid, "ready")], "player")
                .unwrap()
                .slot,
            7
        );
    }

    #[test]
    fn scope_of_cast_is_not_inferred_from_the_requested_aim() {
        for (kind, allowed) in [
            ("heal", &["self", "player"][..]),
            ("buff", &["self"][..]),
            ("sorcery", &["enemy"][..]),
            ("incantation", &["enemy"][..]),
        ] {
            for aim in ["player", "self", "enemy", "all"] {
                assert_eq!(
                    authorize(sample(kind), "ready", aim).is_ok(),
                    allowed.contains(&aim)
                );
            }
        }
    }
}
