use eldenring::cs::{
    CSEventFlagMan, ChrIns, ChrLoadStatus, FieldInsHandle, SummonBuddyManager, WorldChrMan,
};
use fromsoftware_shared::FromStatic;
use serde::{Serialize, Serializer};

use super::{grounded, living, Order, Position, NATIVE_ACK, NATIVE_WARP};
use crate::{dist3, gesture, movement, spirit, world_pos};

const FOLLOW_UP: u64 = 45 * 60;
const POSITION_JUMP: f32 = 5.0;

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
struct Group {
    buddy_param_id: i32,
    warp_requested: bool,
    disappear_requested: bool,
    disappearing_now: bool,
}

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
struct Manager {
    active_trigger: u32,
    request_trigger: i32,
    alive_summon: bool,
    in_activation_range: bool,
    in_warn_range: bool,
    disappear_requested: bool,
}

#[derive(Serialize)]
struct Snapshot {
    hp: Option<i32>,
    max_hp: Option<i32>,
    #[serde(serialize_with = "serialize_handle")]
    last_hit_by: FieldInsHandle,
    position: Option<Position>,
    distance: Option<f32>,
    animation: Option<i32>,
    team: u8,
    grounded: bool,
    falling: bool,
    movement_disabled: bool,
    character_disabled: bool,
    load_status: &'static str,
    alpha: f32,
    alpha_rate: f32,
    group: Option<Group>,
    group_disappear_delay_sec: Option<f32>,
}

impl Snapshot {
    fn read(chr: &ChrIns, anchor: Option<Position>, mgr: Option<&SummonBuddyManager>) -> Self {
        let data = unsafe { chr.modules.as_ref().data.as_ptr().as_ref() };
        let physics = unsafe { chr.modules.as_ref().physics.as_ptr().as_ref() };
        let position = world_pos(chr);
        let group = mgr
            .into_iter()
            .flat_map(|m| m.groups.iter())
            .flat_map(|pair| pair.second.iter())
            .find(|group| std::ptr::eq(group.chr_ins.as_ptr(), chr));
        let load_status = match unsafe { chr.chr_set_entry.as_ref().chr_load_status } {
            ChrLoadStatus::Unloaded => "unloaded",
            ChrLoadStatus::Initializing => "initializing",
            ChrLoadStatus::Active => "active",
            ChrLoadStatus::NetworkInitializing => "network_initializing",
            ChrLoadStatus::ReadyForActivation => "ready",
            ChrLoadStatus::Unloading => "unloading",
        };
        Self {
            hp: data.map(|d| d.hp),
            max_hp: data.map(|d| d.max_hp),
            last_hit_by: chr.last_hit_by,
            position,
            distance: position.zip(anchor).map(|(a, b)| dist3(a, b)),
            animation: gesture::clip(chr).map(|(id, _)| id),
            team: chr.team_type,
            grounded: grounded(chr),
            falling: physics.is_some_and(|p| p.is_falling),
            movement_disabled: chr.debug_flags.disabled_movement(),
            character_disabled: chr.debug_flags.character_disabled(),
            load_status,
            alpha: chr.base_transparency,
            alpha_rate: chr.base_transparency_modifier,
            group: group.map(|group| Group {
                buddy_param_id: group.buddy_param_id,
                warp_requested: group.warp_requested,
                disappear_requested: group.disappear_requested,
                disappearing_now: group.disappear_requested && group.disappear_delay_sec <= 0.0,
            }),
            group_disappear_delay_sec: group.map(|group| group.disappear_delay_sec),
        }
    }

    fn event(&self, next: &Self) -> Option<&'static str> {
        if self.hp.is_some_and(|hp| hp > 0) && next.hp.is_some_and(|hp| hp <= 0) {
            Some("hp_zero")
        } else if self
            .hp
            .zip(next.hp)
            .is_some_and(|(before, after)| after < before)
        {
            Some("hp_drop")
        } else if self
            .position
            .zip(next.position)
            .is_some_and(|(a, b)| dist3(a, b) >= POSITION_JUMP)
        {
            Some("position_jump")
        } else if self.falling != next.falling {
            Some("falling_changed")
        } else if self.group != next.group {
            Some("group_changed")
        } else if self.load_status != next.load_status
            || (self.alpha_rate < 0.0) != (next.alpha_rate < 0.0)
            || (self.alpha <= 0.01) != (next.alpha <= 0.01)
            || self.character_disabled != next.character_disabled
        {
            Some("visibility_changed")
        } else if self.team != next.team
            || self.movement_disabled != next.movement_disabled
            || self.position.is_some() != next.position.is_some()
        {
            Some("actor_state_changed")
        } else {
            None
        }
    }
}

fn serialize_handle<S: Serializer>(
    handle: &FieldInsHandle,
    serializer: S,
) -> Result<S::Ok, S::Error> {
    serializer.collect_str(handle)
}

struct Actor {
    id: FieldInsHandle,
    last: Snapshot,
    seen: u64,
    present: bool,
}

pub(super) struct RecallTrace {
    began: u64,
    actors: Vec<Actor>,
    manager: Option<Manager>,
    menu_open: bool,
    receipts: (bool, bool),
    finished: Option<u64>,
}

