use eldenring::cs::{CSCam, CSCamera, CSFeManImp, ChrIns, FieldInsHandle, TagHudData, WorldChrMan};
use fromsoftware_shared::{F32Vector4, FromStatic};

use crate::{companion_command, roster, spirit};

// Positions consumed by the friendly Scaleform clips are in a 1920 x 1080 HUD space.
fn head_position(cam: &CSCam, chr: &ChrIns) -> Option<(i32, i32)> {
    let (x, y, z) = crate::world_pos(chr)?;
    let m = &cam.matrix;
    let delta = (x - m.3 .0, y + 2.1 - m.3 .1, z - m.3 .2);
    let dot = |v: &F32Vector4| delta.0 * v.0 + delta.1 * v.1 + delta.2 * v.2;
    let depth = dot(&m.2);
    if depth <= cam.near_plane.max(0.1) || depth > 60.0 {
        return None;
    }
    let height = depth * (cam.fov * 0.5).tan();
    let u = dot(&m.0) / (height * cam.aspect_ratio);
    let v = dot(&m.1) / height;
    if !(u.abs() <= 0.98 && v.abs() <= 0.97) {
        return None;
    }
    Some((((1.0 + u) * 960.0) as i32, ((1.0 - v) * 540.0) as i32))
}

struct CompanionTag<'a> {
    handle: FieldInsHandle,
    name: &'a str,
    hp: u32,
    max_hp: u32,
    head: Option<(i32, i32)>,
}

// Keep the native labels readable when several heads project to the
// same part of the screen. Anchor the lowest one and stack its neighbours above.
fn separate_nameplates(points: &mut [Option<(i32, i32)>; roster::MAX_SLOTS]) {
    const TAG_WIDTH: i32 = 160;
    const TAG_HEIGHT: i32 = 52;
    let mut order: [usize; roster::MAX_SLOTS] = std::array::from_fn(|i| i);
    order.sort_by_key(|&i| std::cmp::Reverse(points[i].map(|(_, y)| y)));
    for (at, &slot) in order.iter().enumerate() {
        let Some((x, mut y)) = points[slot] else {
            continue;
        };
        for &lower in &order[..at] {
            if let Some((px, py)) = points[lower] {
                if (x - px).abs() < TAG_WIDTH && (y - py).abs() < TAG_HEIGHT {
                    y = py - TAG_HEIGHT;
                }
            }
        }
        // At the top edge the side list still identifies this character.
        points[slot] = (y >= TAG_HEIGHT).then_some((x, y));
    }
}

impl CompanionTag<'_> {
    fn fill(&self, tag: &mut TagHudData, position: Option<(i32, i32)>) {
        tag.field_ins_handle = self.handle;
        tag.is_visible = true;
        tag.update_position = true;
        tag.is_not_on_screen = position.is_none();
        (tag.screen_pos_x, tag.screen_pos_y) = position.unwrap_or_default();
        tag.hp = self.hp;
        tag.hp_max_uncapped = self.max_hp;
        tag.hp_max_uncapped_difference = 0;
        tag.last_hp_value = self.hp;
        tag.last_damage_taken = 0;
        tag.role_name_color = 1;
        tag.has_rune_arc = false;
        tag.is_down_scaled = false;
        tag.chr_name.static_string = std::ptr::null();
        if tag.chr_name.allocated_string != self.name {
            let _ = tag.chr_name.allocated_string.assign_str(self.name);
        }
        tag.role_string.static_string = std::ptr::null();
        if !tag.role_string.allocated_string.is_empty() {
            let _ = tag.role_string.allocated_string.assign_str("");
        }
    }
}

pub(super) fn update(fe: &mut CSFeManImp, world: &WorldChrMan) {
    let Ok(profiles) = crate::CLONE_PROFILES.lock() else {
        return;
    };
    let camera = unsafe { CSCamera::instance() }.ok();
    let mut party = [const { None }; roster::MAX_SLOTS];
    for chr in world.summon_buddy_chr_set.characters() {
        if !companion_command::living(chr) {
            continue;
        }
        let Some(slot) = spirit::companion_slot(world, chr) else {
            continue;
        };
        let Some(row) = party.get_mut(slot) else {
            continue;
        };
        let Some(profile) = profiles.get(roster::slot_for_clone(slot, profiles.len()) as usize)
        else {
            continue;
        };
        let Some(stats) = (unsafe { chr.modules.as_ref().data.as_ptr().as_ref() }) else {
            continue;
        };
        *row = Some(CompanionTag {
            handle: chr.field_ins_handle,
            name: &profile.name,
            hp: stats.hp.max(0) as u32,
            max_hp: stats.max_hp.max(1) as u32,
            head: camera.and_then(|c| head_position(c.pers_cam_1.as_ref(), chr)),
        });
    }
    let count = party.iter().flatten().count();
    // The engine refreshes these entries every HUD frame. Reserve the side list
    // first, then use spare clips for onscreen heads. Keep real friend tags intact.
    let mut available = fe
        .friendly_chr_tag_displays
        .iter()
        .enumerate()
        .filter(|(_, entry)| entry.field_ins_handle.is_empty())
        .map(|(index, _)| index);
    if count == 0 || available.clone().count() < count {
        return;
    }
    let hud = &mut fe.frontend_values;
    for (ally, index) in party.iter().flatten().zip(&mut available) {
        ally.fill(&mut hud.friendly_chr_tag_data[index], None);
    }
    let mut heads = party
        .each_ref()
        .map(|ally| ally.as_ref().and_then(|a| a.head));
    separate_nameplates(&mut heads);
    for ((ally, head), index) in party
        .iter()
        .zip(heads)
        .filter_map(|(ally, pos)| ally.as_ref().zip(pos))
        .zip(available)
    {
        ally.fill(&mut hud.friendly_chr_tag_data[index], Some(head));
        crate::ui::mark_overhead_name(index);
    }
    let spirits = hud.summoned_spirit_ash_count as usize;
    if spirits > 0
        && hud.spirit_ash_display.get(..spirits).is_some_and(|rows| {
            rows.iter().all(|row| {
                party
                    .iter()
                    .flatten()
                    .any(|ally| ally.handle == row.field_ins_handle)
            })
        })
    {
        hud.summoned_spirit_ash_count = 0;
        hud.show_spirit_ash_panel = false;
    }
}

#[cfg(test)]
mod tests {
    use super::separate_nameplates;

    #[test]
    fn overlapping_heads_stack_without_moving_a_separate_label() {
        let mut points = [Some((400, 410)), Some((430, 420)), Some((800, 410))];
        separate_nameplates(&mut points);
        assert_eq!(
            points,
            [Some((400, 368)), Some((430, 420)), Some((800, 410))]
        );
    }

    #[test]
    fn crowded_top_edge_keeps_only_labels_that_fit() {
        let mut points = [Some((400, 105)), Some((405, 103)), Some((410, 100))];
        separate_nameplates(&mut points);
        assert_eq!(points, [Some((400, 105)), Some((405, 53)), None]);
    }
}
