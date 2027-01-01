use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{LazyLock, Mutex};
use std::time::{Duration, Instant};

use eldenring::cs::{
    CSEventFlagMan, ChrIns, ChrInsExt, FieldInsHandle, GestureParam, SoloParamRepository, SpEffectParam,
    WorldChrMan,
};
use fromsoftware_shared::FromStatic;

use crate::companion_command::{self, grounded, living};

const POINTS_FORWARDS: i32 = 20;
const BECKON: i32 = 23;
const REST: i32 = 92;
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
static PLAYER_ORDER_SEQ: AtomicU64 = AtomicU64::new(0);

// These actor-local pulses have the same neutral 0.1s row as START in
// vanilla and Convergence. AGENT_WATCH is a separate copy of HIT_WATCH.
const AGENT_RECALL: i32 = 13720;
const AGENT_POINT_DOWN: i32 = 13721;
const AGENT_CHEER: i32 = 13722;
const AGENT_STOP: i32 = 13723;
const AGENT_POINT: i32 = 14610;
const AGENT_BECKON: i32 = 14611;
const AGENT_REST: i32 = 14612;
const AGENT_RISE: i32 = 14613;
const AGENT_WATCH: i32 = 14723;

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
    fn detected(
        &mut self,
        pressed: Option<i32>,
        clip: Option<(i32, f32)>,
        frame: u64,
        sync: bool,
        agent: bool,
    ) -> Option<i32> {
        let id = self.poll(pressed, clip, frame)?;
        (sync || (agent && matches!(id, BECKON | POINTS_FORWARDS))).then_some(id)
    }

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
        frame >= self.start && (!self.wait_for_locomotion || locomotion(animation))
    }
}

pub(crate) fn locomotion(animation: i32) -> bool {
    // c0000's animation bank prefixes distinguish weapons and stances.
    let clip = animation % 1_000_000;
    clip == 0 || (20_000..23_000).contains(&clip)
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
    agents: HashMap<FieldInsHandle, AgentAction>,
    rising: HashMap<FieldInsHandle, Rise>,
}
impl Default for State {
    fn default() -> Self {
        Self {
            clear_signals_at: Some(0),
            input: PlayerInput::default(),
            host_loop: None,
            reset_pending: false,
            actors: HashMap::new(),
            agents: HashMap::new(),
            rising: HashMap::new(),
        }
    }
}
static STATE: LazyLock<Mutex<State>> = LazyLock::new(|| Mutex::new(State::default()));

pub(crate) fn configure(on: bool, autonomy: bool, loot: bool) {
    companion_command::configure(on || autonomy || loot || crate::agent::enabled());
    ENABLED.store(on, Ordering::Release);
    log::info!("gesture: native companion gestures={on}");
}

pub(crate) fn actor_busy(handle: FieldInsHandle) -> bool {
    let st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    st.actors.contains_key(&handle) || st.agents.contains_key(&handle) || st.rising.contains_key(&handle)
        || crate::agent::focusing(handle)
}

pub(crate) fn player_order_seq() -> u64 {
    PLAYER_ORDER_SEQ.load(Ordering::Acquire)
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
    has_effect(chr, HIT_WATCH)
}

fn has_effect(chr: &ChrIns, id: i32) -> bool {
    chr.special_effect.entries().any(|e| e.param_id == id)
}

// Only modify the current gesture, never the reaction already chosen by HKS.
fn gesture_damage(chr: &mut ChrIns, flinch: bool) {
    if let Some(flags) = unsafe { chr.modules.as_ref().action_flag.as_ptr().as_mut() } {
        flags.action_modifiers_flags.set_super_armor(false);
        if flinch && matches!(flags.damage_level, 0 | 8 | 255) {
            flags.damage_level = 1;
        }
    }
}

// Rest has a long introductory clip. Start the requested interval only when
// the actor has actually sat down. The game's frame rate need not be 60 Hz.
struct Hold {
    duration: Duration,
    since: Option<Instant>,
    last_pulse: Option<u64>,
    ending: bool,
}

impl Hold {
    fn due(&mut self, now: Instant, frame: u64) -> bool {
        if self.ending
            || !self.since.is_some_and(|t| now.saturating_duration_since(t) >= self.duration)
            || self.last_pulse.is_some_and(|f| frame.saturating_sub(f) < 24)
        {
            return false;
        }
        self.last_pulse = Some(frame);
        true
    }
}

