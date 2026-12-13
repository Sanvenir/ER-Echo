//! Diagnostic build only. Observe the host at FrameBegin, before companion orders.
//! The pad snapshot is the game's current sample, not a history of physical presses.
use eldenring::cs::{ChrActions, UserInputKey, WorldChrMan};
use eldenring::fd4::FD4PadManager;
use fromsoftware_shared::FromStatic;
use std::sync::{atomic::Ordering, Mutex};

// Same bit order as ChrActions: R1, R2, L1, L2.
fn arms(a: ChrActions) -> u8 {
    a.r1() as u8 | (a.r2() as u8) << 1 | (a.l1() as u8) << 2 | (a.l2() as u8) << 3
}

fn devices() -> Option<String> {
    use std::fmt::Write;
    let manager = unsafe { FD4PadManager::instance() }.ok()?;
    let pad = manager.get_in_game_pad()?;
    let device = unsafe { pad.pad_device.as_ref() };
    let mut text = format!(
        "background={} mapped_r1={} mapped_r2={} mouse_left={:?}",
        manager.is_back_ground_window,
        pad.poll_digital_input(UserInputKey::Attack),
        pad.poll_digital_input(UserInputKey::StrongAttack),
        unsafe { device.mouse_device.as_ptr().as_ref() }.map(|m| m.is_key_pressed(0usize))
    );
    // The game mirrors the merged trigger value across its device slots.
    // Only shoulder buttons can be attributed to individual pads here.
    let mut triggers = None;
    for ptr in device.pad_devices.iter() {
        let p = unsafe { ptr.as_ref() };
        if p.dw_user_index < 0 {
            continue;
        }
        triggers.get_or_insert((p.b_right_trigger, p.b_left_trigger));
        let _ = write!(
            text,
            " pad{}(rb={} lb={})",
            p.dw_user_index,
            p.w_buttons.right_shoulder(),
            p.w_buttons.left_shoulder(),
        );
    }
    if let Some((rt, lt)) = triggers {
        let _ = write!(text, " rt={rt:.3} lt={lt:.3}");
    }
    Some(text)
}

#[derive(Default)]
struct Trace {
    anim: i32,
    held: u8,
    queued: u8,
    ready: u8,
    last_press: Option<u64>,
}

impl Trace {
    fn observe(
        &mut self,
        frame: u64,
        anim: i32,
        held: u8,
        pressed: u8,
        queued: u8,
        ready: u8,
    ) -> bool {
        let start = anim != self.anim && (30000..40000).contains(&(anim % 1_000_000));
        let edge = pressed != 0 || held & !self.held != 0;
        let buffer = queued & !self.queued != 0 || ready & !self.ready != 0;
        if edge {
            self.last_press = Some(frame);
        }
        (self.anim, self.held, self.queued, self.ready) = (anim, held, queued, ready);
        start || edge || buffer
    }
}

pub(super) fn tick(frame: u64) {
    static TRACE: Mutex<Option<Trace>> = Mutex::new(None);
    let mut state = TRACE.lock().unwrap_or_else(|e| e.into_inner());
    if crate::SAFE_MODE.load(Ordering::Acquire) || crate::world_busy() {
        *state = None;
        return;
    }
    let Ok(world) = (unsafe { WorldChrMan::instance() }) else {
        return;
    };
    let Some(player) = world.main_player.as_ref() else {
        return;
    };
    let chr = &player.chr_ins;
    let modules = chr.modules.as_ref();
    let Some(r) = (unsafe { modules.action_request.as_ptr().as_ref() }) else {
        return;
    };
    if !std::ptr::eq(r.owner.as_ptr(), chr) {
        return;
    }
    let anim = crate::gesture::clip(chr).map_or(-1, |a| a.0);
    let held = arms(r.action_requests);
    let pressed = arms(r.new_action_presses);
    let queued = arms(r.queued_action_inputs);
    let ready = arms(r.cancel_ready_actions);
    let trace = state.get_or_insert_with(Trace::default);
    let prev = trace.anim;
    if trace.observe(frame, anim, held, pressed, queued, ready) {
        let event = unsafe { modules.event.as_ptr().as_ref() }.map(|m| m.request_animation_id);
        let pad = devices().unwrap_or_else(|| "pad_unavailable".into());
        log::info!(
            "player_attack: frame={frame} anim={prev}->{anim} held={held:x} new={pressed:x} queued={queued:x} ready={ready:x} last_press={:?} npc={} event={event:?} order={} {pad}",
            trace.last_press, r.npc_action_id, crate::companion_command::active()
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn distinguishes_buffered_input_from_animation_without_request() {
        let mut trace = Trace::default();
        assert!(!trace.observe(1, 20110, 0, 0, 0, 0));
        assert!(trace.observe(2, 23030000, 0, 0, 0, 0));
        assert_eq!(trace.last_press, None);
        assert!(!trace.observe(3, 23030000, 0, 0, 0, 0));
        assert!(trace.observe(4, 23030000, 1, 1, 1, 0));
        assert!(!trace.observe(5, 23030000, 1, 0, 1, 0));
        assert!(trace.observe(6, 23030000, 0, 0, 1, 1));
        assert!(trace.observe(7, 23030010, 0, 0, 0, 0));
        assert_eq!(trace.last_press, Some(4));
    }
}
