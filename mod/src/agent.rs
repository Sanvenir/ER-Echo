//! Opt-in Agent v2. Only tick() resolves game handles. The network thread never
//! sees a game pointer, and queued work is bound to a specific observation.
use std::collections::{HashMap, VecDeque};
use std::path::{Path, PathBuf};
use std::sync::{atomic::Ordering, Mutex, OnceLock};
use std::time::Instant;

use eldenring::cs::{ChrIns, FieldInsHandle, WorldChrMan};
use fromsoftware_shared::FromStatic;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::{agent_link, companion_command, dist3, gesture, roster, spirit, world_pos};

mod battle;
mod casting;
mod control;
mod dialogue;
mod formation;
pub(crate) use control::controlled;
pub(crate) use casting::covers_player;
mod position;
mod scout;
mod travel;
mod senses;
mod spells;

// Published separately so automatic healing/looting never has to take
// the session lock that dispatches game actions.
static FOCUSING: Mutex<Vec<Handle>> = Mutex::new(Vec::new());
pub(crate) fn focusing(handle: Handle) -> bool {
    FOCUSING
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .contains(&handle)
}

const CONTROLLER: &str = "local_role";
const GESTURES: [i32; 5] = [20, 22, 23, 60, 92];
const LEGACY_GESTURES: [i32; 2] = [22, 60];
static RUNTIME: OnceLock<Mutex<Runtime>> = OnceLock::new();

struct Settings {
    port: u16,
    directory: PathBuf,
    slots: Vec<usize>,
    perception: String,
}

fn settings(text: &str) -> Result<Option<Settings>, &'static str> {
    let mut pairs = HashMap::new();
    let mut section = false;
    for line in text.trim_start_matches('\u{feff}').lines().map(str::trim) {
        if line.starts_with('[') {
            section = line.eq_ignore_ascii_case("[agent]");
        } else if section && !line.starts_with([';', '#']) {
            if let Some((name, value)) = line.split_once('=') {
                pairs.insert(name.trim().to_ascii_lowercase(), value.trim());
            }
        }
    }
    match pairs.get("enabled").copied().unwrap_or("false") {
        "false" | "0" => return Ok(None),
        "true" | "1" => (),
        _ => return Err("invalid enabled setting"),
    }
    let port = pairs
        .get("port")
        .unwrap_or(&"7811")
        .parse()
        .ok()
        .filter(|p| *p != 0)
        .ok_or("invalid port")?;
    let mut slots = Vec::new();
    for item in pairs
        .get("slots")
        .unwrap_or(&"")
        .split([',', ' '])
        .filter(|s| !s.is_empty())
    {
        let n: usize = item.parse().map_err(|_| "invalid slot")?;
        if !(1..=roster::MAX_SLOTS).contains(&n) {
            return Err("invalid slot");
        }
        slots.push(n);
    }
    let perception = match pairs.get("perception").copied().unwrap_or("open") {
        "shared" | "open" => "open",
        "party" => "party",
        _ => return Err("invalid perception"),
    };
    let directory = pairs
        .get("directory")
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("ER_ECHO_AGENT_DIR").map(PathBuf::from))
        .or_else(|| {
            std::env::var_os("LOCALAPPDATA").map(|s| PathBuf::from(s).join(r"ER-Echo\agent"))
        })
        .ok_or("missing directory")?;
    if !directory.is_absolute() || directory.to_string_lossy().starts_with(r"\\") {
        return Err("expected a local absolute directory");
    }
    Ok(Some(Settings {
        port,
        directory,
        slots,
        perception: perception.to_string(),
    }))
}

/// True reserves IPC for v2, including when a requested configuration is invalid.
pub(crate) fn start(path: &Path) -> bool {
    let cfg = match settings(&std::fs::read_to_string(path).unwrap_or_default()) {
        Ok(None) => return false,
        Err(e) => {
            log::error!("agent disabled: {e}");
            return true;
        }
        Ok(Some(cfg)) => cfg,
    };
    let addr = format!("127.0.0.1:{}", cfg.port);
    log::info!(
        "agent v2 {addr} slots={:?} perception={}",
        cfg.slots,
        cfg.perception
    );
    agent_link::start(addr, cfg.directory.clone());
    let _ = RUNTIME.set(Mutex::new(Runtime::new(cfg)));
    true
}
pub(crate) fn enabled() -> bool {
    RUNTIME.get().is_some()
}

type Pos = (f32, f32, f32);
type Handle = FieldInsHandle;

// Reusing a summon slot can also reuse the field handle. The pointer is
// compared only in-process, never dereferenced later or sent to the Bridge.
#[derive(Clone, Copy, PartialEq, Eq)]
struct Spawn(Handle, usize);

fn spawn(chr: &ChrIns) -> Spawn {
    Spawn(chr.field_ins_handle, chr as *const _ as usize)
}