// A cancelled request no longer owns the actor. Only retry the stand-up
// input while its own Rest intro/loop is visible on the same spawn.
struct Rise {
    owner: usize,
    issued: u64,
    next: u64,
    observed: bool,
}

impl Rise {
    fn update(&mut self, owner: usize, animation: i32, frame: u64) -> Playback {
        if self.owner != owner {
            return Playback::Finished;
        }
        if !Gesture(REST).owns(animation) {
            return if !self.observed && locomotion(animation) && frame.saturating_sub(self.issued) < 45 {
                Playback::Watch
            } else {
                Playback::Finished
            };
        }
        self.observed = true;
        if frame < self.next {
            return Playback::Watch;
        }
        self.next = frame + 24;
        Playback::Release
    }
}

// Two companions may receive different orders on the same frame. Each
// signal carries its own meaning, without shared event bits.
struct AgentAction {
    // Handles can be recycled during a resummon. This address is compared
    // only, never dereferenced, including when releasing an orphaned task.
    owner: usize,
    gesture: Option<Gesture>,
    signal: i32,
    issued: u64,
    last_progress: u64,
    started: bool,
    near_end: bool,
    hold: Option<Hold>,
}

impl AgentAction {
    fn new(id: Option<i32>, frame: u64, owner: usize) -> Result<Self, &'static str> {
        let signal = match id {
            None => AGENT_RECALL,
            Some(POINTS_FORWARDS) => AGENT_POINT,
            Some(BECKON) => AGENT_BECKON,
            Some(REST) => AGENT_REST,
            Some(22) => AGENT_POINT_DOWN,
            Some(60) => AGENT_CHEER,
            _ => return Err("unsupported"),
        };
        Ok(Self {
            owner,
            gesture: id.map(Gesture),
            signal,
            issued: frame,
            last_progress: frame,
            started: false,
            near_end: false,
            hold: (id == Some(REST)).then_some(Hold {
                duration: Duration::from_secs(3),
                since: None,
                last_pulse: None,
                ending: false,
            }),
        })
    }

    fn observe(
        &mut self,
        frame: u64,
        watching: bool,
        animation: Option<(i32, f32, f32)>,
    ) -> Option<(&'static str, &'static str)> {
        self.observe_at(frame, watching, animation, Instant::now())
    }

    fn observe_at(
        &mut self,
        frame: u64,
        watching: bool,
        animation: Option<(i32, f32, f32)>,
        now: Instant,
    ) -> Option<(&'static str, &'static str)> {
        self.last_progress = frame;
        if !watching {
            return Some(("failed", "interrupted"));
        }
        let gesture = self.gesture?;
        let Some((clip, time, length)) = animation else {
            return Some(("failed", "unavailable"));
        };
        if gesture.owns(clip) || (self.started && gesture.ending(clip)) {
            // Allow the native blend to locomotion at the end of a one-shot.
            // A mere change of animation is not evidence of completion.
            self.near_end = length.is_finite() && length > 0.0
                && time.is_finite() && time + 0.15 >= length;
            if !self.started && clip == gesture.start() {
                self.started = true;
                return Some(("running", "animation_started"));
            }
            if let Some(hold) = self.hold.as_mut().filter(|_| self.started) {
                if gesture.ending(clip) && !hold.ending {
                    if hold.last_pulse.is_none() {
                        return Some(("failed", "interrupted"));
                    }
                    hold.ending = true;
                    return Some(("running", "ending"));
                }
                if hold.ending && !gesture.ending(clip) {
                    return Some(("failed", "interrupted"));
                }
                if clip == gesture.start() + 1 && hold.since.is_none() {
                    hold.since = Some(now);
                    return Some(("running", "holding"));
                }
            }
        } else if self.started {
            let ended = self.hold.as_ref().is_none_or(|hold| hold.ending);
            return Some(if ended && self.near_end && locomotion(clip) {
                ("completed", "animation_finished")
            } else {
                ("failed", "interrupted")
            });
        }
        // An AI which entered battle between dispatch and the Lua interrupt
        // can decline the gesture. Never resubmit the same animation.
        (!self.started && frame.saturating_sub(self.issued) >= 45).then_some(("failed", "busy"))
    }

    // gesture::tick runs immediately before agent::tick. When an actor loses
    // its slot the session can no longer resolve it to call agent_stop, even
    // if this handle still exists in the summon set.
    fn orphaned(&self, frame: u64) -> bool {
        frame.saturating_sub(self.last_progress) > 1
    }

    fn recall_due(&self, frame: u64) -> bool {
        // A 30-frame repeat can coincide with every other ownership heartbeat
        // forever. Vary its phase even when the initial pulses were coalesced.
        self.signal == AGENT_RECALL && frame.saturating_sub(self.issued) >= 23
    }

    fn owns_actor(&self, chr: &ChrIns) -> bool {
        self.owner == chr as *const ChrIns as usize
    }

    fn release(&self, chr: &mut ChrIns, rising: &mut HashMap<FieldInsHandle, Rise>) {
        if !self.owns_actor(chr) {
            return;
        }
        if self.hold.as_ref().is_some_and(|hold| !hold.ending)
            && living(chr) && has_effect(chr, AGENT_WATCH)
        {
            rising.insert(chr.field_ins_handle, Rise {
                owner: self.owner,
                issued: self.issued,
                next: 0,
                observed: self.started,
            });
        }
        chr.remove_speffect(self.signal);
        chr.remove_speffect(AGENT_WATCH);
        if living(chr) {
            chr.apply_speffect(AGENT_STOP, true);
        }
    }
}

