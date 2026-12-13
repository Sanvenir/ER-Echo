use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{LazyLock, Mutex};

use eldenring::cs::{
    CSEventFlagMan, ChrIns, ChrInsExt, FieldInsHandle, GestureParam, SoloParamRepository,
    WorldChrMan,
};
use fromsoftware_shared::FromStatic;

use crate::companion_command::{self, grounded, living};

const POINTS_FORWARDS: i32 = 20;
const BECKON: i32 = 23;
const COMMAND_REPEAT_GAP: u64 = 18;
// Vanilla 1.17.2 actor-local effect with infinite duration and deleteCriteriaDamage=1.
// The game removes it on a hit even if poise absorbs the normal reaction.
const HIT_WATCH: i32 = 14010;
// Paired with 096720_logic.lua. These two 0.1s NPC animation signals carry no movement/damage.
const START: i32 = 15515;
const RELEASE: i32 = 15514;
const GESTURE_BITS: u32 = 6740;
const RELEASE_ARMED: u32 = 6750;
static ENABLED: AtomicBool = AtomicBool::new(true);

#[derive(Clone, Copy, Debug, PartialEq)]
struct Gesture(i32);

impl Gesture {
    fn host(id: i32) -> Option<Self> {
        // Several gesture inputs share a clip family in c0000 HKS.
        let id = match id {
            109 => 108,
            113 | 116 => 110,
            0..=999 => id,
            _ => return None,
        };
        Some(Self(id))
    }

    fn companion(self) -> Self {
        if self.0 == 80 {
            Self(22)
        } else {
            self
        }
    }

    fn start(self) -> i32 {
        80_000 + self.0 * 10
    }

    fn looping(self) -> bool {
        matches!(self.0, 5 | 54 | 90..=98 | 100..=106 | 108 | 110 | 112 | 114 | 115)
    }

    fn owns(self, animation: i32) -> bool {
        let start = self.start();
        animation == start || animation == start + 1
    }

    fn ending(self, animation: i32) -> bool {
        animation == 80_002 + self.0 * 10
    }
}

#[derive(Default)]
struct PlayerInput {
    pressed: Option<i32>,
    last_command_input: Option<(i32, u64)>,
    pending: Option<(i32, u64)>,
    last_clip: Option<(i32, f32)>,
    entered_at: Option<u64>,
}

impl PlayerInput {
    fn poll(&mut self, pressed: Option<i32>, clip: Option<(i32, f32)>, frame: u64) -> Option<i32> {
        if let Some((id, time)) = clip {
            if !matches!(self.last_clip, Some((last, t)) if last == id && time + 0.01 >= t) {
                self.entered_at = Some(frame);
            }
        }
        self.last_clip = clip;
        if self.pressed != pressed {
            self.pressed = pressed;
            if let Some(id) = pressed {
                self.pending = None;
                if matches!(id, POINTS_FORWARDS | BECKON) {
                    // Holding confirm in the gesture panel can emit another edge
                    // every few frames. Each edge extends the same-command burst.
                    let repeat = self.last_command_input.replace((id, frame)).is_some_and(
                        |(previous, at)| {
                            previous == id && frame.saturating_sub(at) < COMMAND_REPEAT_GAP
                        },
                    );
                    return (!repeat).then_some(id);
                }
                self.pending = Some((id, frame));
            }
        }
        let (id, requested) = self.pending?;
        // HKS can consume the button solely to stand up. Only mirror an actual
        // new start clip; input and TimeAct can be sampled a tick out of order.
        if frame - requested > 45 {
            self.pending = None;
        } else if let (Some(gesture), Some((anim, _)), Some(entered)) =
            (Gesture::host(id), clip, self.entered_at)
        {
            if anim == gesture.start() && entered + 2 >= requested {
                self.pending = None;
                self.entered_at = None;
                return Some(id);
            }
        }
        None
    }
}

#[derive(Clone, Copy)]
struct Pending {
    gesture: Gesture,
    start: u64,
    automatic_hold: bool,
    wait_for_locomotion: bool,
}

