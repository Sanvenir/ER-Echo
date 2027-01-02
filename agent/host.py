"""Single-writer role loop. Only model deliberation runs concurrently with tools."""
import asyncio
from copy import deepcopy
from dataclasses import dataclass
from time import perf_counter
from uuid import uuid4

from .role import (alive, choices, equipped_spells, expression_safe, intent_kind, observation,
                   resolve_order, spell_error, valid_rule, valid_spell, visible)
from .stdio import history_lines, project_history


WRITES = ("recall", "gesture", "cancel", "focus", "position", "cast", "set_rule", "orders")


class Stopped(Exception):
    """Release the session. Resuming is an explicit player operation."""


class ObservationUnavailable(Stopped):
    """A read found no fresh game frame. Never raised for a write or receipt."""


@dataclass
class Request:
    tool: str
    targets: list
    poll_at: float
    sent_at: float
    number: int
    receipt: dict | None = None
    cancel_sent: bool = False
    detached: bool = False
    tactic: dict | None = None


@dataclass
class Turn:
    task: asyncio.Task
    context: dict
    observed: float
    options: list
    can_speak: bool
    can_retry: bool
    low_alert: bool


def scope(field):
    ctx = field["context"]
    return (ctx["session_id"], ctx["world_id"], ctx["controller_id"],
            ctx["control_seq"], field["control"], field["perception"],
            bool(alive(field["player"])), field.get("dialogue_generation"))


def low(player):
    return player and 0 < player["hp"] * 10 <= 4 * player["max_hp"]