trait AgentSignals {
    fn active(&self, id: i32) -> bool;
    fn apply(&mut self, id: i32) -> bool;
    fn remove(&mut self, id: i32);
}

impl AgentSignals for ChrIns {
    fn active(&self, id: i32) -> bool {
        has_effect(self, id)
    }

    fn apply(&mut self, id: i32) -> bool {
        self.apply_speffect(id, true);
        self.active(id)
    }

    fn remove(&mut self, id: i32) {
        self.remove_speffect(id);
    }
}

impl State {
    fn dispatch_agent(
        &mut self,
        handle: FieldInsHandle,
        action: AgentAction,
        replacing: Option<Option<i32>>,
        animation: Option<i32>,
        signals: &mut impl AgentSignals,
    ) -> Result<(), &'static str> {
        let old = self.agents.get(&handle);
        if self.actors.contains_key(&handle)
            || old.is_some_and(|a| a.owner != action.owner)
            || old.map(|a| a.gesture) != replacing.map(|g| g.map(Gesture))
            || !animation.is_some_and(|clip| locomotion(clip)
                || (action.gesture.is_none() && (30_000..40_000).contains(&(clip % 1_000_000))))
            || signals.active(AGENT_WATCH) != old.is_some()
        {
            return Err("busy");
        }
        // Reuse the actor's damage guard across a replacement. A STOP here
        // could race the new pulse, and rearming would hide a recent hit.
        if old.is_none() && !signals.apply(AGENT_WATCH) {
            return Err("unavailable");
        }
        let previous = old.map(|a| a.signal);
        let pending = previous == Some(action.signal) && signals.active(action.signal);
        if !pending && !signals.apply(action.signal) {
            if old.is_none() {
                signals.remove(AGENT_WATCH);
            }
            return Err("unavailable");
        }
        // Commit only after the new pulse is visible. A stale interrupt for
        // the old pulse now fails Lua's HasSpecialEffectId check.
        if let Some(id) = previous.filter(|&id| id != action.signal) {
            signals.remove(id);
        }
        self.rising.remove(&handle);
        self.agents.insert(handle, action);
        Ok(())
    }
}

pub(crate) fn agent_begin(
    chr: &mut ChrIns,
    gesture: Option<i32>,
    frame: u64,
    replacing: Option<Option<i32>>,
) -> Result<(), &'static str> {
    agent_begin_held(chr, gesture, frame, replacing, 0)
}