impl Pending {
    fn ready(self, animation: i32, frame: u64) -> bool {
        // c0000's animation bank prefixes distinguish weapons and stances.
        let clip = animation % 1_000_000;
        frame >= self.start && (!self.wait_for_locomotion || clip == 0 || (20_000..23_000).contains(&clip))
    }
}

#[derive(Clone, Copy)]
struct Playing {
    gesture: Gesture,
    issued: u64,
    observed: Option<u64>,
    interrupt: bool,
    next_release: u64,
    hit: bool,
    automatic_hold: bool,
}

#[derive(Default)]
struct Actor {
    pending: Option<Pending>,
    playing: Option<Playing>,
    seen: u64,
    armed: bool,
}

struct State {
    clear_signals_at: Option<u64>,
    input: PlayerInput,
    host_loop: Option<Gesture>,
    reset_pending: bool,
    actors: HashMap<FieldInsHandle, Actor>,
}
impl Default for State {
    fn default() -> Self {
        Self {
            clear_signals_at: Some(0),
            input: PlayerInput::default(),
            host_loop: None,
            reset_pending: false,
            actors: HashMap::new(),
        }
    }
}
static STATE: LazyLock<Mutex<State>> = LazyLock::new(|| Mutex::new(State::default()));

pub(crate) fn configure(on: bool, autonomy: bool, loot: bool) {
    companion_command::configure(on || autonomy || loot);
    ENABLED.store(on, Ordering::Release);
    log::info!("gesture: native companion gestures={on}");
}

pub(crate) fn actor_busy(handle: FieldInsHandle) -> bool {
    STATE.lock().unwrap_or_else(|e| e.into_inner()).actors.contains_key(&handle)
}

pub(crate) fn current_animation(chr: &ChrIns) -> Option<&eldenring::cs::CSChrTimeActModuleAnim> {
    let time = unsafe { chr.modules.as_ref().time_act.as_ptr().as_ref()? };
    Some(&time.anim_queue[time.read_idx as usize % time.anim_queue.len()])
}

pub(crate) fn clip(chr: &ChrIns) -> Option<(i32, f32)> {
    current_animation(chr).map(|anim| (anim.anim_id, anim.play_time))
}

fn delay(chr: &ChrIns, frame: u64, gesture: Gesture) -> u64 {
    let mut seed =
        chr as *const ChrIns as u64 ^ frame ^ (gesture.0 as u64).wrapping_mul(0x9E37_79B9);
    seed ^= seed >> 16;
    seed = seed.wrapping_mul(0xBF58_476D_1CE4_E5B9);
    60 + (seed ^ (seed >> 29)) % 61
}

fn interrupt(st: &mut State) {
    st.host_loop = None;
    for actor in st.actors.values_mut() {
        actor.pending = None;
        if let Some(playing) = &mut actor.playing {
            playing.interrupt = true;
        }
    }
}

fn watching_hits(chr: &ChrIns) -> bool {
    chr.special_effect
        .entries()
        .any(|e| e.param_id == HIT_WATCH)
}

impl Actor {
    fn queue(&mut self, chr: &mut ChrIns, pending: Pending) -> bool {
        if !self.armed {
            if watching_hits(chr) {
                return false;
            }
            chr.apply_speffect(HIT_WATCH, true);
            self.armed = watching_hits(chr);
        }
        if self.armed {
            self.pending = Some(pending);
        }
        self.armed
    }

    fn disarm(&mut self, chr: &mut ChrIns) {
        if self.armed {
            chr.remove_speffect(HIT_WATCH);
            self.armed = false;
        }
    }

    fn struck(&mut self) {
        self.pending = None;
        self.armed = false;
        if let Some(playing) = &mut self.playing {
            playing.hit = true;
        }
    }
}