class Host:
    # Python 3.11 on Windows uses a ~16 ms tick for time.monotonic().
    # perf_counter is also monotonic and resolves short local tool timings.
    def __init__(self, role, call, decide, emit, *, order=None, clock=perf_counter,
                 ttl_ms=None, rule_ttl_ms=None, history_limit=16, timing=False):
        if isinstance(order, dict) and order.get("action") == "set_rule" and rule_ttl_ms is None:
            rule_ttl_ms, ttl_ms = ttl_ms, None
        ttl_ms = 6000 if ttl_ms is None else ttl_ms
        rule_ttl_ms = 60000 if rule_ttl_ms is None else rule_ttl_ms
        if type(rule_ttl_ms) is not int or not 1000 <= rule_ttl_ms <= 120000:
            raise ValueError("rule_ttl_ms must be 1000..120000")
        if type(history_limit) is not int or not 0 <= history_limit <= 64:
            raise ValueError("history_limit must be 0..64")
        self.rule_ttl_ms = rule_ttl_ms
        self.history_limit = history_limit
        self.history_floor = -1
        self.issued = set()
        self.retired = set()
        self.timing = timing
        self.submissions = 0
        self.polled_last = False
        self.fresh_bind = False
        if type(ttl_ms) is not int or not 100 <= ttl_ms <= 15000:
            raise ValueError("ttl_ms must be 100..15000")
        self.ttl_ms = ttl_ms
        self.role, self.call, self.decide, self.emit = role, call, decide, emit
        self.clock = clock
        self.order = order
        self.field = self.turn = self.result = None
        self.targets = []
        self.pending = {}
        self.events = []
        self.low_seen = False
        self.retry_after = None

    def _measure(self, stage, started, **values):
        if self.timing:
            self.emit("timing", dict(stage=stage, elapsed_ms=round((self.clock() - started) * 1000, 3),
                                     **values))

    async def _decide(self, data, snapshot, started):
        status = "error"
        try:
            result = await self.decide(data)
            status = "returned"
            return result
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            # Stop at adapter return. Waiting for another event page before
            # consuming the decision is not part of the adapter's runtime.
            self._measure("model", started, snapshot=snapshot, status=status)

    async def close(self):
        await self._cancel_turn()

    async def _cancel_turn(self):
        if self.turn:
            self.turn.task.cancel()
            await asyncio.gather(self.turn.task, return_exceptions=True)
            self.turn = None

    async def _forget(self, reason, *, keep_requests=False):
        await self._cancel_turn()
        self._clear_state(reason, keep_requests=keep_requests)

    def _clear_state(self, reason, *, keep_requests):
        self.events.clear()
        self.fresh_bind = False
        self.order = self.result = self.retry_after = None
        if not keep_requests:
            self.pending.clear()
        self.emit("discard", reason)

    async def _snapshot(self, *, initial=False):
        start = self.clock()
        reply = await self.call("get_battlefield")
        if not reply["ok"]:
            if reply["code"] == "unavailable":
                raise ObservationUnavailable(reply["code"])
            raise Stopped(reply["code"])
        field = reply["data"]
        mode = field["perception"]
        if ((mode == "party" and field["contacts"]) or
                (mode == "shared" and any(e["source"] == "unconfirmed" for e in field["contacts"]))):
            raise ValueError("unexpected contact")
        if len(visible(field)) != len(field["contacts"]):
            raise ValueError("ambiguous or invalid public enemy ID")
        if field["control"] in ("paused", "inactive"):
            raise Stopped(field["control"])
        previous = self.field
        ctx = field["context"]
        if previous and previous["context"]["session_id"] == ctx["session_id"]:
            old = previous["context"]
            if (ctx["snapshot_seq"] < old["snapshot_seq"] or ctx["sample_ms"] < old["sample_ms"]
                    or (ctx["snapshot_seq"] == old["snapshot_seq"] and ctx != old)):
                raise ValueError("regressing snapshot")
        if not previous or ctx != previous["context"]:
            self.observed = start
            self.received = self.clock()
        if self.timing:
            # These are separate clock domains. A cached game's sampling
            # timestamp cannot be subtracted from a Python monotonic clock.
            prior = previous and previous["context"]
            same = prior and all(prior[k] == ctx[k] for k in ("session_id", "world_id"))
            self._measure("snapshot", start, snapshot=ctx["snapshot_seq"],
                          cached_ms=round((self.clock() - self.received) * 1000, 3),
                          sample_step_ms=ctx["sample_ms"] - prior["sample_ms"] if same else None)
        was_bound = bool(self.targets)
        self.field = field
        self.targets = self.role.bind(field)
        if (not initial and field["control"] == "ready" and not self.targets
                and (not previous or was_bound or previous["control"] != "ready")):
            self.emit("unbound", "not_granted or unavailable")
        return field

    @property
    def ready(self):
        return bool(self.field["control"] == "ready" and self.targets and alive(self.field["player"]))

    def _check_explicit_spells(self):
        if not isinstance(self.order, dict):
            return
        items = self.order.get("orders", [self.order])
        members = {a["target"]["slot"]: a for a in self.field["party"] if a["target"] in self.targets}
        for item in items if isinstance(items, list) else ():
            if not isinstance(item, dict) or item.get("action") not in ("cast", "set_rule"):
                continue
            is_rule = item["action"] == "set_rule"
            value = item.get("rule" if is_rule else "spell")
            if not self.field["abilities"].get(item["action"]):
                raise Stopped("unsupported")
            if (not is_rule and isinstance(value, dict) and value.get("aim") == "enemy"
                    and value.get("enemy_id") is None):
                raise Stopped("not_found")
            if not (valid_rule(value) if is_rule else valid_spell(value)):
                raise Stopped("invalid")
            slots = item.get("slots", list(members))
            if not isinstance(slots, list) or any(type(s) is not int or s not in members for s in slots):
                raise Stopped("not_granted")
            if is_rule and len(slots) != 1:
                raise Stopped("invalid")
            if is_rule and value.get("standing") is False:
                continue
            for slot in slots:
                actor = members[slot]
                equipped = equipped_spells(actor).get(value["spell_id"])
                reason = spell_error(actor, equipped, "rule" if is_rule else value["aim"],
                                     visible(self.field).get(value.get("enemy_id")))
                if reason:
                    raise Stopped(reason)

    def _roster(self, field):
        return {a["target"]["slot"]: a["target"]["actor_id"] for a in field["party"]
                if self.role.slots == "all" or a["target"]["slot"] in self.role.slots}

    async def start(self):
        # The CLI can acquire its lease before the first active game frame.
        # Only wait on the initial bind. A later loss always stops the host.
        deadline = perf_counter() + 3
        waiting = None
        while True:
            try:
                field = await self._snapshot(initial=True)
                # B invalidates the cached frame's grants on attach. Wait for
                # one fresh frame, never send an explicit order across a swap.
                if waiting is not None:
                    if self.order is not None and (scope(field)[:3] != scope(waiting)[:3]
                            or self._roster(field) != self._roster(waiting)):
                        raise Stopped("binding changed")
                    if field["context"] != waiting["context"] or field["grants"]:
                        break
                elif field["control"] == "ready" and not field["grants"] and field["party"]:
                    waiting = field
                else:
                    break
                if perf_counter() >= deadline:
                    break
                await asyncio.sleep(0.05)
            except Stopped as exc:
                if str(exc) not in ("inactive", "unavailable") or perf_counter() >= deadline:
                    raise
                await asyncio.sleep(0.05)
        self.cursor = field["cursor"]
        if field["control"] == "ready" and not self.targets:
            self.emit("unbound", "not_granted or unavailable")
        self.emit("observe", self._summary())
        if self.order is not None:
            if not self.ready:
                raise Stopped("not_granted or unavailable")
            options = choices(self.role, field, self.pending, explicit=True)
            self.order = resolve_order(self.order, field)
            self._check_explicit_spells()
            kind = intent_kind(self.order, options, False, self.targets)
            if kind not in WRITES:
                if field["abilities"].get("focus") and isinstance(self.order, dict):
                    items = self.order.get("orders", [self.order])
                    for item in items if isinstance(items, list) else ():
                        policy = item.get("policy") if isinstance(item, dict) else None
                        if (isinstance(policy, dict) and policy.get("mode") in ("prefer", "force")
                                and policy.get("enemy_id") not in list(visible(field))):
                            raise Stopped("not_found")
                raise Stopped("unsupported or unauthorized order")
            await self._dispatch(self.order, field["context"], self.observed, explicit=True)
            self.order = None
        elif self.ready and self.role.proactive:
            await self._initial_observation()

    async def _initial_observation(self):
        # Evaluate a newly bound encounter without inventing events.
        field = self.field
        self.low_seen = low(field["player"])
        if (self.low_seen or any(field["abilities"].get(a) for a in ("position", "cast", "set_rule"))
                or (field["contacts"] and field["abilities"].get("focus"))):
            await self._begin(initial_low=self.low_seen)

    def _summary(self):
        player = self.field["player"]
        return dict(snapshot=self.field["context"]["snapshot_seq"],
                    cursor=self.field["cursor"], perception=self.field["perception"],
                    hp=player and player["hp"], targets=self.targets,
                    distances=[[a["target"]["slot"], a["distance_m"]] for a in self.field["party"]])

    def _ttl(self, tool):
        return self.rule_ttl_ms if tool == "set_rule" else self.ttl_ms

    async def _dispatch(self, intent, context, observed, *, explicit=False):
        # Groups have already been checked together. The wire has no atomic
        # multi-plan tool: each group gets its own ID, targets and receipt.
        original = self.field
        binding = self.targets
        for i, item in enumerate(intent.get("orders", [intent])):
            if i:
                field = await self._snapshot()
                if scope(field) != scope(original) or binding != self.targets:
                    same_control = scope(field) == scope(original)
                    await self._reset_scope(field, keep_requests=same_control, reason="group preempted")
                    return
                options = choices(self.role, field, {}, explicit=explicit)
                if intent_kind(item, options, False, binding,
                               self.role.mode == "B" and not explicit) == "invalid":
                    self.emit("discard", "group unavailable")
                    return
            age = self.field["context"]["sample_ms"] - context["sample_ms"]
            ttl = self._ttl(item["action"])
            if (self.clock() - observed >= min(1.9, ttl / 1000)
                    or age > 2000 or age >= ttl):
                self.emit("discard", "stale")
                return
            if not await self._send(item, context, observed):
                return

    def _cancel_reference(self, intent, targets):
        # Select only an owned request, never a model-provided request ID.
        match = next(((k, r) for k, r in reversed(self.pending.items())
                      if not r.cancel_sent and r.tool != "cancel"
                      and ("slots" not in intent or targets == r.targets)), None)
        if (not match or match[1].detached
                or any(t not in self.targets for t in match[1].targets)):
            raise ValueError("cannot cancel a previous binding")
        key, original = match
        original.cancel_sent = True
        original.poll_at = 0
        return key, original.targets

    async def _send(self, intent, context, observed=None):
        tool = intent["action"]
        bound = {t["slot"]: t for t in self.targets}
        targets = [bound[s] for s in intent.get("slots", bound)]
        args = dict(request_id=uuid4().hex, targets=targets, context=context, ttl_ms=self._ttl(tool))
        if tool == "recall":
            tool = "move"
            args["mode"] = "recall"
        elif tool == "gesture":
            key = "expression" if "expression" in intent else "gesture_id"
            args[key] = deepcopy(intent[key])
        elif tool in ("cast", "set_rule"):
            key = "spell" if tool == "cast" else "rule"
            args[key] = deepcopy(intent[key])
        elif tool == "focus":
            args["policy"] = deepcopy(intent["policy"])
        elif tool == "position":
            args["plan"] = deepcopy(intent["plan"])
            if args["plan"]["mode"] == "scout":
                args["ttl_ms"] = min(args["ttl_ms"], 8000)
        elif tool == "cancel":
            args["cancel_id"], targets = self._cancel_reference(intent, targets)
            args["targets"] = targets
        key = args["request_id"]
        details = {k: args[k] for k in ("plan", "policy", "spell", "rule", "expression") if k in args}
        if details:
            # Only the most recent overlapping assignment represents this group.
            latest = next((r for r in reversed(self.pending.values())
                           if any(t in r.targets for t in targets)), None)
            if latest and latest.targets == targets and latest.tactic == details:
                self.emit("unchanged", tool)
                return True
        self.submissions += 1
        self.issued.add(key)
        self.emit("submit", dict(tool=tool, request_id=key, targets=targets,
                                 snapshot=context["snapshot_seq"], **details))
        now = self.clock()
        self.pending[key] = Request(tool, targets, now, now, self.submissions, tactic=details or None)
        reply = await self.call(tool, **args)
        if self.timing:
            self._measure("write", now, tool=tool, request=self.submissions,
                          snapshot=context["snapshot_seq"], ok=reply["ok"],
                          observation_ms=round((now - (self.observed if observed is None else observed)) * 1000, 3),
                          sample_age_ms=self.field["context"]["sample_ms"] - context["sample_ms"])
        await self._record(key, reply)
        return reply["ok"] and not any(r["state"] == "preempted" for r in reply["data"]["outcomes"])

    async def _record(self, key, reply, *, query=False):
        request = self.pending[key]
        request.poll_at = self.clock() + 0.5
        if not reply["ok"]:
            code = reply["code"]
            self.emit("error", dict(request_id=key, code=code))
            if code == "unknown_result" or (query and code in ("not_found", "unavailable")):
                # Missing lookup evidence must not turn an uncertain write into
                # a fresh opportunity to cast. Never issue a replacement ID.
                if self.clock() - request.sent_at > self._ttl(request.tool) / 1000 + 2:
                    raise Stopped("unknown_result")
                return
            if code == "not_found" and request.tool in ("focus", "cast"):
                del self.pending[key]
                return
            if code in ("session_changed", "disconnected", "not_granted", "not_found"):
                raise Stopped(code)
            del self.pending[key]
            await self._forget(code, keep_requests=True)
            return
        receipt = reply["data"]
        rows = receipt.get("outcomes", [])
        if receipt.get("request_id") != key or [r["target"] for r in rows] != request.targets:
            raise ValueError("receipt identity mismatch")
        # The schema validates state/code pairs. Check the action they attest to as well.
        completion = {"move": ("arrived",), "gesture": ("animation_finished",), "cancel": ("cancelled",),
                      "focus": ("target_down",), "position": ("arrived", "resumed", "formation_set", "formation_cleared"),
                      "cast": ("effect_observed", "effect_unknown"), "set_rule": ("effect_unknown", "rule_enabled", "rule_disabled")}
        for row in rows:
            if row["state"] == "completed" and row["code"] not in completion[request.tool]:
                raise ValueError("receipt action mismatch")
            if row["state"] == "completed" and request.tool == "position":
                mode = (request.tactic or {}).get("plan", {}).get("mode")
                expected = {"formation": "formation_set", "disband": "formation_cleared"}
                if (mode in expected or row["code"] in expected.values()) and expected.get(mode) != row["code"]:
                    raise ValueError("receipt position mismatch")
            if row["state"] == "running":
                code = row["code"]
                if ((code in ("armed", "returning", "waiting_fp", "cooldown", "healed")
                     and request.tool != "set_rule")
                        or (code in ("preparing", "casting") and request.tool not in ("cast", "set_rule"))
                        or (code == "ending" and request.tool != "gesture")):
                    raise ValueError("receipt action mismatch")
        old = request.receipt
        if old:
            if receipt["revision"] < old["revision"] or receipt == old:
                return
            if receipt["revision"] == old["revision"]:
                raise ValueError("conflicting revision")
            for before, after in zip(old["outcomes"], rows):
                if ((before["state"] not in ("accepted", "running") and before != after)
                        or (before["state"] == "running" and after["state"] == "accepted")):
                    raise ValueError("receipt regression")
        request.receipt = receipt
        self.emit("receipt", receipt)
        if self.timing:
            self._measure("receipt", request.sent_at, request=request.number, tool=request.tool,
                          revision=receipt["revision"],
                          outcomes=[dict(slot=r["target"]["slot"], state=r["state"], code=r["code"])
                                    for r in rows])
        if any(r["state"] in ("accepted", "running") for r in rows):
            return
        del self.pending[key]
        if request.detached:
            return  # Only the original binding may respond to this result.
        await self._terminal(request, rows)

    async def _terminal(self, request, rows):
        await self.close()
        if any(r["state"] == "preempted" for r in rows):
            await self._forget("preempted", keep_requests=True)
        elif not self.pending:
            self.result = dict(tool=request.tool, outcomes=rows)

    def _merge(self, events):
        player = self.field["player"]
        if 2 * player["hp"] > player["max_hp"]:
            self.low_seen = False
            self.events = [e for e in self.events if e["kind"] != "player_low_hp"]
        for event in events:
            kind = event["kind"]
            if kind == "result_changed":
                if event["request_id"] in self.pending:
                    self.pending[event["request_id"]].poll_at = 0
                continue
            if kind == "player_low_hp":
                if self.low_seen or not low(player):
                    continue
                self.low_seen = True
            item = dict(kind=kind, subject=event["subject"])
            if item not in self.events:
                self.events.append(item)
        self.events = self.events[-32:]

    async def _history(self, limit):
        if not limit or "cast" not in self.field["abilities"]:
            return []
        # History has no context of its own. Fence the read with two public
        # snapshots so a boundary during the read cannot leak the old view.
        old, binding = self.field, self.targets
        reply = await self.call("get_history", limit=limit)
        if not reply["ok"] and reply["code"] != "unsupported":
            raise Stopped(reply["code"])
        field = await self._snapshot()
        if scope(field) != scope(old) or self.targets != binding:
            await self._reset_scope(field, keep_requests=scope(field) == scope(old))
            return None
        if field["cursor"] != self.cursor or self.clock() - self.observed >= 1.9:
            return None
        if not reply["ok"]:
            return []
        entries = reply["data"]["entries"]
        if len(entries) > limit:
            raise ValueError("history exceeds requested limit")
        entries = [e for e in entries
                   if self.history_floor < e["sample_ms"] <= field["context"]["sample_ms"]
                   and e["request_id"] not in self.retired]
        if field["perception"] == "party":
            entries = [e for e in entries if e["kind"] not in ("contacts_changed", "lock_changed")]
        return project_history(entries, tuple(t["slot"] for t in self.targets))

    async def review(self):
        # Only the controlling session can see its own task receipts. This read
        # never wakes a model or grants a new opportunity to issue a command.
        entries = await self._history(self.history_limit or 16) if self.ready else []
        self.emit("history", history_lines(entries or []))

    async def _begin(self, retry=False, initial_low=False):
        history = await self._history(self.history_limit)
        if history is None:
            return
        data = observation(self.role, self.field, self.targets, self.events, self.pending, self.result)
        if "cast" in self.field["abilities"]:
            data["history"] = history
            data["tasks"] = [dict(tool=r.tool, outcomes=deepcopy(r.receipt["outcomes"]) if r.receipt else [])
                             for r in self.pending.values() if not r.detached]
        self.emit("wake", dict(events=self.events, result=self.result, **self._summary()))
        # A slow response to a receipt must not turn into a new action opportunity.
        decision = self._decide(data, self.field["context"]["snapshot_seq"], self.clock())
        self.turn = Turn(asyncio.create_task(decision), self.field["context"],
                         self.observed, deepcopy(data["actions"]), data["can_speak"],
                         can_retry=bool(self.events) and not retry,
                         low_alert=initial_low or any(e["kind"] == "player_low_hp" for e in self.events))
        self.events = []
        self.result = self.retry_after = None

    async def _expire(self):
        turn = self.turn
        ctx = self.field["context"]
        if "cast" in self.field["abilities"] and not expression_safe(self.field, self.targets, self.events):
            # Even if the next frame is idle, an interrupted expression is stale.
            turn.options = [item for item in turn.options if item["action"] != "gesture"]
        if turn.low_alert and not self.low_seen:
            await self.close()
            self.emit("discard", "recovered")
        elif (self.clock() - turn.observed >= 1.9
              or ctx["sample_ms"] - turn.context["sample_ms"] > 2000):
            await self.close()
            self.emit("discard", "stale")
            if turn.can_retry and not self.pending and not self.events:
                self.retry_after = turn.context["snapshot_seq"]

    async def _finish(self):
        turn = self.turn
        self.turn = None
        try:
            intent = turn.task.result()
        except (OSError, ValueError, TimeoutError, RecursionError):
            self.emit("discard", "model_error")
            return
        # Capabilities may shrink while the model is thinking. Never extend the
        # original invitation and never substitute the newer snapshot context.
        allowed = choices(self.role, self.field, self.pending, events=self.events)
        can_speak = turn.can_speak and not self.pending
        # Validate both views independently. A multi-caster party can have
        # hundreds of spell/target pairs, so avoid a quadratic intersection.
        kind = intent_kind(intent, turn.options, can_speak, self.targets, self.role.mode == "B")
        if kind != "invalid":
            kind = intent_kind(intent, allowed, can_speak, self.targets, self.role.mode == "B")
        self.emit("decision", kind)
        if kind == "say":
            self.emit("say", intent["say"])
        elif kind in WRITES:
            await self._dispatch(deepcopy(intent), turn.context, turn.observed)

    async def _reset_scope(self, field, *, keep_requests, reason="control or binding changed"):
        # B may receive the last outcome for an older actor after the slot
        # has already been reassigned, with a timestamp in the new scope.
        self.retired.update(self.issued)
        self.issued.clear()
        await self._forget(reason, keep_requests=keep_requests)
        for request in self.pending.values():
            request.detached = True
            request.poll_at = 0
        self.cursor = field["cursor"]
        self.history_floor = field["context"]["sample_ms"]
        self.low_seen = False

    def _wait_timeout(self):
        wait_ms = min(100, self.ttl_ms // 4) if self.turn else 100
        if self.turn and self.turn.task.done():
            wait_ms = 0
        if self.pending:
            due = min(r.poll_at for r in self.pending.values())
            wait_ms = min(wait_ms, max(0, int((due - self.clock()) * 1000)))
        return wait_ms

    async def step(self):
        old = self.field
        previous_targets = self.targets
        ctx = old["context"]
        wait_ms = self._wait_timeout()
        reply = await self.call("wait_events", session_id=ctx["session_id"],
                                world_id=ctx["world_id"], after=self.cursor,
                                timeout_ms=0 if self.cursor < old["cursor"] else wait_ms)
        if not reply["ok"] and reply["code"] != "world_changed":
            if reply["code"] == "unavailable":
                raise ObservationUnavailable(reply["code"])
            raise Stopped(reply["code"])
        page = reply.get("data")
        finished = self.turn is not None and self.turn.task.done()
        field = await self._snapshot()
        events = page["events"] if page else []
        changed = (not page or scope(old) != scope(field)
                   or any(e["kind"] in ("player_order", "control_changed") for e in events))
        if changed or previous_targets != self.targets:
            # A roster change can leave another member of the old batch running.
            # Only poll that batch, even if the original lineup later returns.
            await self._reset_scope(field, keep_requests=not changed)
            self.fresh_bind = not previous_targets and self.ready and not self.pending
            return
        if (page["session_id"], page["world_id"]) != (ctx["session_id"], ctx["world_id"]):
            raise ValueError("event identity mismatch")
        if (page["gap"] or page["cursor"] != self.cursor + len(events)
                or any(e["seq"] != self.cursor + i for i, e in enumerate(events, 1))):
            await self._forget("gap", keep_requests=True)
            self.cursor = field["cursor"]
            self.low_seen = low(field["player"])
            return
        self.cursor = page["cursor"]
        if field["perception"] == "party":
            events = [e for e in events if e["kind"] not in ("contacts_changed", "lock_changed")]
        draining = any(request.detached for request in self.pending.values())
        if not self.ready and not draining:
            return
        if events:
            self.emit("events", dict(kinds=[e["kind"] for e in events], **self._summary()))
        self._merge(events)
        await self._advance(finished, draining)

    async def _advance(self, finished, draining):
        field = self.field
        if self.turn:
            await self._expire()
            if not self.turn:
                return
        # Read-only receipt checks and expiry must continue even in a burst.
        # Earliest due first: a slow query must not starve other groups' results.
        # In a full party, at least one poll can be due every step. Reserve
        # the next fresh snapshot for a ready decision or new event as needed.
        yield_to_turn = self.polled_last and not draining and (finished or (
            not self.turn and self.role.proactive and (self.events or self.result)))
        self.polled_last = False
        if self.pending and not yield_to_turn:
            key = min(self.pending, key=lambda k: self.pending[k].poll_at)
            if self.clock() >= self.pending[key].poll_at:
                request = self.pending[key]
                start = self.clock()
                reply = await self.call("get_actor", request_id=key)
                self._measure("poll", start, request=request.number, tool=request.tool, ok=reply["ok"])
                await self._record(key, reply, query=True)
                self.polled_last = True
                return
        if draining:
            return
        # The snapshot can already include the next event. Catch up from the
        # page cursor before acting (a player order could be in that interval).
        if self.cursor < field["cursor"]:
            return
        if self.cursor > field["cursor"]:
            raise ValueError("snapshot behind event page")
        if self.turn:
            if finished:
                await self._finish()
            return
        await self._autonomous()

    async def _autonomous(self):
        field = self.field
        if not self.role.proactive:
            self.events.clear()
            self.result = None
            return
        if self.clock() - self.observed >= 1.9:
            return
        fresh, self.fresh_bind = self.fresh_bind, False
        if self.events or self.result:
            await self._begin()
        elif fresh:
            await self._initial_observation()
        elif self.retry_after is not None and field["context"]["snapshot_seq"] > self.retry_after:
            await self._begin(retry=True)

    async def run(self, *, review_requested=None):
        try:
            await self.start()
            while True:
                if review_requested is not None and review_requested.is_set():
                    review_requested.clear()
                    await self.review()
                await self.step()
        finally:
            await self.close()