fn dismissing() -> bool {
    crate::DISMISS_AT.load(Ordering::Acquire) != 0
        || crate::RESUMMON_AT.load(Ordering::Acquire) != 0
}
type Status = (&'static str, &'static str);

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct Target {
    slot: usize,
    actor_id: String,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct Context {
    session_id: String,
    controller_id: String,
    world_id: String,
    control_seq: u64,
    snapshot_seq: u64,
    sample_ms: u64,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Args {
    request_id: String,
    context: Context,
    ttl_ms: u64,
    targets: Vec<Target>,
    mode: Option<String>,
    gesture_id: Option<i32>,
    cancel_id: Option<String>,
    policy: Option<battle::Policy>,
    plan: Option<position::Plan>,
    spell: Option<casting::Request>,
    rule: Option<casting::Rule>,
    expression: Option<Expression>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Expression {
    name: String,
    hold_ms: u64,
}
impl Expression {
    fn gesture(&self) -> Option<i32> {
        let id = match self.name.as_str() {
            "cheer" | "happy" => 60,
            "point_down" => 22,
            "point" => 20,
            "beckon" => 23,
            "rest" | "calm" => 92,
            _ => return None,
        };
        (self.hold_ms == 0 || (id == 92 && (500..=10000).contains(&self.hold_ms))).then_some(id)
    }
}

fn valid_id(s: &str) -> bool {
    (1..=64).contains(&s.len())
        && s.bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-'))
}
fn parse(call: &Value) -> Option<Args> {
    if call.as_object()?.len() != 2 {
        return None;
    }
    let fields = &call["arguments"];
    if fields.as_object()?.len() != 5 {
        return None;
    }
    let mut a: Args = serde_json::from_value(fields.clone()).ok()?;
    let ctx = &a.context;
    const MAX: u64 = (1u64 << 53) - 1;
    if !valid_id(&ctx.world_id)
        || !valid_id(&ctx.controller_id)
        || ctx.session_id.len() != 32
        || !ctx
            .session_id
            .bytes()
            .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
        || !(1..=MAX).contains(&ctx.snapshot_seq)
        || !(1..=MAX).contains(&ctx.control_seq)
        || ctx.sample_ms > MAX
    {
        return None;
    }
    let mut mask = 0u16;
    if !valid_id(&a.request_id)
        || !(if a.rule.is_some() {
            1000..=120000
        } else {
            100..=15000
        })
        .contains(&a.ttl_ms)
        || !(1..=roster::MAX_SLOTS).contains(&a.targets.len())
    {
        return None;
    }
    for t in &a.targets {
        if !(1..=roster::MAX_SLOTS).contains(&t.slot)
            || mask & (1 << t.slot) != 0
            || !valid_id(&t.actor_id)
        {
            return None;
        }
        mask |= 1 << t.slot;
    }
    match call["tool"].as_str()? {
        "move" if a.mode.as_deref() == Some("recall") => (),
        "gesture" if a.gesture_id.is_some_and(|id| (0..=999).contains(&id)) => (),
        "gesture" if a.expression.is_some() => {
            a.gesture_id = Some(a.expression.as_ref()?.gesture()?);
        }
        "cast"
            if a.spell.as_ref().is_some_and(|s| s.valid())
                && fields["spell"].get("enemy_id").is_some() =>
        {
            ()
        }
        "set_rule" if a.rule.as_ref().is_some_and(|r| r.valid()) => (),
        "cancel" if a.cancel_id.as_deref().is_some_and(valid_id) => (),
        "focus"
            if a.policy.as_ref().is_some_and(|p| p.valid())
                && fields["policy"].get("enemy_id").is_some() =>
        {
            ()
        }
        "position" if a.plan.as_ref().is_some_and(|p| p.valid()
            && (p.mode != "scout" || a.ttl_ms <= 8000)
            && (a.targets.len() == 1 || !matches!(p.mode.as_str(), "formation" | "disband" | "scout"))) => (),
        _ => return None,
    }
    Some(a)
}

struct Record {
    call: Value,
    revision: u64,
    rows: Vec<Value>,
    rejection: Option<&'static str>,
}
struct Task {
    target: Target,
    handle: Spawn,
    id: String,
    gesture: Option<i32>,
    deadline: u64,
    start_pos: Option<Pos>,
    focus: Option<battle::Order>,
    position: Option<position::Order>,
    scout: Option<scout::Trip>,
    cast: Option<casting::Order>,
}
impl Task {
    fn stop(&mut self, chr: &mut ChrIns, frame: u64) {
        if let Some(order) = self.cast.as_mut() {
            order.stop(chr, frame);
        } else if let Some(order) = self.focus.as_mut() {
            order.stop(chr);
        } else if let Some(order) = self.position.as_mut() {
            order.stop(chr, frame);
        } else {
            gesture::agent_stop(chr, self.gesture, frame);
        }
    }
}
struct Actor {
    handle: Spawn,
    target: Target,
    hp: i32,
    pos: Option<Pos>,
}
#[derive(Default)]
struct Session {
    id: String,
    slot_mask: Option<u16>,
    world: u64,
    control: &'static str,
    control_seq: u64,
    lease_seq: u64,
    dialogue: dialogue::Continuity,
    order_seq: u64,
    seq: u64,
    actor_seq: u64,
    cursor: u64,
    history: VecDeque<(Context, Vec<Target>, Vec<String>)>,
    field: battle::Field,
    rescue: casting::Rescue,
    open: bool,
    events: VecDeque<Value>,
    records: HashMap<String, Record>,
    tasks: HashMap<usize, Task>,
    formations: HashMap<usize, formation::Formation>,
    travel: travel::Course,
    cease: HashMap<usize, (Target, &'static str)>,
    // Standing preferences belong to this particular actor and control lease.
    // The voice host issues a fresh, ordinary cast for each rescue.
    watches: HashMap<usize, (Target, casting::Rule)>,
    actors: Vec<Actor>,
    low: bool,
    player_hp: Option<i32>,
    player_pos: Option<Pos>,
    locked: Option<Handle>,
}

fn pos(chr: &ChrIns) -> Option<Pos> {
    world_pos(chr).filter(|(x, y, z)| x.is_finite() && y.is_finite() && z.is_finite())
}
fn point(p: Option<Pos>) -> Value {
    p.map_or(Value::Null, |(x, y, z)| json!({"x":x,"y":y,"z":z}))
}
fn distance(a: Option<Pos>, b: Option<Pos>) -> Option<f32> {
    let d = dist3(a?, b?);
    (d <= 100000.).then_some(d)
}
pub(super) fn vitals(chr: &ChrIns) -> Option<(i32, i32, i32, i32)> {
    let data = unsafe { chr.modules.as_ref().data.as_ptr().as_ref()? };
    Some((
        data.hp.max(0),
        data.max_hp.max(1),
        data.fp.max(0),
        data.max_fp.max(0),
    ))
}
fn stats(
    v: (i32, i32, i32, i32),
    at: Option<Pos>,
    prev: Option<Pos>,
    animation: Option<i32>,
) -> Value {
    let (hp, max_hp, fp, max_fp) = v;
    let clip = animation.filter(|id| *id >= 0).map(|id| id % 1_000_000);
    let action = if hp == 0 {
        "down"
    } else if matches!(clip, Some(80_000..=89_999)) {
        "gesture"
    } else if distance(at, prev).is_some_and(|d| d > 0.05) {
        "moving"
    } else if clip == Some(0) && at.is_some() && prev.is_some() {
        "idle"
    } else {
        "unknown"
    };
    json!({"hp":hp,"max_hp":max_hp,"fp":fp,"max_fp":max_fp,"pos":point(at),"action":action})
}

// Spawning and applying a saved profile can lower the HP cap. A companion
// that is still at full health did not lose any of its available HP.
fn health_loss(old_hp: i32, hp: i32, max_hp: i32) -> Option<&'static str> {
    if hp >= old_hp.min(max_hp) {
        None
    } else if hp == 0 {
        Some("death")
    } else {
        Some("hit")
    }
}

impl Session {
    fn event(&mut self, now: u64, kind: &str, subject: Option<&Target>, key: Option<&str>) {
        self.cursor += 1;
        if self.events.len() == 32 {
            self.events.pop_front();
        }
        self.events.push_back(json!({"seq":self.cursor,"sample_ms":now,"kind":kind,"subject":subject,"request_id":key}));
    }

    fn player_health(&mut self, hp: i32, max: i32, now: u64) {
        let low = i64::from(hp) * 10 <= i64::from(max) * 4;
        if let Some(old) = self.player_hp {
            if let Some(kind) = health_loss(old, hp, max) {
                self.event(now, kind, None, None);
            }
            if hp > 0 && !self.low && low {
                self.event(now, "player_low_hp", None, None);
                self.low = true;
            }
        } else {
            self.low = low;
        }
        if i64::from(hp) * 2 > i64::from(max) {
            self.low = false;
        }
        self.player_hp = Some(hp);
    }

    fn change_world(&mut self) {
        self.tasks.clear();
        self.formations.clear();
        self.travel.clear();
        self.cease.clear();
        self.watches.clear();
        self.world += 1;
        self.actors.clear();
        self.events.clear();
        self.cursor = 0;
        self.history.clear();
        self.field.reset();
        self.rescue = casting::Rescue::default();
        self.player_hp = None;
        self.player_pos = None;
        self.locked = None;
        self.low = false;
    }

    fn observe(
        &mut self,
        world: &WorldChrMan,
        cfg: &Settings,
        now: u64,
    ) -> (Value, Vec<Value>, Vec<Value>) {
        let mode = cfg.perception.as_str();
        let Some(host) = world.main_player.as_ref() else {
            return (Value::Null, vec![], vec![]);
        };
        let body = &host.chr_ins;
        let at = pos(body);
        let mut player = if let Some(v) = vitals(body) {
            self.player_health(v.0, v.1, now);
            stats(v, at, self.player_pos, gesture::clip(body).map(|c| c.0))
        } else {
            Value::Null
        };
        self.player_pos = at;
        let locked = (mode != "party" && body.is_locked_on).then_some(host.locked_on_enemy);
        self.open = mode == "open";
        let previous = std::mem::take(&mut self.actors);
        let mut members = Vec::new();
        for chr in world
            .summon_buddy_chr_set
            .characters()
            .filter(|c| !dismissing() && spirit::is_clone(c))
        {
            let Some(index) = spirit::companion_slot(world, chr).filter(|i| *i < roster::MAX_SLOTS)
            else {
                continue;
            };
            let Some(v) = vitals(chr) else { continue };
            let slot = index + 1;
            if self.actors.iter().any(|a| a.target.slot == slot) {
                continue;
            }
            let handle = spawn(chr);
            let prev = previous
                .iter()
                .find(|a| a.handle == handle && a.target.slot == slot && !(a.hp == 0 && v.0 > 0));
            let target = if let Some(old) = prev {
                if let Some(kind) = health_loss(old.hp, v.0, v.1) {
                    self.event(now, kind, Some(&old.target), None);
                }
                old.target.clone()
            } else {
                self.actor_seq += 1;
                let t = Target {
                    slot,
                    actor_id: format!("A{}", self.actor_seq),
                };
                self.event(now, "summoned", Some(&t), None);
                t
            };
            let p = pos(chr);
            let task = self.tasks.get(&slot).filter(|t| t.target == target);
            let mut row = stats(
                v,
                p,
                prev.and_then(|old| old.pos),
                gesture::clip(chr).map(|c| c.0),
            );
            let name = crate::CLONE_PROFILES
                .lock()
                .ok()
                .and_then(|profiles| {
                    let profile = roster::slot_for_clone(index, profiles.len()) as usize;
                    profiles
                        .get(profile)
                        .map(|p| p.name.chars().take(128).collect::<String>())
                })
                .unwrap_or_default();
            row["name"] = json!(name);
            row["target"] = json!(target);
            row["distance_m"] = json!(distance(at, p));
            row["task_id"] = json!(task.map(|t| t.id.as_str()));
            let formation = self.formations.get(&slot)
                .filter(|f| f.matches(&target, handle) && v.0 > 0 && self.owns(cfg, slot));
            if let Some(f) = formation {
                row["formation"] = f.view();
            }
            let navigation = task.and_then(|t| t.focus.as_ref().map(battle::Order::navigation)
                .or_else(|| t.position.as_ref().map(position::Order::navigation)))
                .or_else(|| formation.and_then(formation::Formation::navigation));
            row["navigation"] = json!(navigation.unwrap_or("none"));
            row["occupancy"] = json!(if formation.is_some_and(|f| f.moving(&target)) {
                "position"
            } else { control::occupancy(chr, task) });
            row["exclusive"] = json!(self.owns(cfg, slot) && v.0 > 0);
            row["native_combat"] = json!(self.owns(cfg, slot) && v.0 > 0
                && self.can_defend(slot, &target, now));
            row["combat_order"] = json!(self.cease.get(&slot)
                .filter(|(actor, _)| *actor == target).map_or("free", |(_, mode)| *mode));
            if let Some((_, rule)) = self.watches.get(&slot).filter(|(actor, _)| *actor == target) {
                row["rescue_rule"] = rule.view();
            }
            row["spells"] = Value::Array(spells::list(chr));
            if task
                .and_then(|t| t.cast.as_ref())
                .is_some_and(casting::Order::casting)
            {
                row["action"] = json!("casting");
            }
            members.push(row);
            self.actors.push(Actor {
                handle,
                target,
                hp: v.0,
                pos: p,
            });
        }
        for old in previous {
            if !self.actors.iter().any(|a| a.target == old.target) {
                self.event(now, "gone", Some(&old.target), None);
            }
        }
        let enemies = self.contacts(world, mode, now, locked, &mut player, &mut members);
        let observed = locked.filter(|_| {
            enemies
                .first()
                .is_some_and(|e| e["source"] == "player_lock")
        });
        if observed != self.locked {
            self.event(now, "lock_changed", None, None);
            self.locked = observed;
        }
        members.sort_by_key(|m| m["target"]["slot"].as_u64());
        (player, members, enemies)
    }

    fn grants(&self, cfg: &Settings) -> Vec<Target> {
        if self.control != "ready" {
            return vec![];
        }
        self.actors
            .iter()
            .filter(|a| a.hp > 0 && self.owns(cfg, a.target.slot))
            .map(|a| a.target.clone())
            .collect()
    }
    fn snapshot(&mut self, cfg: &Settings, world: Option<&WorldChrMan>, now: u64) {
        if let Some(at) = crate::agent_timing::now() {
            log::info!(
                "agent_perf snapshot={} qpc_ns={at} sample_ms={now}",
                self.seq + 1
            );
        }
        let (player, party, enemies) = if let Some(world) = world {
            self.observe(world, cfg, now)
        } else {
            (Value::Null, vec![], vec![])
        };
        let support = companion_command::installed() && !crate::SAFE_MODE.load(Ordering::Acquire);
        self.publish(cfg, now, player, party, enemies, support);
    }

    fn publish(
        &mut self,
        cfg: &Settings,
        now: u64,
        player: Value,
        party: Vec<Value>,
        enemies: Vec<Value>,
        support: bool,
    ) {
        self.seq += 1;
        let context = Context {
            session_id: self.id.clone(),
            controller_id: CONTROLLER.into(),
            world_id: format!("W{}", self.world),
            control_seq: self.control_seq,
            snapshot_seq: self.seq,
            sample_ms: now,
        };
        let grants = self.grants(cfg);
        let mut capabilities = json!({"recall":support,"cancel":support,
            "gesture_ids":if !support { &[][..] } else if cfg!(test) {&LEGACY_GESTURES[..]} else {&GESTURES[..]}});
        if !cfg!(test) {
            capabilities["focus"] =
                json!(support && cfg.perception != "party" && battle::available());
            capabilities["position"] = json!(support && position::available());
            if capabilities["position"] == true {
                capabilities["formation"] = json!(true);
                capabilities["scout"] = json!(true);
                capabilities["travel_heading"] = json!(true);
            }
            let magic = support && casting::available();
            capabilities["cast"] = json!(magic);
            capabilities["set_rule"] = json!(magic);
        }
        // Move the assembled observations directly. Re-serializing each nested
        // Value through json! doubles the per-sample work on large parties.
        let mut payload = json!({"v":2,"type":"snapshot","frame":{
            "context":context,"control":self.control,"perception":cfg.perception,"grants":grants,
            "cursor":self.cursor
        }});
        let wire = &mut payload["frame"];
        if let Some(generation) = self.dialogue.generation() {
            wire["dialogue_generation"] = json!(generation);
        }
        wire["player"] = player;
        if capabilities["travel_heading"] == true {
            self.travel.publish(&mut wire["player"], &self.actors, &grants);
        }
        wire["party"] = Value::Array(party);
        wire["events"] = Value::Array(self.events.iter().cloned().collect());
        wire["candidates"] = Value::Array(enemies);
        wire["abilities"] = capabilities;
        while self
            .history
            .front()
            .is_some_and(|(c, ..)| now.saturating_sub(c.sample_ms) > 2000)
        {
            self.history.pop_front();
        }
        self.history.push_back((
            context,
            grants,
            self.field.visible.iter().map(|e| e.id.clone()).collect(),
        ));
        agent_link::send(&self.id, payload);
    }

    fn reject(&self, key: &str, code: &str) {
        agent_link::send(
            &self.id,
            json!({"v":2,"type":"rejected","session_id":self.id,
            "request_id":key,"error":{"ok":false,"code":code}}),
        );
    }
    fn reply(&self, key: &str) {
        let Some(record) = self.records.get(key) else {
            return self.reject(key, "not_found");
        };
        if record.call["arguments"]["context"]["world_id"] != format!("W{}", self.world) {
            return self.reject(key, "not_found");
        }
        if let Some(code) = record.rejection {
            return self.reject(key, code);
        }
        agent_link::send(
            &self.id,
            json!({"v":2,"type":"result","session_id":self.id,
            "receipt":{"request_id":key,"revision":record.revision,"outcomes":record.rows}}),
        );
    }
    fn report(&mut self, task: &Task, status: Status, now: u64) {
        let Some(record) = self.records.get_mut(&task.id) else {
            return;
        };
        let Some(row) = record
            .rows
            .iter_mut()
            .find(|r| r["target"]["slot"] == task.target.slot)
        else {
            return;
        };
        if row["state"] == status.0 && row["code"] == status.1 {
            return;
        }
        row["state"] = json!(status.0);
        row["code"] = json!(status.1);
        record.revision += 1;
        if let Some(at) = crate::agent_timing::now() {
            log::info!(
                "agent_perf stage=result request_id={} qpc_ns={at} slot={} state={} code={}",
                task.id,
                task.target.slot,
                status.0,
                status.1
            );
        }
        self.reply(&task.id);
        self.event(now, "result_changed", Some(&task.target), Some(&task.id));
        log::info!(
            "agent: slot={} result={}/{}",
            task.target.slot,
            status.0,
            status.1
        );
    }
    fn check_new(&self, a: &Args, cfg: &Settings, now: u64) -> Result<(), &'static str> {
        if self.control != "ready" || a.context.control_seq != self.control_seq {
            return Err("preempted");
        }
        let Some((_, original, contacts)) = self.history.iter().find(|(ctx, ..)| ctx == &a.context)
        else {
            return Err("stale");
        };
        let age = now.saturating_sub(a.context.sample_ms);
        if age > 2000 || age >= a.ttl_ms {
            return Err("stale");
        }
        let current = self.grants(cfg);
        if !a
            .targets
            .iter()
            .all(|t| original.contains(t) && current.contains(t))
        {
            return Err("not_granted");
        }
        if let Some(p) = &a.policy {
            if cfg.perception == "party" {
                return Err("unsupported");
            }
            if p.enemy_id
                .as_ref()
                .is_some_and(|id| !contacts.contains(id) || !self.field.has(id))
            {
                return Err("not_found");
            }
        }
        if let Some(id) = a.spell.as_ref().and_then(|s| s.enemy_id.as_ref()) {
            if cfg.perception == "party" {
                return Err("unsupported");
            }
            if !contacts.contains(id) || !self.field.has(id) {
                return Err("not_found");
            }
        }
        if a.gesture_id.is_some_and(|g| !GESTURES.contains(&g)) {
            return Err("unsupported");
        }
        if let Some(id) = &a.cancel_id {
            if !self
                .records
                .get(id)
                .is_some_and(|r| r.call["arguments"]["context"]["world_id"] == a.context.world_id)
            {
                return Err("not_found");
            }
        }
        Ok(())
    }

    fn command(
        &mut self,
        msg: Value,
        cfg: &Settings,
        now: u64,
        mut dispatch: impl FnMut(&mut Self, &Args, &Target) -> Status,
    ) {
        if msg["type"] == "query" {
            if msg["session_id"] == self.id {
                if let Some(key) = msg["request_id"].as_str().filter(|id| valid_id(id)) {
                    self.reply(key);
                }
            }
            return;
        }
        if msg["type"] != "command" {
            return;
        }
        let call = &msg["call"];
        let Some(a) = parse(call) else {
            if let Some(key) = call["arguments"]["request_id"]
                .as_str()
                .filter(|id| valid_id(id))
            {
                self.reject(key, "invalid");
            }
            return;
        };
        let key = &a.request_id;
        if a.context.session_id != self.id {
            return self.reject(key, "session_changed");
        }
        if a.context.controller_id != CONTROLLER {
            return self.reject(key, "not_granted");
        }
        if a.context.world_id != format!("W{}", self.world) {
            return self.reject(key, "world_changed");
        }
        if let Some(record) = self.records.get(key) {
            return if record.call == *call {
                self.reply(key)
            } else {
                self.reject(key, "id_conflict")
            };
        }
        if self.records.len() >= 4096 {
            return self.reject(key, "queue_full");
        }
        let rejection = self.check_new(&a, cfg, now).err();
        let mut rows = vec![];
        if rejection.is_none() {
            for target in &a.targets {
                let (state, code) = dispatch(self, &a, target);
                log::info!(
                    "agent: {} slot={} {state}/{code}",
                    call["tool"],
                    target.slot
                );
                rows.push(json!({"target":target,"state":state,"code":code}));
            }
        }
        self.records.insert(
            key.clone(),
            Record {
                call: call.clone(),
                revision: 1,
                rows,
                rejection,
            },
        );
        self.reply(key);
        if rejection.is_none() {
            self.event(now, "result_changed", None, Some(key));
        }
    }

    fn begin(
        &mut self,
        world: &WorldChrMan,
        a: &Args,
        target: &Target,
        frame: u64,
        now: u64,
    ) -> Status {
        let slot = target.slot;
        let Some(handle) = self
            .actors
            .iter()
            .find(|m| m.target == *target)
            .map(|m| m.handle)
        else {
            return ("failed", "actor_changed");
        };
        let Some(chr) = resolve(world, handle, slot) else {
            return ("failed", "actor_changed");
        };
        if let Some(cancel) = &a.cancel_id {
            if !self
                .tasks
                .get(&slot)
                .is_some_and(|t| t.id == *cancel && t.target == *target)
            {
                return ("failed", "not_active");
            }
            if let Some(mut old) = self.tasks.remove(&slot) {
                old.stop(chr, frame);
                self.report(&old, ("preempted", "cancelled"), now);
                self.formations.remove(&slot);
                self.cease.insert(slot, (target.clone(), "cease"));
            }
            return ("completed", "cancelled");
        }
        if !companion_command::living(chr) {
            return ("failed", "dead");
        }
        let mode = a.plan.as_ref().map(|p| p.mode.as_str());
        if mode == Some("disband") {
            self.release_formation(target, chr, frame);
            return ("completed", "formation_cleared");
        }
        let stopped = self.cease.get(&slot).is_some_and(|(t, _)| t == target);
        if mode == Some("formation") && stopped {
            return ("failed", "not_active");
        }
        if mode == Some("cease") && (self.tasks.contains_key(&slot) || stopped) {
            return ("failed", "busy");
        }
        if !companion_command::installed() || crate::SAFE_MODE.load(Ordering::Acquire) {
            return ("failed", "unavailable");
        }
        if !companion_command::grounded(chr) || crate::movement::menu_open() {
            control::log_busy(slot, chr);
            return ("failed", "busy");
        }
        if mode == Some("resume") {
            if !self.cease.get(&slot).is_some_and(|(t, _)| t == target) {
                return ("failed", "not_active");
            }
            if self.tasks.get(&slot).is_some_and(|t| t.position.is_some()
                || (t.focus.is_none() && t.cast.is_none() && t.gesture.is_none())) {
                if let Some(mut old) = self.tasks.remove(&slot) {
                    old.stop(chr, frame);
                    self.report(&old, ("preempted", "superseded"), now);
                }
            }
            self.cease.remove(&slot);
            log::info!("agent combat: slot={slot} free");
            return ("completed", "resumed");
        }
        if let Some(rule) = a.rule.as_ref().filter(|r| r.standing.is_some()) {
            if rule.standing == Some(false) {
                self.watches.remove(&slot);
                return ("completed", "rule_disabled");
            }
            if let Err(code) = casting::Order::prepare(a, slot, world, chr, &self.field, now) {
                return ("failed", code);
            }
            self.watches.insert(slot, (target.clone(), rule.clone()));
            log::info!("agent rescue: slot={slot} enabled {}", rule.view());
            return ("completed", "rule_enabled");
        }
        if let Some(plan) = a.plan.as_ref().filter(|p| p.mode == "formation") {
            return self.set_formation(world, target, chr, plan, frame, now);
        }
        // A model's optional excursion may never replace a newer player
        // order, release a standing offset, or wake a stopped companion.
        let scout = if mode == Some("scout") {
            if stopped || self.tasks.contains_key(&slot) || self.formations.contains_key(&slot)
                || control::occupancy(chr, None) != "free"
            {
                return ("failed", "busy");
            }
            match scout::Trip::start(world, chr, slot, &self.field, &self.travel, a.context.sample_ms, now) {
                Ok(trip) => Some(trip),
                Err(reason) => {
                    log::info!("agent scout: slot={slot} declined reason={reason}");
                    return ("failed", "interrupted");
                }
            }
        } else {
            None
        };
        // Give up just the background reservation before any foreground
        // busy checks. A declined request leaves the preference intact.
        if let Some(f) = self.formations.get_mut(&slot).filter(|f| f.matches(target, handle)) {
            f.pause(chr, frame, now);
        }
        let claims: Vec<_> = self
            .tasks
            .values()
            .filter(|t| t.target.slot != slot)
            .filter_map(|t| t.focus.as_ref().map(|f| f.selected.0))
            .collect();
        let focus = if let Some(policy) = &a.policy {
            if crate::autonomy::supporting(handle.0)
                || crate::autonomy::retaliating(handle.0)
                || crate::loot::actor_busy(handle.0)
                || (!self.tasks.contains_key(&slot) && gesture::actor_busy(handle.0))
            {
                control::log_busy(slot, chr);
                return ("failed", "busy");
            }
            match battle::Order::prepare(policy, slot, chr, &self.field, &claims, now) {
                Ok(f) => Some(f),
                Err(e) => return ("failed", e),
            }
        } else {
            None
        };
        if a.plan.is_some() && !position::available() {
            return ("failed", "unavailable");
        }
        let cast = if a.spell.is_some() || a.rule.is_some() {
            if crate::autonomy::supporting(handle.0)
                || crate::autonomy::retaliating(handle.0)
                || crate::loot::actor_busy(handle.0)
                || (!self.tasks.contains_key(&slot) && gesture::actor_busy(handle.0))
            {
                control::log_busy(slot, chr);
                return ("failed", "busy");
            }
            match casting::Order::prepare(a, slot, world, chr, &self.field, now) {
                Ok(order) => Some(order),
                Err(code) => return ("failed", code),
            }
        } else {
            None
        };
        // A retreat has no offset. Use the moving host as the native
        // navigation target, including across slopes. A projected point at
        // the actor's elevation may be on the wrong side of the terrain.
        let relative_plan = a.plan.as_ref().filter(|p| !p.retreat());
        let plain = focus.is_none() && relative_plan.is_none() && cast.is_none();
        let replacing = self
            .tasks
            .get(&slot)
            .filter(|t| {
                t.handle == handle
                    && t.focus.is_none()
                    && t.position.is_none()
                    && t.cast.is_none()
                    && plain
            })
            .map(|t| t.gesture);
        if replacing.is_none() {
            if let Some(mut old) = self.tasks.remove(&slot) {
                if old.handle == handle {
                    old.stop(chr, frame);
                }
                self.report(&old, ("preempted", "superseded"), now);
            }
        }
        let position = if let Some(plan) = relative_plan {
            match position::Order::start(plan, world, chr, &self.travel, frame, now) {
                Ok(p) => Some(p),
                Err(e) => return ("failed", e),
            }
        } else {
            None
        };
        if plain {
            let result = match &a.expression {
                Some(e) => {
                    gesture::agent_begin_held(chr, a.gesture_id, frame, replacing, e.hold_ms)
                }
                None => gesture::agent_begin(chr, a.gesture_id, frame, replacing),
            };
            if let Err(code) = result {
                if code == "busy" {
                    control::log_busy(slot, chr);
                }
                return ("failed", code);
            }
        }
        if let Some(old) = self.tasks.remove(&slot) {
            self.report(&old, ("preempted", "superseded"), now);
        }
        if formation::superseded_by(a) {
            self.formations.remove(&slot);
        }
        if mode == Some("retreat") || a.spell.as_ref().is_some_and(|s| s.rescue()) {
            self.cease.insert(slot, (target.clone(), "retreat"));
            log::info!("agent combat: slot={slot} retreat");
        } else if mode == Some("cease") {
            self.cease.insert(slot, (target.clone(), "cease"));
            log::info!("agent combat: slot={slot} cease");
        } else if a.policy.is_some() || a.spell.as_ref().is_some_and(|spell| spell.enemy_id.is_some()) {
            self.cease.remove(&slot);
        }
        self.tasks.insert(
            slot,
            Task {
                target: target.clone(),
                handle,
                id: a.request_id.clone(),
                gesture: a.gesture_id,
                deadline: a.context.sample_ms + a.ttl_ms,
                start_pos: pos(chr),
                focus,
                position,
                scout,
                cast,
            },
        );
        ("accepted", "queued")
    }

    fn progress(
        &mut self,
        world: Option<&WorldChrMan>,
        frame: u64,
        now: u64,
        stop: Option<&'static str>,
    ) {
        if stop.is_some() {
            self.travel.clear();
            self.clear_formations(world, frame);
        }
        self.rescue.refresh(&self.tasks, now);
        if self.tasks.is_empty() {
            return;
        }
        let host = world
            .and_then(|w| w.main_player.as_ref())
            .and_then(|p| pos(&p.chr_ins));
        let count = world.map_or(0, |w| {
            w.summon_buddy_chr_set
                .characters()
                .filter(|c| companion_command::living(c))
                .count()
        });
        let current = std::mem::take(&mut self.tasks);
        let mut claims: Vec<_> = current
            .iter()
            .filter_map(|(s, t)| t.focus.as_ref().map(|f| (*s, f.selected.0)))
            .collect();
        let mut pending: Vec<_> = current.into_iter().collect();
        pending.sort_unstable_by_key(|(slot, _)| *slot);
        for (slot, mut task) in pending {
            let Some(chr) = world.and_then(|w| resolve(w, task.handle, slot)) else {
                // Losing the roster mapping must revoke an existing native order
                // on the old actor, never on a new occupant of the same slot.
                if let Some(chr) = world.and_then(|w| {
                    w.summon_buddy_chr_set
                        .characters()
                        .find(|c| spawn(c) == task.handle && spirit::is_clone(c))
                }) {
                    task.stop(chr, frame);
                }
                self.report(&task, ("preempted", stop.unwrap_or("actor_changed")), now);
                continue;
            };
            let mut state;
            if let Some(reason) = stop {
                state = Some(("preempted", reason));
            } else if !companion_command::living(chr) {
                state = Some(("failed", "dead"));
            } else if now >= task.deadline {
                state = Some(("expired", "deadline"));
            } else if let Some(reason) = task.scout.as_ref().and_then(|trip| {
                trip.check(world.unwrap(), chr, slot, &self.field, &self.travel, now).err()
            }) {
                log::info!("agent scout: slot={slot} stopped reason={reason}");
                state = Some(("failed", "interrupted"));
            } else if let Some(cast) = task.cast.as_mut() {
                state = cast.tick(
                    world.unwrap(),
                    chr,
                    &self.field,
                    frame,
                    now,
                    &mut self.rescue,
                    &self.actors,
                );
            } else if let Some(focus) = task.focus.as_mut() {
                let others: Vec<_> = claims
                    .iter()
                    .filter_map(|(s, h)| (*s != slot).then_some(*h))
                    .collect();
                state = if crate::movement::inventory_open() {
                    Some(("failed", "interrupted"))
                } else {
                    focus.tick(world.unwrap(), chr, &self.field, self.open, now, &others)
                };
                if let Some(x) = claims.iter_mut().find(|(s, _)| *s == slot) {
                    x.1 = focus.selected.0;
                }
            } else if let Some(order) = task.position.as_mut() {
                state = order.tick(world.unwrap(), chr, &self.travel, frame, now);
            } else {
                state = gesture::agent_progress(chr, task.gesture, frame);
                if state.is_none() && task.gesture.is_none() {
                    if let (Some(p), Some(anchor)) = (pos(chr), host) {
                        if companion_command::arrived(dist3(p, anchor), p.1 - anchor.1, count) {
                            state = Some(("completed", "arrived"));
                        } else if task.start_pos.is_some_and(|start| dist3(start, p) > 0.15) {
                            state = Some(("running", "moving"));
                        }
                    }
                }
            }
            if let Some(status) = state {
                self.report(&task, status, now);
                if status.0 != "running" {
                    task.stop(chr, frame);
                    continue;
                }
            }
            self.tasks.insert(slot, task);
        }
    }
}

fn resolve(world: &WorldChrMan, handle: Spawn, slot: usize) -> Option<&mut ChrIns> {
    world.summon_buddy_chr_set.characters().find(|chr| {
        spawn(chr) == handle
            && spirit::is_clone(chr)
            && spirit::companion_slot(world, chr) == Some(slot - 1)
    })
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Phase {
    Loading,
    Dead,
    Live,
}

impl Phase {
    fn advance(self, next: Phase, s: &mut Session, now: u64) {
        if self == next {
            return;
        }
        if self != Phase::Loading {
            if next == Phase::Dead {
                // The old world can still deliver death and final receipts,
                // but must not touch the summon manager during teardown.
                s.player_health(0, 1, now);
                s.actors.clear();
            } else {
                s.change_world();
            }
        }
    }
}

struct Runtime {
    cfg: Settings,
    start: Instant,
    session: Session,
    last_sample: u64,
    phase: Phase,
    load_counter: Option<i32>,
}
impl Runtime {
    fn new(cfg: Settings) -> Self {
        Self {
            cfg,
            start: Instant::now(),
            session: Session::default(),
            last_sample: 0,
            phase: Phase::Loading,
            load_counter: None,
        }
    }
    fn tick(&mut self, frame: u64) {
        let batch = agent_link::poll();
        let s = &mut self.session;
        if batch.is_none() && s.id.is_empty() {
            return;
        }
        let now = self.start.elapsed().as_millis() as u64;
        let counter = spirit::menu_load_counter();
        let transition = self.load_counter.is_some() && self.load_counter != counter;
        self.load_counter = counter;
        let candidate = if transition || crate::world_transition() {
            None
        } else {
            unsafe { WorldChrMan::instance() }.ok()
        };
        let phase = match candidate {
            None => Phase::Loading,
            Some(w)
                if spirit::player_hp(w) == Some(0)
                    || w.main_player
                        .as_ref()
                        .and_then(|p| vitals(&p.chr_ins))
                        .is_some_and(|v| v.0 == 0) =>
            {
                Phase::Dead
            }
            _ => Phase::Live,
        };
        let world = candidate.filter(|_| phase == Phase::Live);
        let Some(link) = batch else {
            s.progress(world, frame, now, Some("control_lost"));
            *s = Session::default();
            return;
        };
        if link.session_id != s.id {
            s.progress(world, frame, now, Some("control_lost"));
            self.phase = Phase::Loading;
            *s = Session {
                id: link.session_id,
                slot_mask: Some(link.slots),
                world: 1,
                ..Default::default()
            };
        }
        let phase_changed = self.phase != phase;
        self.phase.advance(phase, s, now);
        self.phase = phase;
        let order = gesture::player_order_seq();
        let player_order = order != s.order_seq;
        let lease_changed = link.lease_seq != s.lease_seq;
        let takeover = world.is_some() && link.active
            && (player_order || dismissing() || companion_command::active());
        let control = if world.is_none() {
            "loading"
        } else if !link.active {
            "inactive"
        } else if takeover
            // Rest can leave both the world and actor handles unchanged.
            // Fence pre-rest decisions until the player stands up.
            || spirit::is_sitting_at_grace() == Some(true)
        {
            "player"
        } else if crate::SAFE_MODE.load(Ordering::Acquire) {
            "paused"
        } else {
            "ready"
        };
        // Observe even between network samples. A takeover during a grace rest
        // can leave both the actor and the public control state unchanged.
        let continuity_changed = s.observe_dialogue(
            &self.cfg, world, link.lease_seq,
            link.active && !takeover && counter.is_some() && !crate::SAFE_MODE.load(Ordering::Acquire),
        );
        // A profile can be replaced in place without changing the spawn. Fence
        // even a write already in transit. Ordinary resummons keep continuity.
        let replaced = continuity_changed && s.control == "ready" && control == "ready";
        let changed = phase_changed || player_order || lease_changed || control != s.control || replaced;
        if changed {
            if lease_changed || replaced || control != "ready" {
                s.cease.clear();
                s.watches.clear();
            }
            s.control_seq += 1;
            s.control = control;
            s.order_seq = order;
            s.lease_seq = link.lease_seq;
            s.event(
                now,
                if player_order {
                    "player_order"
                } else {
                    "control_changed"
                },
                None,
                None,
            );
        }
        let stop = if dismissing() {
            Some("actor_changed")
        } else if player_order || control == "player" {
            Some("player_override")
        } else if lease_changed || replaced || control != "ready" {
            Some("control_lost")
        } else {
            None
        };
        let old_cursor = s.cursor;
        if let Some(w) = world.filter(|_| stop.is_none()) {
            s.sample_travel(w, &self.cfg, now);
        }
        s.progress(world, frame, now, stop);
        if changed
            || continuity_changed
            || s.cursor != old_cursor
            || now.saturating_sub(self.last_sample) >= 100
            || !link.messages.is_empty()
        {
            s.snapshot(&self.cfg, world, now);
            self.last_sample = now;
        }
        for msg in link.messages {
            if let Some(id) = msg["call"]["arguments"]["request_id"]
                .as_str()
                .filter(|s| valid_id(s))
            {
                crate::agent_timing::request("dispatch", id);
            }
            s.command(msg, &self.cfg, now, |session, args, target| match world {
                Some(w) => session.begin(w, args, target, frame, now),
                None => ("failed", "unavailable"),
            });
        }
        if let Some(w) = world.filter(|_| stop.is_none()) {
            s.maintain_formations(w, &self.cfg, frame, now);
        }
    }
}

pub(crate) fn tick(frame: u64) {
    if let Some(lock) = RUNTIME.get() {
        if let Ok(mut runtime) = lock.try_lock() {
            runtime.tick(frame);
            control::sync(&runtime.session, &runtime.cfg, frame, runtime.start.elapsed().as_millis() as u64);
            casting::publish(&runtime.session);
            let mut busy = FOCUSING.lock().unwrap_or_else(|e| e.into_inner());
            busy.clear();
            busy.extend(
                runtime
                    .session
                    .tasks
                    .values()
                    .filter(|t| t.focus.is_some())
                    .map(|t| t.handle.0),
            );
        }
    }
}

#[cfg(test)]
mod native_test;

#[cfg(test)]
mod tests {
    use super::*;
    fn fixtures() -> Value {
        serde_json::from_str(include_str!("../../tests/fixtures/agent/v1.json")).unwrap()
    }
    #[test]
    fn full_health_after_profile_clamp_is_not_a_hit() {
        assert_eq!(health_loss(940, 612, 612), None);
        assert_eq!(health_loss(612, 1109, 1109), None);
        assert_eq!(health_loss(870, 848, 870), Some("hit"));
        assert_eq!(health_loss(940, 601, 612), Some("hit"));
        assert_eq!(health_loss(612, 0, 612), Some("death"));
        assert_eq!(health_loss(0, 0, 612), None);
    }

    #[test]
    fn low_health_hysteresis_death_and_respawn() {
        let mut s = Session::default();
        for (i, hp) in [60, 40, 39, 50, 40, 51, 40].iter().enumerate() {
            s.player_health(*hp, 100, i as u64);
        }
        assert_eq!(
            s.events
                .iter()
                .filter(|e| e["kind"] == "player_low_hp")
                .count(),
            2
        );
        Phase::Live.advance(Phase::Dead, &mut s, 10);
        Phase::Dead.advance(Phase::Dead, &mut s, 11);
        assert_eq!(s.events.iter().filter(|e| e["kind"] == "death").count(), 1);
        assert_eq!(s.world, 0);
        Phase::Dead.advance(Phase::Loading, &mut s, 12);
        Phase::Loading.advance(Phase::Live, &mut s, 13);
        assert_eq!(s.world, 1);
        assert_eq!(s.cursor, 0);
        assert!(s.player_hp.is_none());
        Phase::Live.advance(Phase::Dead, &mut s, 14);
        Phase::Dead.advance(Phase::Live, &mut s, 15);
        assert_eq!(s.world, 2);
    }

    #[test]
    fn opts_in_separately_from_v1() {
        assert!(settings("[ipc]\nenabled=true\n[agent]\nenabled=false")
            .unwrap()
            .is_none());
        let cfg =
            settings("[agent]\nenabled=true\nslots=2, 4\nperception=party\ndirectory=C:\\private")
                .unwrap()
                .unwrap();
        assert_eq!(cfg.slots, vec![2, 4]);
        assert_eq!(cfg.perception, "party");
        for old in ["", "perception=shared", "perception=open"] {
            let cfg = settings(&format!("[agent]\nenabled=true\nslots=1,2\n{old}")).unwrap().unwrap();
            assert_eq!(cfg.perception, "open");
            let mut s = Session { control: "ready", slot_mask: Some((1 << 2) | (1 << 3)), ..Default::default() };
            assert!(!s.owns(&cfg, 1));
            assert!(s.owns(&cfg, 2));
            assert!(!s.owns(&cfg, 3));
            s.control = "inactive";
            assert!(!s.owns(&cfg, 2));
        }
        assert!(settings("[agent]\nenabled=true\nslots=11").is_err());
    }
    #[test]
    fn idle_requires_a_stable_position_and_an_idle_clip() {
        let p = (1., 2., 3.);
        let observe = |hp, previous, clip| {
            stats((hp, 600, 40, 40), Some(p), previous, clip)["action"].clone()
        };
        assert_eq!(observe(100, Some(p), None), "unknown");
        assert_eq!(observe(100, None, Some(0)), "unknown");
        assert_eq!(observe(100, Some(p), Some(3_000_000)), "idle");
        assert_eq!(observe(100, Some(p), Some(401_045_000)), "unknown");
        assert_eq!(observe(100, Some(p), Some(80_023)), "gesture");
        assert_eq!(observe(0, Some(p), Some(0)), "down");
    }

    #[test]
    fn m3_command_boundaries() {
        let mut call = fixtures()["cases"][0]["steps"]
            .as_array()
            .unwrap()
            .iter()
            .find(|step| step["call"]["tool"] == "move")
            .unwrap()["call"]
            .clone();
        call["arguments"].as_object_mut().unwrap().remove("mode");
        call["tool"] = json!("cast");
        call["arguments"]["spell"] = json!({"spell_id":6422, "aim":"player"});
        assert!(parse(&call).is_none());
        call["arguments"]["spell"]["enemy_id"] = Value::Null;
        assert!(parse(&call).is_some());
        call["arguments"]["spell"]["aim"] = json!("enemy");
        assert!(parse(&call).is_none());
        call["arguments"]["spell"]["enemy_id"] = json!("E2");
        assert!(parse(&call).is_some());
        call["arguments"]["ttl_ms"] = json!(120000);
        assert!(parse(&call).is_none());
        call["arguments"].as_object_mut().unwrap().remove("spell");
        call["tool"] = json!("set_rule");
        call["arguments"]["rule"] = json!({"spell_id":6422,"hp_pct":55,"cooldown_ms":30000});
        assert!(parse(&call).is_some());
        call["arguments"]["rule"]["cooldown_ms"] = json!(30001);
        assert!(parse(&call).is_none());
        call["arguments"].as_object_mut().unwrap().remove("rule");
        call["tool"] = json!("gesture");
        call["arguments"]["ttl_ms"] = json!(15000);
        call["arguments"]["expression"] = json!({"name":"calm", "hold_ms":10000});
        assert_eq!(parse(&call).unwrap().gesture_id, Some(92));
        call["arguments"]["expression"]["name"] = json!("point");
        assert!(parse(&call).is_none());
        call["arguments"]["expression"]["hold_ms"] = json!(0);
        assert_eq!(parse(&call).unwrap().gesture_id, Some(20));
        call["arguments"]["gesture_id"] = json!(60);
        assert!(parse(&call).is_none());
    }

    #[test]
    fn command_allowlist_and_snapshot_authority() {
        let fixtures = fixtures();
        let call = fixtures["cases"][0]["steps"]
            .as_array()
            .unwrap()
            .iter()
            .find(|step| step["call"]["tool"] == "move")
            .unwrap()["call"]
            .clone();
        let mut args = parse(&call).unwrap();
        let cfg = Settings {
            slots: vec![2],
            port: 7811,
            perception: "shared".into(),
            directory: PathBuf::new(),
        };
        let mut session = Session {
            control: "ready",
            control_seq: args.context.control_seq,
            ..Default::default()
        };
        session
            .history
            .push_back((args.context.clone(), args.targets.clone(), vec![]));
        let now = args.context.sample_ms;
        assert_eq!(session.check_new(&args, &cfg, now), Err("not_granted"));
        assert_eq!(session.check_new(&args, &cfg, now + 2001), Err("stale"));
        session.control_seq += 1;
        assert_eq!(session.check_new(&args, &cfg, now), Err("preempted"));
        let mut invalid = call.clone();
        invalid["arguments"]["debug"] = json!(true);
        assert!(parse(&invalid).is_none());
        args.targets.push(args.targets[0].clone());
        invalid = call;
        invalid["arguments"]["targets"] = json!(args.targets);
        assert!(parse(&invalid).is_none());
        assert_eq!(LEGACY_GESTURES, [22, 60]);
    }
}