fn request(
    world: &mut WorldChrMan,
    st: &mut State,
    id: i32,
    frame: u64,
    from_player: bool,
) -> Result<usize, String> {
    if matches!(id, POINTS_FORWARDS | BECKON) {
        let source = if from_player { "player_gesture" } else { "ipc_test" };
        let count = companion_command::issue(world, id == BECKON, frame, source)
            .inspect_err(|reason| {
                if id == BECKON {
                    log::warn!("recall: id={frame} frame={frame} event=rejected source={source} reason={reason}");
                }
            })?;
        interrupt(st);
        return Ok(count);
    }
    let host = Gesture::host(id).ok_or("invalid gesture number")?;
    let gesture = host.companion();
    let repo =
        unsafe { SoloParamRepository::instance() }.map_err(|_| "gesture params unavailable")?;
    if repo.get::<GestureParam>(id as u32).is_none() {
        return Err(format!("unknown GestureParam row {id}"));
    }
    if companion_command::active() {
        return Err("companions are executing a command".into());
    }
    interrupt(st);
    if from_player && host.looping() {
        st.host_loop = Some(host);
    }
    let mut count = 0;
    for chr in world
        .summon_buddy_chr_set
        .characters()
        .filter(|c| living(c) && grounded(c))
    {
        let start = frame + delay(chr, frame, gesture);
        let actor = st.actors.entry(chr.field_ins_handle).or_default();
        if actor.queue(chr, Pending {
            gesture,
            start,
            automatic_hold: !from_player && gesture.looping(),
            wait_for_locomotion: false,
        }) {
            count += 1;
        }
    }
    if count == 0 {
        return Err("no living companion on the ground".into());
    }
    Ok(count)
}

fn write_gesture_number(encoded: u32) -> bool {
    let Ok(flags) = (unsafe { CSEventFlagMan::instance_mut() }) else {
        return false;
    };
    for bit in 0..10 {
        flags
            .virtual_memory_flag
            .set_flag(GESTURE_BITS + bit, encoded & (1 << bit) != 0);
    }
    true
}

#[derive(Debug, PartialEq)]
enum Playback {
    Watch,
    Release,
    Flinch,
    Finished,
}

impl Playing {
    fn update(&mut self, animation: i32, frame: u64) -> Playback {
        if self.hit && (self.gesture.owns(animation) || self.gesture.ending(animation)) {
            return Playback::Flinch;
        }
        if self.gesture.ending(animation) && self.observed.is_some() {
            return Playback::Watch; // A replacement must wait for this actor's native outro.
        }
        if !self.gesture.owns(animation) {
            // The AI may decline a gesture (e.g. already fighting). Never touch
            // a different animation, including the gesture's own ending clip.
            return if self.observed.is_some() || frame - self.issued >= 45 {
                Playback::Finished
            } else {
                Playback::Watch
            };
        }
        let started = *self.observed.get_or_insert(frame);
        if self.automatic_hold && frame - started >= 4 * 60 {
            self.interrupt = true;
        }
        if self.interrupt && frame >= self.next_release {
            // An introductory clip can briefly refuse movement. Retry only
            // while the same actor is still in this gesture's start/loop.
            self.next_release = frame + 24;
            return Playback::Release;
        }
        Playback::Watch
    }
}

