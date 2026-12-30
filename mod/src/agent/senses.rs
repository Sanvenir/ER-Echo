//! Game-thread observations. Handles stay private to the current world.
use super::*;
use eldenring::cs::{CSFeManImp, ChrLoadStatus, ChrUpdateType, EnemyIns, FieldInsType};

fn planar_heading(x: f32, z: f32) -> Option<f32> {
    if !x.is_finite() || !z.is_finite() || x.hypot(z) < 1.0e-4 {
        return None;
    }
    Some(x.atan2(z).to_degrees())
}

/// Same physics space as world_pos and the existing loot and healing goals.
/// Facing is model -Z. An absolute +Z heading is 0°, turning right is positive.
pub(super) fn heading(chr: &ChrIns) -> Option<f32> {
    let axis = chr.chr_ctrl.as_ref().physics_model_matrix.2;
    planar_heading(-axis.0, -axis.2)
}

pub(super) fn stamina(chr: &ChrIns) -> (Option<i32>, Option<i32>) {
    let Some(data) = (unsafe { chr.modules.as_ref().data.as_ptr().as_ref() }) else {
        return (None, None);
    };
    if data.max_stamina <= 0 {
        return (None, None);
    }
    // An action can temporarily put the internal pool into debt.
    (Some(data.stamina.max(0)), Some(data.max_stamina))
}

/// A matching live HUD bar is positive evidence. An inactive bar cannot
/// distinguish an ordinary enemy from a boss whose encounter has not begun.
pub(super) fn boss(chr: &ChrIns) -> Option<bool> {
    let fe = unsafe { CSFeManImp::instance() }.ok()?;
    fe.boss_health_displays
        .iter()
        .any(|entry| {
            entry.fmg_id > 0
                && !entry.field_ins_handle.is_empty()
                && entry.field_ins_handle == chr.field_ins_handle
        })
        .then_some(true)
}

fn other_character(owner: Handle, candidate: Handle) -> Option<Handle> {
    (candidate != owner && candidate.selector.field_ins_type() == Some(FieldInsType::Chr))
        .then_some(candidate)
}

/// The engine retains this handle. Compare adjacent samples and require a
/// fresh HP loss before attributing damage. Never use it to discover an enemy.
pub(super) fn attacker(chr: &ChrIns) -> Option<Handle> {
    other_character(chr.field_ins_handle, chr.last_hit_by)
}

/// HP can be zero during unloading. Require a live set entry for observations
/// about this instance, independently of whether its health is positive.
pub(super) fn loaded(chr: &ChrIns) -> bool {
    let entry = unsafe { chr.chr_set_entry.as_ref() };
    matches!(
        entry.chr_load_status,
        ChrLoadStatus::Active | ChrLoadStatus::ReadyForActivation
    ) && entry.chr_ins.is_some_and(|p| std::ptr::eq(p.as_ptr(), chr))
        && !chr.debug_flags.character_disabled()
}

// In 1.17.2 the offline patrol reports (4, 4) even during combat. The
// binding's names alone do not distinguish these NPCs from unloaded ones.
fn ai_entry(status: ChrLoadStatus, update: ChrUpdateType) -> bool {
    matches!(
        (status, update),
        (
            ChrLoadStatus::Active | ChrLoadStatus::ReadyForActivation,
            ChrUpdateType::Local
        ) | (ChrLoadStatus::ReadyForActivation, ChrUpdateType::Remote)
    )
}

/// Read the AI's selected enemy only for active NPCs. The target can
/// be remembered behind cover, so this alone is not evidence of visibility.
pub(super) fn threatening(chr: &ChrIns) -> Option<Handle> {
    let entry = unsafe { chr.chr_set_entry.as_ref() };
    if !loaded(chr)
        || !ai_entry(entry.chr_load_status, entry.chr_update_type)
        || !chr.chr_flags1c8.is_active()
        || chr.debug_flags.disabled_updates()
    {
        return None;
    }
    let enemy = <&EnemyIns>::try_from(chr).ok()?;
    if enemy.com_manipulator == 0 || enemy.npc_think_param <= 0 {
        return None;
    }
    let target = crate::companion_command::focus_target::current_enemy(chr)?;
    other_character(chr.field_ins_handle, target)
}

#[cfg(test)]
mod tests {
    use super::*;
    use eldenring::cs::{BlockId, FieldInsSelector};

    #[test]
    fn offline_patrol_state_is_eligible_but_unloading_is_never_evidence() {
        assert!(ai_entry(
            ChrLoadStatus::ReadyForActivation,
            ChrUpdateType::Remote
        ));
        assert!(ai_entry(ChrLoadStatus::Active, ChrUpdateType::Local));
        for kind in [ChrUpdateType::Local, ChrUpdateType::Remote] {
            assert!(!ai_entry(ChrLoadStatus::Unloading, kind));
            assert!(!ai_entry(ChrLoadStatus::Unloaded, kind));
        }
    }

    #[test]
    fn heading_is_clockwise_and_undefined_for_vertical_or_bad_axes() {
        assert_eq!(planar_heading(0., 1.), Some(0.));
        assert_eq!(planar_heading(1., 0.), Some(90.));
        assert_eq!(planar_heading(-1., 0.), Some(-90.));
        assert_eq!(planar_heading(0., 0.), None);
        assert_eq!(planar_heading(f32::NAN, 1.), None);
        assert_eq!(planar_heading(1., f32::INFINITY), None);
    }

    #[test]
    fn only_another_character_can_be_the_source() {
        let handle = |kind, index| Handle {
            selector: FieldInsSelector::from_parts(kind, 1, index),
            block_id: BlockId(0),
        };
        let player = handle(FieldInsType::Chr, 1);
        let other = handle(FieldInsType::Chr, 2);
        assert_eq!(other_character(player, other), Some(other));
        assert_eq!(other_character(player, player), None);
        assert_eq!(
            other_character(player, handle(FieldInsType::Bullet, 2)),
            None
        );
        assert_eq!(other_character(player, handle(FieldInsType::Hit, 2)), None);
    }
}
