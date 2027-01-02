"""Agent state owned by the daemon's event loop. Only waits yield control."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import time

from .agent_contract import VERSION, WIRE, error, line, success, valid_call

PENDING = ("accepted", "running")
PERCEPTIONS = ("party", "shared", "open")
MAX_REQUESTS = 4096
RESULT_TIMEOUT = 0.5
# Queries are recoverable by ID. Don't let one missed poll occupy the only
# command channel for the entire first-ack budget during an urgent order.
POLL_TIMEOUT = 0.15
FRESH_SECONDS = 2
EXPRESSION_IDS = {"point": 20, "beckon": 23, "cheer": 60, "happy": 60,
                  "point_down": 22, "rest": 92, "calm": 92}
HISTORY_WINDOW_MS = 120_000
HISTORY_LIMIT = 64


@dataclass(frozen=True)
class Observation:
    received: float
    context: dict
    grants: list
    refs: dict[str, str]  # Public enemy id -> internal ref, visible in this frame only.
    native_combat: list
    formation: bool
    scouts: list


def _project_actor(actor, visible):
    if actor is None or "enemy_id" not in actor:
        return actor
    public = actor.copy()
    for key in ("enemy_id", "attacker_id", "order_enemy_id"):
        if key in actor:
            public[key] = visible.get(actor[key])
    return public


@dataclass
class Request:
    call: dict
    reply: dict | None = None
    waiting: asyncio.Future | None = None
    querying: bool = False

    def finished(self):
        return self.reply and (not self.reply["ok"] or all(
            row["state"] not in PENDING for row in self.reply["data"]["outcomes"]))

    def resolve(self, output):
        if self.waiting and not self.waiting.done():
            self.waiting.set_result(output)
        self.waiting = None
        self.querying = False

    def receive(self, msg):
        if msg["type"] == "rejected":
            # A query can recover a lost whole-command rejection (e.g. queue_full).
            # A missing lookup isn't evidence that the command failed.
            transient = self.querying and msg["error"]["code"] in (
                "not_found", "unknown_result", "unavailable", "disconnected")
            if not self.reply and not transient:
                self.reply = msg["error"]
            self.resolve(msg["error"])
            return
        new = msg["receipt"]
        if [row["target"] for row in new["outcomes"]] != self.call["arguments"]["targets"]:
            raise ValueError("wrong outcome order")
        if self.reply:
            if not self.reply["ok"]:
                raise ValueError("receipt after rejection")
            old = self.reply["data"]
            if new["revision"] < old["revision"]:
                return
            if new["revision"] == old["revision"] and old != new:
                raise ValueError("conflicting revision")
            for before, after in zip(old["outcomes"], new["outcomes"]):
                if ((before["state"] not in PENDING and before != after)
                        or (before["state"] == "running" and after["state"] == "accepted")):
                    raise ValueError("outcome regression")
        self.reply = success(new)
        self.resolve(self.reply)


class BattleHistory:
    """Visible events and actual receipt transitions. Never retain raw snapshot data."""

    def __init__(self):
        self.all = []
        self.public = []

    def clear(self):
        self.all.clear()
        self.public.clear()

    def _merge(self, rows, now):
        # Keep a separate public tail so private activity cannot evict public events
        # from an observer's view. Stable sorting preserves order within a sample.
        for tail in (self.all, self.public):
            tail.extend(row for row in rows if tail is self.all or row["request_id"] is None)
            tail.sort(key=lambda row: row["sample_ms"])
            tail[:] = [row for row in tail[-HISTORY_LIMIT:]
                       if row["sample_ms"] >= now - HISTORY_WINDOW_MS]

    def snapshot(self, frame, after, requests):
        rows = []
        for event in frame["events"]:
            key = event["request_id"]
            if not after < event["seq"] <= frame["cursor"] or (key and key not in requests):
                continue
            if frame["perception"] == "party" and event["kind"] in ("contacts_changed", "lock_changed"):
                continue
            subject = event["subject"]
            rows.append(dict(sample_ms=event["sample_ms"], slot=subject["slot"] if subject else 0,
                             kind=event["kind"], code=event["kind"], request_id=key))
        self._merge(rows, frame["context"]["sample_ms"])

    def receipt(self, now, record, previous):
        if not record.reply or not record.reply["ok"] or record.reply == previous:
            return
        receipt = record.reply["data"]
        before = previous["data"]["outcomes"] if previous else None
        rows = [dict(sample_ms=now, slot=row["target"]["slot"], kind=record.call["tool"],
                     code=row["code"], request_id=receipt["request_id"])
                for i, row in enumerate(receipt["outcomes"]) if not before or row != before[i]]
        self._merge(rows, now)


class Bridge:
    def __init__(self, slots=(), perception="shared", controller="local_role",
                 clock=time.perf_counter, timing=None):
        self.slots = frozenset(slots)
        self.perception = perception
        self.controller = controller
        self.clock = clock
        self.timing = timing
        self.received_at = None
        self.owner = self.writer = self.session = self.view = None
        self.dialogue_owner = False
        self.dialogue_generation = None
        self.history = {}
        self.recent = BattleHistory()
        self.enemies = {}
        self.events = []
        self.changed = asyncio.Event()
        self.requests = {}
        # Preserve tombstones across controller/world changes and reconnects.
        self.used = set()
        self.retired = set()

    def _notify(self):
        self.changed.set()
        self.changed = asyncio.Event()

    def _forget_scope(self, reason):
        for record in self.requests.values():
            record.resolve(error(reason))
        self.requests.clear()
        self.history.clear()
        self.recent.clear()

    def connect(self, session, writer, contract=VERSION, *, scoped=False):
        self._forget_scope("session_changed")
        self.retired.update(self.used)
        self.used.clear()
        self.session, self.writer, self.contract = session, writer, contract
        self.dialogue_generation = None
        self.received_at = self.clock()
        self.lease(scoped=scoped)
        self._notify()

    def disconnect(self):
        self.writer = self.view = self.session = None
        self.events = []
        self.enemies.clear()
        self.history.clear()
        self.recent.clear()
        for record in self.requests.values():
            record.resolve(error("unknown_result"))
        self._notify()

    def attach(self, client, *, dialogue=False):
        if self.owner is None and self.slots:
            self.owner = client
            self.dialogue_owner = dialogue and len(self.slots) == 1
            self.history.clear()
            self.recent.clear()
            self.lease()

    def detach(self, client):
        if self.owner is client:
            self.owner = None
            self.dialogue_owner = False
            self.lease()
            self._forget_scope("not_granted")
            self._notify()

    def lease(self, *, scoped=False):
        if self.writer:
            active = self.owner is not None and self._fresh_for() >= 0
            scope = {"slots": sorted(self.slots)} if scoped else {}
            self.writer.write(line(dict(v=WIRE, type="lease", session_id=self.session,
                                        controller_id=self.controller, active=active, **scope)))

    def _fresh_for(self):
        # Only advancing snapshots refresh the clock. A cached receipt, duplicate
        # frame or a successful TCP write says nothing about game responsiveness.
        return FRESH_SECONDS - (self.clock() - self.received_at)

    def receive(self, msg):
        if msg["type"] == "snapshot":
            self._snapshot(msg["frame"])
            return
        if msg["session_id"] != self.session or msg["type"] not in ("result", "rejected"):
            raise ValueError("unexpected message")
        key = msg.get("receipt", msg)["request_id"]
        if key in self.requests:
            record = self.requests[key]
            before = record.reply
            record.receive(msg)
            if self.view:
                # Result messages have no clock of their own. Use the last game sample.
                self.recent.receipt(self.view["context"]["sample_ms"], record, before)
        elif key not in self.used:
            raise ValueError("unrequested receipt")

    def _snapshot(self, frame):
        now = self.clock()
        ctx = frame["context"]
        seq = ctx["snapshot_seq"]
        after = 0
        if ctx["session_id"] != self.session or ctx["controller_id"] != self.controller:
            raise ValueError("wrong snapshot identity")
        if self.view:
            last = self.view["context"]
            if seq <= last["snapshot_seq"]:
                return
            if last["world_id"] != ctx["world_id"]:
                self._forget_scope("world_changed")
                self.enemies.clear()
            elif (ctx["control_seq"] < last["control_seq"] or frame["cursor"] < self.view["cursor"]):
                raise ValueError("regressive snapshot")
            else:
                after = self.view["cursor"]
                if ctx["control_seq"] != last["control_seq"]:
                    self.recent.clear()
            if self.view["perception"] != frame["perception"]:
                raise ValueError("perception change requires a new session")
        if PERCEPTIONS.index(frame["perception"]) > PERCEPTIONS.index(self.perception):
            # Even a raw cursor may leak events from a more permissive mode.
            raise ValueError("perception exceeds local policy")
        party = [actor["target"] for actor in frame["party"]]
        if (len({t["slot"] for t in party}) != len(party)
                or len({t["actor_id"] for t in party}) != len(party)
                or any(t not in party for t in frame["grants"])):
            raise ValueError("ambiguous party")
        if frame["control"] == "loading" and (party or frame["candidates"]):
            raise ValueError("nonempty loading snapshot")
        grants = [t for t in frame["grants"] if t["slot"] in self.slots]
        abilities = dict(frame["abilities"])
        if self.contract == "1.0" and "focus" in abilities:
            raise ValueError("1.1 snapshot on a 1.0 connection")
        if "cast" in abilities:
            if self.contract != "1.2":
                raise ValueError("1.2 snapshot on an older connection")
            for actor in frame["party"]:
                if len({s["slot"] for s in actor["spells"]}) != len(actor["spells"]):
                    raise ValueError("ambiguous spell slot")
        else:
            abilities["gesture_ids"] = [g for g in abilities["gesture_ids"] if g not in (20, 23)]
        contacts, visible = self._contacts(frame)
        # Conversation continuity is not a grant. Keep the serial out of
        # command contexts, the public battlefield and all review history.
        self.dialogue_generation = frame.get("dialogue_generation")
        self.view = dict(context=ctx, control=frame["control"], perception=frame["perception"],
                         grants=grants, abilities=abilities, cursor=frame["cursor"], contacts=contacts,
                         party=[_project_actor(actor, visible) for actor in frame["party"]],
                         player=_project_actor(frame["player"], visible))
        self.events = frame["events"]
        self.recent.snapshot(frame, after, self.requests)
        self.received_at = now
        while self.history:
            first = next(iter(self.history))
            if now - self.history[first].received <= FRESH_SECONDS:
                break
            del self.history[first]
        native = [a["target"] for a in frame["party"] if not a["task_id"] and (
            a.get("native_combat") is True or abilities.get("formation") and a.get("exclusive")
            and a.get("combat_order") == "free" and a.get("formation", {}).get("state") == "moving")]
        scouts = [a["target"] for a in frame["party"] if abilities.get("scout")
                  and a.get("exclusive") and a.get("native_combat") and a.get("combat_order") == "free"
                  and not a.get("formation") and not a["task_id"]]
        self.history[seq] = Observation(now, ctx, grants, {eid: ref for ref, eid in visible.items()},
                                        native, abilities.get("formation", False), scouts)
        self._notify()

    def _contacts(self, frame):
        # The persistent ref table gives stable names but is never a visibility grant.
        contacts = []
        visible = {}
        for candidate in frame["candidates"]:
            if frame["perception"] == "party":
                break
            if frame["perception"] == "shared" and candidate["source"] == "unconfirmed":
                continue
            ref = candidate["ref"]
            if ref in visible:
                raise ValueError("ambiguous visible contact")
            eid = self.enemies.setdefault(ref, f"E{len(self.enemies) + 1}")
            visible[ref] = eid
            contact = candidate.copy()
            del contact["ref"]
            contact["enemy_id"] = eid
            contacts.append(contact)
        return contacts, visible

    def _actor(self, client, actor):
        if client is self.owner and actor["task_id"] in self.requests:
            return actor
        return dict(actor, task_id=None)

    async def call(self, client, call):
        if not valid_call(call):
            return error("invalid")
        tool, args = call["tool"], call["arguments"]
        key = args.get("request_id")
        if tool == "get_history":
            rows = self.recent.all if client is self.owner else self.recent.public
            return success(dict(entries=rows[-args["limit"]:]))
        if tool == "get_actor" and key:
            record = self.requests.get(key)
            if client is not self.owner or not record:
                return error("not_found")
            if record.finished():
                return record.reply
            if not self.writer:
                return error("unknown_result")
            return await self._exchange(record, dict(v=WIRE, type="query",
                                        session_id=self.session, request_id=key))
        if not self.writer:
            return error("disconnected")
        if tool == "wait_events":
            return await self._wait_events(client, args)
        if "context" in args:
            seen = args["context"]
            if seen["session_id"] != self.session:
                return error("session_changed")
            if client is not self.owner or seen["controller_id"] != self.controller:
                return error("not_granted")
        if not self.view or (tool in ("get_actor", "get_abilities", "get_battlefield")
                             and self._fresh_for() < 0):
            return error("unavailable")
        ctx = self.view["context"]
        if tool == "get_actor":
            for actor in self.view["party"]:
                if actor["target"] == args["target"]:
                    return success(dict(context=ctx, actor=self._actor(client, actor)))
            return error("not_found")
        if tool in ("get_abilities", "get_battlefield"):
            view = {k: self.view[k] for k in ("context", "perception", "grants", "abilities")}
            if tool == "get_battlefield":
                view.update(self.view)
                view["party"] = [self._actor(client, actor) for actor in view["party"]]
            if client is not self.owner or ctx["snapshot_seq"] not in self.history:
                view["grants"] = []
            elif (tool == "get_battlefield" and self.dialogue_owner
                  and self.dialogue_generation is not None):
                view["dialogue_generation"] = self.dialogue_generation
            return success(view)
        return await self._action(call, ctx)

    async def _action(self, call, ctx):
        tool, args = call["tool"], call["arguments"]
        key, seen = args["request_id"], args["context"]
        if seen["world_id"] != ctx["world_id"]:
            return error("world_changed")
        if key in self.used or key in self.retired:
            record = self.requests.get(key)
            if not record or record.call != call:
                return error("id_conflict")
            return record.reply or error("unknown_result")
        if self.view["control"] != "ready" or seen["control_seq"] != ctx["control_seq"]:
            return error("preempted")
        original = self.history.get(seen["snapshot_seq"])
        if not original or original.context != seen:
            return error("stale")
        age = (self.clock() - original.received) * 1000
        if age > FRESH_SECONDS * 1000 or age >= args["ttl_ms"]:
            return error("stale")
        if any(t not in self.view["grants"] or t not in original.grants for t in args["targets"]):
            return error("not_granted")
        abilities = self.view["abilities"]
        if tool == "gesture":
            if "expression" in args:
                gesture = EXPRESSION_IDS[args["expression"]["name"]]
                supported = "cast" in abilities and gesture in abilities["gesture_ids"]
            else:
                supported = args["gesture_id"] in abilities["gesture_ids"]
        else:
            supported = abilities.get("recall" if tool == "move" else tool, False)
        if not supported:
            return error("unsupported")
        # An older game may offer timed positioning but no persistent offsets.
        modern = original.formation and abilities.get("formation")
        if tool == "position":
            plan = args["plan"]
            if plan["mode"] == "scout":
                current = self.history[ctx["snapshot_seq"]]
                if any(t not in original.scouts or t not in current.scouts for t in args["targets"]):
                    return error("unsupported")
            if plan["mode"] in ("formation", "disband") and (not modern or len(args["targets"]) != 1):
                return error("unsupported")
            if not modern and (plan["chase_m"] > 35 or plan["forward_m"]**2 + plan["right_m"]**2 > 100):
                return error("unsupported")
        if tool == "focus" and args["policy"]["chase_m"] > 35 and not modern:
            return error("unsupported")
        if tool == "position" and args["plan"]["mode"] == "cease":
            current = self.history[ctx["snapshot_seq"]]
            if any(t not in original.native_combat or t not in current.native_combat for t in args["targets"]):
                return error("unsupported")
        if tool == "cancel" and args["cancel_id"] not in self.requests:
            return error("not_found")
        wire = call
        target_field = {"focus": "policy", "cast": "spell"}.get(tool)
        if target_field and args[target_field]["enemy_id"] is not None:
            eid = args[target_field]["enemy_id"]
            ref = original.refs.get(eid)
            if not ref or self.history[ctx["snapshot_seq"]].refs.get(eid) != ref:
                return error("not_found")
            translated = dict(args[target_field], enemy_id=ref)
            wire = dict(call, arguments={**args, target_field: translated})
        if len(self.used) >= MAX_REQUESTS:
            return error("queue_full")
        self.used.add(key)
        record = self.requests[key] = Request(call)
        return await self._exchange(record, dict(v=WIRE, type="command", call=wire))

    async def _exchange(self, record, msg):
        if not record.waiting:
            record.waiting = asyncio.get_running_loop().create_future()
            record.querying = msg["type"] == "query"
            raw = line(msg)
            if self.timing and not record.querying:
                sent_ns = time.perf_counter_ns()
                self.writer.write(raw)
                self.timing(record.call["arguments"]["request_id"], sent_ns)
            else:
                self.writer.write(raw)
        pending = record.waiting
        try:
            timeout = min(POLL_TIMEOUT, RESULT_TIMEOUT) if record.querying else RESULT_TIMEOUT
            return await asyncio.wait_for(asyncio.shield(pending), timeout)
        except asyncio.TimeoutError:
            if record.waiting is pending:
                record.waiting = None
            return error("unknown_result")

    async def _wait_events(self, client, args):
        after = args["after"]
        deadline = time.monotonic() + args["timeout_ms"] / 1000
        while True:
            if not self.writer:
                return error("disconnected")
            if args["session_id"] != self.session:
                return error("session_changed")
            fresh = self._fresh_for()
            if not self.view or fresh < 0:
                return error("unavailable")
            world = self.view["context"]["world_id"]
            if args["world_id"] != world:
                return error("world_changed")
            cursor = self.view["cursor"]
            remaining = deadline - time.monotonic()
            if after != cursor or remaining <= 0:
                events = [e for e in self.events if e["seq"] > after and
                          (e["request_id"] is None or
                           (client is self.owner and e["request_id"] in self.requests))]
                gap = (cursor - after != len(events)
                       or any(e["seq"] != after + i for i, e in enumerate(events, 1)))
                return success(dict(session_id=self.session, world_id=world, cursor=cursor,
                                    gap=gap, events=[] if gap else events))
            try:
                await asyncio.wait_for(self.changed.wait(), min(remaining, fresh + 0.001))
            except asyncio.TimeoutError:
                pass