pub(crate) fn agent_begin_held(
    chr: &mut ChrIns,
    gesture: Option<i32>,
    frame: u64,
    replacing: Option<Option<i32>>,
    hold_ms: u64,
) -> Result<(), &'static str> {
    let mut action = AgentAction::new(gesture, frame, chr as *const ChrIns as usize)?;
    if hold_ms != 0 {
        action.hold.as_mut().ok_or("unsupported")?.duration = Duration::from_millis(hold_ms);
    }
    if !crate::agent::enabled() || !available() {
        return Err("unavailable");
    }
    if !living(chr) {
        return Err("dead");
    }
    let handle = chr.field_ins_handle;
    if !grounded(chr)
        || crate::movement::menu_open()
        || companion_command::active()
        || crate::autonomy::supporting(handle)
        || crate::autonomy::retaliating(handle)
        || crate::loot::actor_busy(handle)
    {
        return Err("busy");
    }
    let repo = unsafe { SoloParamRepository::instance() }.map_err(|_| "unavailable")?;
    if gesture.is_some_and(|id| repo.get::<GestureParam>(id as u32).is_none()) {
        return Err("unsupported");
    }
    if [action.signal, AGENT_WATCH, AGENT_STOP]
        .iter()
        .any(|&id| repo.get::<SpEffectParam>(id as u32).is_none())
        || (action.hold.is_some() && repo.get::<SpEffectParam>(AGENT_RISE as u32).is_none())
    {
        return Err("unavailable");
    }
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    st.dispatch_agent(handle, action, replacing, clip(chr).map(|a| a.0), chr)?;
    if gesture.is_none() {
        companion_command::stop_attack(chr);
    }
    Ok(())
}

pub(crate) fn agent_progress(
    chr: &mut ChrIns,
    gesture: Option<i32>,
    frame: u64,
) -> Option<(&'static str, &'static str)> {
    if !living(chr) {
        return Some(("failed", "dead"));
    }
    if companion_command::active() {
        return Some(("preempted", "player_override"));
    }
    if !grounded(chr) || crate::movement::inventory_open() {
        return Some(("failed", "interrupted"));
    }
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let Some(action) = st.agents.get_mut(&chr.field_ins_handle)
        .filter(|a| a.owns_actor(chr) && a.gesture == gesture.map(Gesture))
    else {
        return Some(("failed", "interrupted"));
    };
    let watching = has_effect(chr, AGENT_WATCH);
    let animation = current_animation(chr).map(|a| (a.anim_id, a.play_time, a.anim_length));
    if let Some(g) = action.gesture {
        if !action.started && crate::movement::menu_open() {
            return Some(("failed", "interrupted"));
        }
        if animation.is_some_and(|(id, _, _)| g.owns(id) || g.ending(id)) {
            gesture_damage(chr, !watching);
        }
    } else if watching {
        companion_command::stop_attack(chr);
        // Retry a lost pulse, but Lua retains the running approach goal.
        if action.recall_due(frame) {
            chr.apply_speffect(AGENT_RECALL, true);
            action.issued = frame;
        }
    }
    let progress = action.observe(frame, watching, animation);
    if progress.is_none()
        && action.hold.as_mut().is_some_and(|hold| hold.due(Instant::now(), frame))
    {
        chr.apply_speffect(AGENT_RISE, true);
    }
    progress
}