fn update_actors(world: &mut WorldChrMan, st: &mut State, frame: u64) {
    if st.clear_signals_at.is_some_and(|at| frame >= at) && write_gesture_number(0) {
        if let Ok(flags) = unsafe { CSEventFlagMan::instance_mut() } {
            flags.virtual_memory_flag.set_flag(RELEASE_ARMED, false);
        }
        st.clear_signals_at = None;
    }
    if st.actors.is_empty() {
        return;
    }
    for chr in world.summon_buddy_chr_set.characters() {
        let Some(actor) = st.actors.get_mut(&chr.field_ins_handle) else {
            continue;
        };
        if !living(chr) || !grounded(chr) {
            actor.disarm(chr);
            continue;
        }
        actor.seen = frame;
        if actor.armed && !watching_hits(chr) {
            actor.struck();
            log::debug!("gesture: hit interrupted {}", chr.field_ins_handle);
        }
        let Some((current, _)) = clip(chr) else {
            continue;
        };
        if let Some(playing) = &mut actor.playing {
            // These are animation flags rebuilt by TAE. Leave armor durability,
            // equipment, and the incoming attack's own stronger reactions alone.
            let pose = playing.gesture.owns(current) || playing.gesture.ending(current);
            let action = unsafe { chr.modules.as_ref().action_flag.as_ptr().as_mut() };
            if let Some(flags) = action.filter(|_| pose) {
                flags.action_modifiers_flags.set_super_armor(false);
            }
            match playing.update(current, frame) {
                Playback::Finished => actor.playing = None,
                Playback::Flinch => {
                    // ExecPassiveAction -> ExecDamage in c0000 HKS handles this
                    // even during an uncancellable gesture intro or its outro.
                    if let Some(flags) =
                        unsafe { chr.modules.as_ref().action_flag.as_ptr().as_mut() }
                    {
                        if matches!(flags.damage_level, 0 | 8 | 255) {
                            flags.damage_level = 1;
                        }
                    }
                }
                Playback::Release => {
                    if let Ok(flags) = unsafe { CSEventFlagMan::instance_mut() } {
                        flags.virtual_memory_flag.set_flag(RELEASE_ARMED, true);
                        st.clear_signals_at = Some(frame + 12);
                        chr.apply_speffect(RELEASE, true);
                    }
                }
                Playback::Watch => {}
            }
        }
        if let Some(pending) = actor.pending {
            if pending.wait_for_locomotion && frame >= pending.start + 5 * 60 {
                actor.pending = None;
            } else if actor.playing.is_none() && pending.ready(current, frame) {
                actor.pending = None;
                if write_gesture_number((pending.gesture.0 + 1) as u32) {
                    st.clear_signals_at = Some(frame + 12);
                    chr.apply_speffect(START, true);
                    actor.playing = Some(Playing {
                        gesture: pending.gesture,
                        issued: frame,
                        observed: None,
                        interrupt: false,
                        next_release: frame,
                        hit: false,
                        automatic_hold: pending.automatic_hold,
                    });
                }
            }
        }
        if actor.pending.is_none() && actor.playing.is_none() {
            actor.disarm(chr);
        }
    }
    st.actors
        .retain(|_, a| a.seen == frame && (a.pending.is_some() || a.playing.is_some()));
}

fn available() -> bool {
    companion_command::installed()
        && !crate::SAFE_MODE.load(Ordering::Acquire)
        && !crate::world_transition()
}

pub(crate) fn tick() {
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let frame = crate::FRAME.load(Ordering::Relaxed);
    if crate::world_transition() {
        if !st.reset_pending {
            companion_command::world_transition(frame);
        }
        st.reset_pending = true;
        return;
    }
    let Ok(world) = (unsafe { WorldChrMan::instance_mut() }) else {
        return;
    };
    if st.reset_pending || !available() {
        for chr in world.summon_buddy_chr_set.characters() {
            if let Some(actor) = st.actors.get_mut(&chr.field_ins_handle) {
                actor.disarm(chr);
            }
        }
        companion_command::reset(world, frame);
        *st = State::default();
        if !available() {
            return;
        }
    }
    companion_command::tick(world, frame);
    if let Some(player) = world.main_player.as_ref().filter(|_| ENABLED.load(Ordering::Acquire)) {
        let chr = &player.chr_ins;
        let input = unsafe { chr.modules.as_ref().action_request.as_ptr().as_ref() };
        let pressed = input
            .filter(|r| r.action_requests.gesture() && r.requested_gesture >= 0)
            .map(|r| r.requested_gesture);
        let current = clip(chr);
        if let (Some(gesture), Some((anim, _))) = (st.host_loop, current) {
            if !gesture.owns(anim) {
                interrupt(&mut st);
            }
        }
        if let Some(id) = st.input.poll(pressed, current, frame) {
            match request(world, &mut st, id, frame, true) {
                Ok(n) => log::info!("gesture: player gesture={id} -> {n} companion(s)"),
                Err(e) => log::debug!("gesture: {e}"),
            }
        }
    }
    update_actors(world, &mut st, frame);
}