impl RecallTrace {
    pub(super) fn start(world: &WorldChrMan, frame: u64, source: &str, previous: Order) -> Self {
        let anchor = world
            .main_player
            .as_ref()
            .and_then(|p| world_pos(&p.chr_ins));
        let player_hp = spirit::player_hp(world);
        let mgr = if player_hp == Some(0) {
            None
        } else {
            spirit::manager(world)
        };
        let actors: Vec<_> = world
            .summon_buddy_chr_set
            .characters()
            .filter(|chr| living(chr))
            .map(|chr| Actor {
                id: chr.field_ins_handle,
                last: Snapshot::read(chr, anchor, mgr),
                seen: frame,
                present: true,
            })
            .collect();
        let mut trace = Self {
            began: frame,
            actors,
            manager: None,
            menu_open: movement::menu_open(),
            receipts: (false, false),
            finished: None,
        };
        log::info!(
            "recall: id={frame} frame={frame} event=begin source={source} previous={previous:?} \
             targets={} player_hp={player_hp:?} player_pos={anchor:?} menu_open={}",
            trace.actors.len(),
            trace.menu_open
        );
        trace.observe_manager(mgr, frame);
        for actor in &trace.actors {
            log_actor(frame, frame, "target", actor, None);
        }
        trace
    }

    fn observe_manager(&mut self, mgr: Option<&SummonBuddyManager>, frame: u64) {
        let next = mgr.map(|mgr| Manager {
            active_trigger: mgr.active_summon_speffect_id,
            request_trigger: mgr.request_summon_speffect_id,
            alive_summon: mgr.player_has_alive_summon,
            in_activation_range: mgr.is_within_activation_range,
            in_warn_range: mgr.is_within_warn_range,
            disappear_requested: mgr.disappear_requested,
        });
        if frame == self.began || self.manager != next {
            log::info!(
                "recall: id={} frame={frame} event=manager disappear_delay_sec={:?} previous={} current={}",
                self.began,
                mgr.map(|mgr| mgr.buddy_disappear_delay_sec),
                serde_json::json!(self.manager),
                serde_json::json!(next)
            );
        }
        self.manager = next;
    }

    pub(super) fn tick(&mut self, world: &WorldChrMan, frame: u64) -> bool {
        if spirit::player_hp(world) == Some(0) {
            self.close(frame, "player_dead");
            return false;
        }
        if self
            .finished
            .is_some_and(|at| frame.saturating_sub(at) >= FOLLOW_UP)
        {
            self.close(frame, "follow_up_complete");
            return false;
        }
        if self.finished.is_none() {
            if let Ok(flags) = unsafe { CSEventFlagMan::instance() } {
                let bank = &flags.virtual_memory_flag;
                let next = (bank.get_flag(NATIVE_ACK), bank.get_flag(NATIVE_WARP));
                if next != self.receipts {
                    log::info!(
                        "recall: id={} frame={frame} event=ai_receipt any_order_ack={} any_warp_goal={}",
                        self.began, next.0, next.1
                    );
                    self.receipts = next;
                }
            }
        }
        let menu_open = movement::menu_open();
        if menu_open != self.menu_open {
            log::info!(
                "recall: id={} frame={frame} event=menu open={menu_open}",
                self.began
            );
            self.menu_open = menu_open;
        }
        let mgr = spirit::manager(world);
        self.observe_manager(mgr, frame);
        let anchor = world
            .main_player
            .as_ref()
            .and_then(|p| world_pos(&p.chr_ins));
        for actor in &mut self.actors {
            if let Some(chr) = world
                .summon_buddy_chr_set
                .characters()
                .find(|chr| chr.field_ins_handle == actor.id)
            {
                let next = Snapshot::read(chr, anchor, mgr);
                let event = if actor.present {
                    actor.last.event(&next)
                } else {
                    Some("reappeared_in_summon_set")
                };
                if let Some(event) = event {
                    log_actor(self.began, frame, event, actor, Some(&next));
                }
                actor.present = true;
                actor.seen = frame;
                actor.last = next;
            } else if actor.present {
                actor.present = false;
                log_actor(self.began, frame, "left_summon_set", actor, None);
            }
        }
        true
    }

    pub(super) fn warp_request(&self, frame: u64, actor: FieldInsHandle, distance: f32) {
        log::info!(
            "recall: id={} frame={frame} event=warp_request actor={actor} distance={distance:.2}",
            self.began
        );
    }

    pub(super) fn finish(&mut self, frame: u64, reason: &str) {
        if self.finished.is_none() {
            self.finished = Some(frame);
            log::info!(
                "recall: id={} frame={frame} event=end reason={reason}",
                self.began
            );
            for actor in self.actors.iter().filter(|actor| actor.present) {
                log_actor(self.began, frame, "end_state", actor, None);
            }
        }
    }

    pub(super) fn close(&self, frame: u64, reason: &str) {
        log::info!(
            "recall: id={} frame={frame} event=watch_end reason={reason}",
            self.began
        );
    }

    pub(super) fn status(&self) -> serde_json::Value {
        serde_json::json!({
            "id": self.began,
            "finished_frame": self.finished,
            "actors": self.actors.iter().map(|actor| serde_json::json!({
                "actor": actor.id.to_string(),
                "present": actor.present,
                "last_seen": actor.seen,
                "last": actor.last,
            })).collect::<Vec<_>>(),
        })
    }
}

fn log_actor(id: u64, frame: u64, event: &str, actor: &Actor, next: Option<&Snapshot>) {
    log::info!(
        "recall: id={id} frame={frame} event={event} actor={} previous_frame={} previous={} current={}",
        actor.id, actor.seen, serde_json::json!(actor.last), serde_json::json!(next)
    );
}