pub(crate) fn agent_stop(chr: &mut ChrIns, gesture: Option<i32>, _frame: u64) {
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let handle = chr.field_ins_handle;
    if st.agents.get(&handle).is_some_and(|a| a.owns_actor(chr) && a.gesture == gesture.map(Gesture)) {
        if let Some(action) = st.agents.remove(&handle) {
            action.release(chr, &mut st.rising);
        }
    }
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
        .filter(|c| living(c) && grounded(c) && !crate::agent::controlled(c.field_ins_handle))
    {
        if from_player {
            if let Some(action) = st.agents.remove(&chr.field_ins_handle) {
                action.release(chr, &mut st.rising);
            }
        } else if st.agents.contains_key(&chr.field_ins_handle) {
            continue;
        }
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
    st.agents.retain(|id, action| {
        let Some(chr) = world.summon_buddy_chr_set.characters()
            .find(|c| c.field_ins_handle == *id && action.owns_actor(c))
        else {
            return false;
        };
        if action.orphaned(frame) {
            action.release(chr, &mut st.rising);
            return false;
        }
        true
    });
    st.rising.retain(|id, rise| {
        let Some(chr) = world.summon_buddy_chr_set.characters()
            .find(|c| c.field_ins_handle == *id && living(c) && grounded(c))
        else {
            return false;
        };
        let Some((animation, _)) = clip(chr) else { return false };
        if has_effect(chr, AGENT_WATCH) {
            return false;
        }
        match rise.update(chr as *const ChrIns as usize, animation, frame) {
            Playback::Release => chr.apply_speffect(AGENT_RISE, true),
            Playback::Finished => return false,
            _ => {}
        }
        true
    });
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
        if !living(chr) || !grounded(chr) || crate::agent::controlled(chr.field_ins_handle) {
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
            let playback = playing.update(current, frame);
            if pose {
                gesture_damage(chr, playback == Playback::Flinch);
            }
            match playback {
                Playback::Finished => actor.playing = None,
                Playback::Release => {
                    if let Ok(flags) = unsafe { CSEventFlagMan::instance_mut() } {
                        flags.virtual_memory_flag.set_flag(RELEASE_ARMED, true);
                        st.clear_signals_at = Some(frame + 12);
                        chr.apply_speffect(RELEASE, true);
                    }
                }
                Playback::Flinch | Playback::Watch => {}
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
            if let Some(action) = st.agents.remove(&chr.field_ins_handle) {
                action.release(chr, &mut st.rising);
            }
        }
        companion_command::reset(world, frame);
        *st = State::default();
        if !available() {
            return;
        }
    }
    companion_command::tick(world, frame);
    let sync = ENABLED.load(Ordering::Acquire);
    let agent = crate::agent::enabled();
    if let Some(player) = world.main_player.as_ref().filter(|_| sync || agent) {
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
        if let Some(id) = st.input.detected(pressed, current, frame, sync, agent) {
            if matches!(id, BECKON | POINTS_FORWARDS) {
                // Advance even if the native order cannot be issued (e.g. no
                // live recipients). Old decisions must not regain control.
                PLAYER_ORDER_SEQ.fetch_add(1, Ordering::AcqRel);
                if !st.agents.is_empty() {
                    for chr in world.summon_buddy_chr_set.characters() {
                        if let Some(action) = st.agents.remove(&chr.field_ins_handle) {
                            action.release(chr, &mut st.rising);
                        }
                    }
                }
            }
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
    if st.agents.contains_key(&chr.field_ins_handle) {
        return;
    }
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
    fn agent_does_not_need_ordinary_gesture_sync_to_notice_player_commands() {
        let mut input = PlayerInput::default();
        assert_eq!(input.detected(Some(22), Some((80220, 0.0)), 10, false, true), None);
        assert_eq!(input.detected(Some(BECKON), None, 11, false, true), Some(BECKON));
        assert_eq!(input.detected(Some(BECKON), None, 12, false, true), None);
        assert_eq!(
            input.detected(Some(POINTS_FORWARDS), None, 13, false, true),
            Some(POINTS_FORWARDS)
        );
        assert_eq!(input.detected(Some(BECKON), None, 14, false, false), None);
    }

    #[test]
    fn agent_expressions_do_not_share_the_recall_signal() {
        assert_eq!(AgentAction::new(None, 0, 1).unwrap().signal, AGENT_RECALL);
        assert_eq!(AgentAction::new(Some(POINTS_FORWARDS), 0, 1).unwrap().signal, AGENT_POINT);
        assert_eq!(AgentAction::new(Some(BECKON), 0, 1).unwrap().signal, AGENT_BECKON);
        assert_eq!(AgentAction::new(Some(REST), 0, 1).unwrap().signal, AGENT_REST);
        assert_eq!(AgentAction::new(Some(22), 0, 1).unwrap().signal, AGENT_POINT_DOWN);
        assert_eq!(AgentAction::new(Some(60), 0, 1).unwrap().signal, AGENT_CHEER);
        for id in [-1, 0, 80, 90, 999] {
            assert_eq!(AgentAction::new(Some(id), 0, 1).err(), Some("unsupported"));
        }
    }

    #[derive(Default)]
    struct Signals {
        active: Vec<i32>,
        reject: Option<i32>,
    }

    impl AgentSignals for Signals {
        fn active(&self, id: i32) -> bool {
            self.active.contains(&id)
        }

        fn apply(&mut self, id: i32) -> bool {
            if self.reject == Some(id) {
                return false;
            }
            self.active.push(id);
            true
        }

        fn remove(&mut self, id: i32) {
            self.active.retain(|&effect| effect != id);
        }
    }

    fn handle(index: u32) -> FieldInsHandle {
        FieldInsHandle {
            selector: eldenring::cs::FieldInsSelector(index),
            block_id: eldenring::cs::BlockId(1),
        }
    }

    #[test]
    fn actor_only_point_and_beckon_are_isolated_and_finish_once() {
        let mut state = State::default();
        let mut first = Signals::default();
        let mut second = Signals::default();
        for (index, id, signal, effects) in [
            (1, POINTS_FORWARDS, AGENT_POINT, &mut first),
            (2, BECKON, AGENT_BECKON, &mut second),
        ] {
            let pose = AgentAction::new(Some(id), 1, index).unwrap();
            let actor = handle(index as u32);
            state.dispatch_agent(actor, pose, None, Some(0), effects).unwrap();
            assert_eq!(effects.active, [AGENT_WATCH, signal]);
            let action = state.agents.get_mut(&actor).unwrap();
            let clip = 80_000 + id * 10;
            assert_eq!(action.observe(2, true, Some((clip, 0., 4.))), Some(("running", "animation_started")));
            assert_eq!(action.observe(240, true, Some((clip, 3.98, 4.))), None);
            assert_eq!(action.observe(241, true, Some((0, 0., 1.))), Some(("completed", "animation_finished")));
        }
        assert!(!first.active(AGENT_BECKON) && !second.active(AGENT_POINT));
        assert!(!first.active(AGENT_RECALL) && !second.active(AGENT_RECALL));
    }

    #[test]
    fn rest_hold_counts_real_time_from_the_loop_and_finishes_after_the_outro() {
        let mut pose = AgentAction::new(Some(REST), 0, 1).unwrap();
        let start = Instant::now();
        let seated = start + Duration::from_secs(5);
        assert_eq!(
            pose.observe_at(1, true, Some((80920, 0., 5.)), start),
            Some(("running", "animation_started"))
        );
        assert!(!pose.hold.as_mut().unwrap().due(seated, 100));
        assert_eq!(
            pose.observe_at(101, true, Some((80921, 0., 2.)), seated),
            Some(("running", "holding"))
        );
        let held = pose.hold.as_mut().unwrap();
        let release = seated + Duration::from_secs(3);
        assert!(!held.due(release - Duration::from_millis(1), 200));
        assert!(held.due(release, 201));
        assert!(!held.due(release, 202));
        assert!(held.due(release + Duration::from_secs(1), 225));
        assert_eq!(
            pose.observe_at(226, true, Some((80922, 0., 4.7)), release),
            Some(("running", "ending"))
        );
        assert!(!pose.hold.as_mut().unwrap().due(release + Duration::from_secs(3), 360));
        assert_eq!(pose.observe(500, true, Some((80922, 4.65, 4.7))), None);
        assert_eq!(pose.observe(501, true, Some((0, 0., 1.))), Some(("completed", "animation_finished")));
    }

    #[test]
    fn interrupted_or_unrequested_rest_exit_never_counts_as_completion() {
        for (watch, clip) in [(false, 80921), (false, 80922), (true, 80922), (true, 0)] {
            let mut pose = AgentAction::new(Some(REST), 0, 1).unwrap();
            pose.observe(1, true, Some((80920, 0., 5.)));
            pose.observe(300, true, Some((80921, 1.99, 2.)));
            assert_eq!(
                pose.observe(301, watch, Some((clip, 0., 4.7))),
                Some(("failed", "interrupted"))
            );
        }
    }

    #[test]
    fn cancelling_rest_retries_only_on_the_original_actor_before_the_outro() {
        let mut rise = Rise { owner: 2, issued: 0, next: 0, observed: false };
        assert_eq!(rise.update(2, 0, 1), Playback::Watch);
        assert_eq!(rise.update(2, 80920, 2), Playback::Release);
        assert_eq!(rise.update(2, 80920, 3), Playback::Watch);
        assert_eq!(rise.update(2, 80921, 26), Playback::Release);
        assert_eq!(rise.update(3, 80921, 51), Playback::Finished);
        assert_eq!(rise.update(2, 80922, 51), Playback::Finished);
        assert_eq!(rise.update(2, 5220, 51), Playback::Finished);
    }

    #[test]
    fn can_recall_during_an_attack_but_not_gesture_or_interrupt_damage() {
        let actor = handle(2);
        let mut state = State::default();
        let mut signals = Signals::default();
        let recall = || AgentAction::new(None, 10, 1).unwrap();
        let pose = AgentAction::new(Some(22), 11, 1).unwrap();
        let attack = Some(434_030_100);
        assert_eq!(state.dispatch_agent(actor, pose, None, attack, &mut signals), Err("busy"));
        assert_eq!(state.dispatch_agent(actor, recall(), None, Some(80_220), &mut signals), Err("busy"));
        state.dispatch_agent(actor, recall(), None, attack, &mut signals).unwrap();
    }

    #[test]
    fn rejected_replacement_preserves_the_original_action_and_watch() {
        let mut state = State::default();
        let mut signals = Signals::default();
        let actor = handle(2);
        let recall = || AgentAction::new(None, 10, 1).unwrap();
        let pose = || AgentAction::new(Some(22), 11, 1).unwrap();
        let idle = Some(3_000_000);
        state.dispatch_agent(actor, recall(), None, idle, &mut signals).unwrap();
        for expected in [None, Some(Some(60))] {
            assert_eq!(state.dispatch_agent(actor, pose(), expected, idle, &mut signals), Err("busy"));
        }
        assert_eq!(
            state.dispatch_agent(handle(1), pose(), Some(None), idle, &mut Signals::default()),
            Err("busy")
        );
        let resummoned = AgentAction::new(Some(22), 11, 2).unwrap();
        assert_eq!(
            state.dispatch_agent(actor, resummoned, Some(None), idle, &mut signals),
            Err("busy")
        );
        signals.reject = Some(AGENT_POINT_DOWN);
        assert_eq!(
            state.dispatch_agent(actor, pose(), Some(None), idle, &mut signals),
            Err("unavailable")
        );
        assert_eq!(state.agents[&actor].issued, 10);
        assert_eq!(signals.active, [AGENT_WATCH, AGENT_RECALL]);
        signals.reject = None;
        state.dispatch_agent(actor, pose(), Some(None), idle, &mut signals).unwrap();
        assert_eq!(signals.active, [AGENT_WATCH, AGENT_POINT_DOWN]);
        assert_eq!(
            state.dispatch_agent(actor, recall(), Some(Some(22)), Some(80220), &mut signals),
            Err("busy")
        );
        assert_eq!(state.agents[&actor].issued, 11);
        assert_eq!(signals.active, [AGENT_WATCH, AGENT_POINT_DOWN]);
    }

    #[test]
    fn replacement_never_rearms_a_hit_or_replays_a_pending_pulse() {
        let mut state = State::default();
        let actor = handle(2);
        let mut signals = Signals { reject: Some(AGENT_RECALL), ..Signals::default() };
        let recall = |at| AgentAction::new(None, at, 1).unwrap();
        let idle = Some(0);
        assert_eq!(
            state.dispatch_agent(actor, recall(10), None, idle, &mut signals),
            Err("unavailable")
        );
        assert!(signals.active.is_empty() && state.agents.is_empty());
        signals.reject = None;
        state.dispatch_agent(actor, recall(11), None, idle, &mut signals).unwrap();
        state.dispatch_agent(actor, recall(12), Some(None), idle, &mut signals).unwrap();
        assert_eq!(signals.active, [AGENT_WATCH, AGENT_RECALL]);
        signals.remove(AGENT_WATCH);
        assert_eq!(
            state.dispatch_agent(actor, recall(13), Some(None), idle, &mut signals),
            Err("busy")
        );
        assert_eq!(state.agents[&actor].issued, 12);
        assert_eq!(signals.active, [AGENT_RECALL]);
    }

    #[test]
    fn agent_completion_requires_the_correct_clip_its_tail_and_a_clean_exit() {
        let mut one = AgentAction::new(Some(60), 10, 1).unwrap();
        let mut two = AgentAction::new(Some(22), 10, 2).unwrap();
        let start = Some(("running", "animation_started"));
        let interrupted = Some(("failed", "interrupted"));
        let idle = Some((3_000_000, 0.0, 1.0));
        assert_eq!(one.observe(11, true, idle), None);
        assert_eq!(two.observe(11, true, Some((80600, 0.1, 3.0))), None);
        assert_eq!(one.observe(12, true, Some((80600, 0.0, 3.0))), start);
        assert_eq!(two.observe(12, true, Some((80220, 0.0, 5.0))), start);
        assert_eq!(one.observe(14, false, Some((80600, 0.1, 3.0))), interrupted);
        assert_eq!(two.observe(310, true, Some((80220, 4.98, 5.0))), None);
        assert_eq!(two.observe(311, true, idle), Some(("completed", "animation_finished")));

        for (end, watching, exit) in [
            (0.1, true, idle), // premature return to idle
            (f32::NAN, true, idle),
            (4.98, false, idle), // hit on the last frame
            (4.98, true, Some((5220, 0.0, 1.0))), // direct hit animation
        ] {
            let mut action = AgentAction::new(Some(22), 20, 1).unwrap();
            assert_eq!(action.observe(21, true, Some((80220, 0.0, 5.0))), start);
            assert_eq!(action.observe(22, true, Some((80220, end, 5.0))), None);
            assert_eq!(action.observe(23, watching, exit), interrupted);
        }
    }

    #[test]
    fn recall_retries_cannot_stay_in_phase_with_ownership_heartbeats() {
        for start in 0..15 {
            let mut action = AgentAction::new(None, start, 1).unwrap();
            let retries: Vec<_> = (start + 1..=start + 60).filter(|&frame| {
                if !action.recall_due(frame) { return false; }
                action.issued = frame;
                true
            }).collect();
            assert!(retries.iter().any(|&frame| frame % 15 != 0));
        }
    }

    #[test]
    fn declined_gesture_is_busy_and_unresolved_recall_expires_locally() {
        let mut pose = AgentAction::new(Some(22), 30, 1).unwrap();
        let idle = Some((0, 0.0, 1.0));
        assert_eq!(pose.observe(74, true, idle), None);
        assert_eq!(pose.observe(75, true, idle), Some(("failed", "busy")));
        let mut recall = AgentAction::new(None, 30, 1).unwrap();
        assert!(!recall.orphaned(31));
        assert_eq!(recall.observe(31, true, idle), None);
        assert!(!recall.orphaned(32));
        assert!(recall.orphaned(33));
        assert_eq!(recall.observe(33, false, idle), Some(("failed", "interrupted")));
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

// Positioning shares the actor reservation, not the pulse or stop-attack
// behavior of recall. Player commands, world resets and orphan cleanup already
// release this reservation together with its activation effect and guard.
pub(crate) fn reserve_position(chr: &mut ChrIns, signal: i32, frame: u64) -> Result<(), &'static str> {
    let handle = chr.field_ins_handle;
    if !available() || !crate::agent::enabled() {
        return Err("unavailable");
    }
    if companion_command::active()
        || !grounded(chr)
        || crate::movement::menu_open()
        || crate::autonomy::supporting(handle)
        || crate::autonomy::retaliating(handle)
        || crate::loot::actor_busy(handle)
    {
        return Err("busy");
    }
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    if st.actors.contains_key(&handle) || st.agents.contains_key(&handle) || has_effect(chr, AGENT_WATCH) {
        return Err("busy");
    }
    let mut action = AgentAction::new(None, frame, chr as *const ChrIns as usize)?;
    action.signal = signal;
    if !chr.apply(AGENT_WATCH) {
        return Err("unavailable");
    }
    st.agents.insert(handle, action);
    Ok(())
}

// A hit interrupts a one-shot. A standing order can resume on this same actor
// after the native damage reaction, but never after ownership was revoked.
pub(crate) fn keep_position(
    chr: &mut ChrIns,
    signal: i32,
    frame: u64,
    persistent: bool,
) -> Result<bool, &'static str> {
    let mut st = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let Some(action) = st.agents.get_mut(&chr.field_ins_handle)
        .filter(|a| a.owns_actor(chr) && a.signal == signal)
    else {
        return Err("interrupted");
    };
    action.last_progress = frame;
    if has_effect(chr, AGENT_WATCH) {
        Ok(false)
    } else if persistent && chr.apply(AGENT_WATCH) {
        Ok(true)
    } else {
        Err("interrupted")
    }
}