pub(crate) fn automatic(world: &mut WorldChrMan, id: i32, frame: u64) -> Result<usize, String> {
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    request(world, &mut st, id, frame, false)
}

pub(crate) fn end_retaliation(chr: &mut ChrIns, frame: u64) {
    if !grounded(chr) {
        return;
    }
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let actor = st.actors.entry(chr.field_ins_handle).or_default();
    if actor.pending.is_none() && actor.playing.is_none() {
        let gesture = Gesture(98);
        // A weapon combo can keep the actor busy after the AI stops issuing R1.
        actor.queue(chr, Pending {
            gesture,
            start: frame,
            automatic_hold: gesture.looping(),
            wait_for_locomotion: true,
        });
    }
}

pub(crate) fn test(id: i32) -> Result<String, String> {
    if !available() || !ENABLED.load(Ordering::Acquire) {
        return Err("gesture AI unavailable or world busy".into());
    }
    let world = unsafe { WorldChrMan::instance_mut() }.map_err(|_| "no WorldChrMan")?;
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let count = request(
        world,
        &mut st,
        id,
        crate::FRAME.load(Ordering::Relaxed),
        false,
    )?;
    Ok(format!("gesture: test id={id} -> {count} companion(s)"))
}

pub(crate) fn status() -> serde_json::Value {
    let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let command = companion_command::status();
    let frame = crate::FRAME.load(Ordering::Relaxed);
    serde_json::json!({
        "enabled": ENABLED.load(Ordering::Acquire), "player_gesture": st.input.pressed.unwrap_or(-1),
        "command": command["mode"], "command_details": command, "timeout_seconds": null,
        "host_loop": st.host_loop.map(|g| g.0),
        "active": st.actors.iter().map(|(handle, a)| serde_json::json!({
            "actor": handle.to_string(), "id": a.pending.map(|p| p.gesture.0).or(a.playing.map(|p| p.gesture.0)),
            "pending_id": a.pending.map(|p| p.gesture.0), "playing_id": a.playing.map(|p| p.gesture.0),
            "started": a.playing.is_some_and(|p| p.observed.is_some()),
            "starts_in_frames": a.pending.map(|p| p.start.saturating_sub(frame)),
            "elapsed_frames": a.playing.and_then(|p| p.observed).map(|f| frame.saturating_sub(f)),
            "hit_watch": a.armed,
        })).collect::<Vec<_>>(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    fn playing(id: i32) -> Playing {
        Playing {
            gesture: Gesture::host(id).unwrap().companion(),
            issued: 100,
            observed: None,
            interrupt: false,
            next_release: 100,
            hit: false,
            automatic_hold: false,
        }
    }
    #[test]
    fn aliases_use_the_actual_clip_family() {
        assert!(Gesture::host(80).unwrap().companion().owns(80220));
        assert!(Gesture::host(116).unwrap().owns(81101));
        assert!(Gesture::host(0).unwrap().owns(80000));
        assert!(Gesture::host(90).unwrap().looping());
        assert!(!Gesture::host(22).unwrap().looping());
        assert!(Gesture::host(1000).is_none());
    }
    #[test]
    fn a_button_that_only_ends_rest_does_not_start_dejection() {
        let mut input = PlayerInput::default();
        assert_eq!(input.poll(Some(92), Some((3000000, 1.)), 10), None);
        assert_eq!(input.poll(None, Some((80920, 0.)), 12), Some(92));
        assert_eq!(input.poll(Some(80), Some((80921, 0.4)), 120), None);
        assert_eq!(input.poll(None, Some((80922, 0.)), 121), None);
        assert_eq!(input.poll(None, Some((3000000, 0.)), 300), None);
        assert_eq!(input.poll(None, Some((80800, 0.)), 310), None);
        assert_eq!(input.poll(Some(80), Some((80800, 0.02)), 311), Some(80));
        assert_eq!(input.poll(None, Some((80800, 0.04)), 312), None);
        assert_eq!(input.poll(Some(80), Some((80800, 0.05)), 313), None);
        assert_eq!(input.poll(None, Some((80800, 0.)), 315), Some(80));
    }
    #[test]
    fn commands_preempt_even_unconfirmed_player_input() {
        let mut input = PlayerInput::default();
        assert_eq!(input.poll(Some(80), None, 1), None);
        assert_eq!(input.poll(Some(BECKON), None, 2), Some(BECKON));
        assert_eq!(input.poll(None, Some((80800, 0.)), 3), None);
        assert_eq!(
            input.poll(Some(POINTS_FORWARDS), None, 4),
            Some(POINTS_FORWARDS)
        );
    }
    #[test]
    fn repeated_menu_edges_do_not_restart_the_same_order() {
        let mut input = PlayerInput::default();
        assert_eq!(input.poll(Some(POINTS_FORWARDS), None, 1), Some(POINTS_FORWARDS));
        for frame in [11, 21, 31] {
            assert_eq!(input.poll(None, None, frame - 1), None);
            assert_eq!(input.poll(Some(POINTS_FORWARDS), None, frame), None);
        }
        assert_eq!(input.poll(Some(BECKON), None, 32), Some(BECKON));
        assert_eq!(input.poll(None, None, 33), None);
        assert_eq!(input.poll(Some(BECKON), None, 52), Some(BECKON));
    }
    #[test]
    fn sustained_pose_waits_for_the_player_and_finishes_its_outro() {
        let mut p = playing(90);
        assert_eq!(p.update(0, 105), Playback::Watch);
        assert_eq!(p.update(80900, 120), Playback::Watch);
        assert_eq!(p.update(80901, 419), Playback::Watch);
        assert_eq!(p.update(80901, 36_000), Playback::Watch);
        p.interrupt = true;
        assert_eq!(p.update(80901, 36_001), Playback::Release);
        assert_eq!(p.update(80902, 36_002), Playback::Watch);
        assert_eq!(p.update(0, 36_190), Playback::Finished);
    }
    #[test]
    fn hit_preempts_intro_hold_and_outro_but_leaves_other_animations_alone() {
        for anim in [80900, 80901, 80902] {
            let mut actor = Actor {
                playing: Some(playing(90)),
                pending: Some(Pending {
                    gesture: Gesture(22),
                    start: 142,
                    automatic_hold: false,
                    wait_for_locomotion: false,
                }),
                ..Actor::default()
            };
            actor.playing.as_mut().unwrap().update(80900, 125);
            actor.struck();
            assert!(actor.pending.is_none());
            let p = actor.playing.as_mut().unwrap();
            assert_eq!(p.update(anim, 142), Playback::Flinch);
            assert_eq!(p.update(12340, 143), Playback::Finished);
        }
    }
    #[test]
    fn one_shots_finish_naturally_and_interrupts_leave_other_actions_alone() {
        let mut p = playing(22);
        assert_eq!(p.update(80220, 110), Playback::Watch);
        assert_eq!(p.update(80220, 450), Playback::Watch);
        p.interrupt = true;
        assert_eq!(p.update(60071, 451), Playback::Finished);
        let mut pending = playing(5);
        assert_eq!(pending.update(23032000, 146), Playback::Finished);
    }

    #[test]
    fn automatic_hold_counts_from_each_actors_observed_start() {
        let mut p = playing(5);
        p.automatic_hold = true;
        assert_eq!(p.update(80050, 128), Playback::Watch);
        assert_eq!(p.update(80051, 367), Playback::Watch);
        assert_eq!(p.update(80051, 368), Playback::Release);
        assert_eq!(p.update(80052, 369), Playback::Watch);
    }

    #[test]
    fn retaliation_pose_waits_for_the_attack_animation_to_end() {
        let pending = Pending {
            gesture: Gesture(98),
            start: 100,
            automatic_hold: true,
            wait_for_locomotion: true,
        };
        assert!(!pending.ready(23_030_040, 220));
        assert!(pending.ready(3_000_000, 221));
        assert!(pending.ready(3_020_010, 221));
    }
}
