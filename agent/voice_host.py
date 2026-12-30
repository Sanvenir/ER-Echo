"""Voice 0.1 single-writer host. All game I/O stays on the M4 step loop."""
import asyncio
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
import re
from time import perf_counter

import voice_contract as wire

from .host import Host, Stopped, low, scope
from .role import choices, expression_safe, intent_kind, observation, visible
from .stdio import project_history


BUDGET_MS = 12000
NUMBERS = "一二三四五六七八九十"
SLOT = rf"10|[1-9{NUMBERS}]"
ADDRESS = re.compile(rf"(?:第)?({SLOT})号")
ADDRESS_AHEAD = rf"(?=(?:第)?(?:{SLOT})号)"
FOLLOW = re.compile(r"跟在|跟随|跟紧|紧跟|跟着|跟上|跟住|尾随|随行")
MODIFIER = re.compile(
    r"麻烦|劳驾|拜托|辛苦|请|帮我|替我|你们?|大家|全体|都|现在|先|继续|一直|始终|持续|"
    r"绕到|移动到|到|站在|走在|在|沿着|靠近|靠|偏|斜|贴|的|身|侧|方|面|边|一点|"
    r"同时|保持|间隔|距离|隔|离|相距|大约|约|(?<=米)左右|走|行动|吧|一下|"
    r"(?:10|[一二三四五六七八九十两1-9])米")


@dataclass(frozen=True)
class Instruction:
    kind: str
    slots: tuple = ()
    # Each relative group carries only direction constraints. B chooses meters.
    formation: tuple = ()

    def agrees(self, intent, targets):
        if not self.formation:
            return True
        bound = tuple(t["slot"] for t in targets)
        axes = {s: (forward, right) for group, forward, right in self.formation
                for s in (group or bound)}
        for item in intent.get("orders", [intent]):
            plan = item["plan"]
            for slot in item.get("slots", bound):
                if slot not in axes:
                    return False
                forward, right = axes.pop(slot)
                if ((forward and forward * plan["forward_m"] <= 0)
                        or (right and right * plan["right_m"] <= 0)):
                    return False
        return not axes


@dataclass
class Utterance:
    turn: int
    start_ms: int
    field: dict
    observed: float
    final: dict | None = None
    lock_lost: bool = False
    instruction: Instruction | None = None


@dataclass
class Decision:
    task: asyncio.Task
    request: dict
    context: dict
    observed: float
    utterance: Utterance | None
    command: str
    low_alert: bool
    interrupted: bool = False


CHAT = Instruction("chat")


def _clause(s):
    s = re.sub(r"^(?:请|麻烦|拜托|劳驾)" + ADDRESS_AHEAD, "", s)
    slots = []
    while match := ADDRESS.match(s):
        n = match[1]
        slots.append(int(n) if n.isascii() else NUMBERS.index(n) + 1)
        s = re.sub(r"^[和与、]" + ADDRESS_AHEAD, "", s[match.end():])
    if len(set(slots)) != len(slots):
        return CHAT
    slots = tuple(slots)
    s = s.removeprefix("算了")
    if s in ("回来", "归队", "停", "停下"):
        return Instruction("recall" if s in ("回来", "归队") else "cancel", slots)
    if re.fullmatch(r"(?:你)?(?:打|攻击|集火)(?:这个|它|我锁定的目标)", s):
        return Instruction("lock", slots)
    if re.fullmatch(r"(?:你)?(?:始终|一直|持续)(?:跟我|跟着我)转火", s):
        return Instruction("switch", slots)
    if re.fullmatch(r"(?:你|你们|全体|大家)?(?:奶我|治疗我|给我加血|给我治疗)", s):
        return Instruction("heal", slots)
    if re.fullmatch(r"(?:你)?(?:招手|做个招手动作)", s):
        return Instruction("beckon", slots)
    # Recognize requests for relative following in either word order. Unparsed
    # material (a different subject, quotation, negation, condition, etc.) is chat.
    if len(FOLLOW.findall(s)) != 1 or s.startswith("我"):
        return CHAT
    location = MODIFIER.sub("", FOLLOW.sub("", s))
    if (not re.fullmatch(r"[我前后左右]+", location)
            or ("左" in location and "右" in location)
            or ("前" in location and "后" in location)):
        return CHAT
    forward = int("前" in location) - int("后" in location)
    right = int("右" in location) - int("左" in location)
    return Instruction("follow", slots, ((slots, forward, right),))


def _classify(text):
    """Only offer a model actions consistent with an explicit player instruction."""
    s = re.sub(r"\s", "", text).rstrip("。!！")
    if re.match(r"^(?:你们?)?(?:刚刚|刚才|之前|方才)", s) and re.search(
            r"什么|为啥|为什么|怎么|如何|吗|呢|哪|结果|做了|干了|发生", s):
        return Instruction("review")
    s = re.sub(r"^(?:算了|我(?:要|来|去|先)?(?:引怪|拉怪|探路))[，,]?", "", s)
    clauses = re.split(r"(?<!号)[，,、]" + ADDRESS_AHEAD, s)
    parts = [_clause(re.sub("[，,]", "", c)) for c in clauses]
    if len(parts) == 1:
        return parts[0]
    slots = tuple(slot for part in parts for slot in part.slots)
    if len(set(slots)) != len(slots) or any(p.kind != "follow" or not p.slots for p in parts):
        return CHAT
    return Instruction("follow", slots, tuple(p.formation[0] for p in parts))


def _matches(command, item, field):
    kind = item["action"]
    if command == "follow":
        return kind == "position" and item["plan"]["mode"] == "follow"
    if command == "lock":
        lock = field["player"].get("enemy_id")
        return (kind == "focus" and item["policy"]["mode"] == "force"
                and item["policy"]["enemy_id"] == lock and lock in visible(field))
    if command == "switch":
        return kind == "focus" and item["policy"]["mode"] == "weights"
    if command == "heal":
        return kind == "cast" and item["spell"]["aim"] == "player"
    if command == "beckon":
        return kind == "gesture" and item.get("expression", {}).get("name") == "beckon"
    return False


class VoiceHost(Host):
    def __init__(self, role, call, provider, emit, *, sid, clock=perf_counter, timing=False):
        super().__init__(role, call, provider, emit, clock=clock, timing=timing)
        wire.event("abort", sid, 1, 0, at_ms=0)  # Validate the alias before touching the session.
        self.sid, self.epoch = sid, 0
        self._bound_role = role
        self._scene = None
        self._closed = self._started = False
        self._last_input = self._decision_id = 0
        self._last_ms = -1
        self._input = None
        self._cancelled = set()
        self._receipts = deque(maxlen=16)
        self._sending = None

    def _now(self):
        return int(self.clock() * 1000)

    async def start(self):
        if self._closed or self._started:
            raise Stopped("voice session already used")
        await super().start()
        self._scene = scope(self.field)[:3]
        self._started = True

    def _retire(self, task):
        self._cancelled.discard(task)
        if not task.cancelled():
            task.exception()  # Retrieve errors even from a provider that ignored cancellation.

    def _drop(self, reason=None):
        if self.turn:
            task, self.turn = self.turn.task, None
            self._cancelled.add(task)
            task.add_done_callback(self._retire)
            task.cancel()
            if reason:
                self.emit("discard", reason)

    async def _cancel_turn(self):
        self._drop()

    async def close(self):
        if self._closed:
            return
        self._closed = True
        self._input = None
        self._drop()
        self._receipts.clear()
        self.events.clear()
        self.result = None
        # Give B a chance to start cleanup. G owns the provider and awaits aclose().
        await asyncio.sleep(0)

    async def _forget(self, reason, *, keep_requests=False):
        self.epoch += 1
        self._bound_role = self.role
        self._input = None
        self._receipts.clear()
        self.history_floor = self.field["context"]["sample_ms"]
        self.retired.update(self.issued)
        self.issued.clear()
        for request in self.pending.values():
            request.detached = True
            request.poll_at = 0
        await super()._forget(reason, keep_requests=keep_requests)

    async def _reset_scope(self, field, *, keep_requests, reason="control or binding changed"):
        # Same-session, same-world commands can still be looked up by their original
        # ID across a player takeover. Only poll them, never rebind them or speak.
        scene = scope(field)[:3]
        keep = bool(field["player"]) and (keep_requests or scene == self._scene)
        self._scene = scene
        await super()._reset_scope(field, keep_requests=keep, reason=reason)

    def feed(self, message) -> bool:
        """Bind at start, queue one final, and never issue a tool call from the input path."""
        try:
            wire.validate(message)
        except (ValueError, TypeError, RecursionError):
            return False
        kind, turn, at = message["kind"], message["turn"], message["at_ms"]
        if (not self._started or self._closed or not self.ready or self.role is not self._bound_role
                or kind not in wire.INPUTS or message["sid"] != self.sid
                or message["epoch"] != self.epoch or at < self._last_ms
                or not 0 <= self._now() - at < 1900):
            return False
        if kind == "start":
            if turn <= self._last_input or self.clock() - self.observed >= 1.9:
                return False
            self._drop("interrupted")
            if self._input:
                self.emit("discard", "interrupted")
            self._last_input = turn
            self._input = Utterance(turn, at, deepcopy(self.field), self.observed)
        else:
            current = self._input
            if (not current or current.turn != turn or current.final is not None
                    or at - current.start_ms >= 30000):
                return False
            if kind == "abort":
                self._input = None
            elif kind == "final":
                current.final = dict(message)
                current.instruction = _classify(message["text"])
        self._last_ms = at
        return True

    def _wait_timeout(self):
        if self._input and self._input.final:
            return 0
        return super()._wait_timeout()

    async def step(self):
        if not self._started or self._closed:
            raise Stopped("inactive voice session")
        try:
            await super().step()
        except (Stopped, OSError, ValueError):
            await self._forget("session lost")
            await self.close()
            raise

    async def _snapshot(self, *, initial=False):
        field = await super()._snapshot(initial=initial)
        utterance = self._input or (self.turn and self.turn.utterance)
        if utterance:
            lock = utterance.field["player"].get("enemy_id")
            if lock and (lock != (field["player"] or {}).get("enemy_id")
                         or visible(field).get(lock, {}).get("hp", 0) == 0):
                utterance.lock_lost = True
        return field

    def _merge(self, events):
        utterance = self._input or (self.turn and self.turn.utterance)
        if utterance and any(e["kind"] == "lock_changed" and e["seq"] > utterance.field["cursor"]
                             for e in events):
            # A switch away and back between two snapshots is still ambiguous.
            utterance.lock_lost = True
        super()._merge(events)

    async def _advance(self, finished, draining):
        if self.role is not self._bound_role:
            await self._reset_scope(self.field, keep_requests=True, reason="role changed")
            return
        current = self._input
        if current:
            if self._now() >= (current.final["at_ms"] + BUDGET_MS if current.final
                               else current.start_ms + 30000):
                self._input = None
                self.emit("discard", "expired input")
                return
            if current.final and self.cursor == self.field["cursor"] and not draining:
                command = current.instruction.kind
                if command in ("recall", "cancel"):
                    self._input = None
                    self.events.clear()
                    self.result = None
                    await self._local(current)
                else:
                    await self._begin(utterance=current)
                return
        # A new emergency can interrupt a routine autonomous turn, never a player.
        if (self.turn and not self.turn.utterance and not self.turn.low_alert
                and any(e["kind"] == "player_low_hp" for e in self.events)):
            self._drop("low hp")
        await super()._advance(finished, draining)

    def _decision(self, action, utterance, request=None):
        self.emit("decision", action)
        self.emit("voice_decision", dict(source="provider" if request else "local",
                  turn=request["turn"] if request else utterance.turn, action=action,
                  input_turn=utterance.turn if utterance else None, epoch=self.epoch,
                  elapsed_ms=self._now() - (utterance.final if utterance else request)["at_ms"]))

    async def _local(self, utterance):
        command, slots = utterance.instruction.kind, utterance.instruction.slots
        targets = [t for t in self.targets if not slots or t["slot"] in slots]
        if (not targets or (slots and len(targets) != len(slots))
                or not utterance.field["abilities"].get(command)
                or not self.field["abilities"].get(command)):
            self.emit("discard", "not_granted or unsupported")
            return
        overlap = [r for r in self.pending.values() if any(t in r.targets for t in targets)]
        if command == "cancel":
            # Only an exact owned group can be cancelled. A stop with no task still
            # interrupts deliberation, but must not invent a game request.
            if not overlap:
                self._decision("silent", utterance)
                return
            latest = overlap[-1]
            if not slots and len(overlap) == 1:
                targets = latest.targets
            blocked = (latest.targets != targets or latest.tool == "cancel"
                       or latest.cancel_sent or latest.detached)
        else:
            blocked = any(r.detached or r.cancel_sent or not r.receipt or r.tool == "move"
                          for r in overlap)
        if blocked:
            self.emit("discard", "pending")
            return
        intent = dict(action=command, slots=[t["slot"] for t in targets])
        await self._apply(intent, utterance, None, utterance.field["context"], utterance.observed)

    async def _initial_observation(self):
        if self.role.mode == "C":
            self.low_seen = low(self.field["player"])
            await self._begin(initial_low=self.low_seen)
        else:
            await super()._initial_observation()

    def _player_choices(self, utterance):
        command, slots = utterance.instruction.kind, utterance.instruction.slots
        bound = [t["slot"] for t in self.targets]
        if (command in ("review", "chat") or not set(slots) <= set(bound)
                or (command == "lock" and utterance.lock_lost)):
            return
        options = choices(self.role, utterance.field, self.pending, explicit=True, events=self.events)
        for item in options:
            if not _matches(command, item, utterance.field):
                continue
            if slots and len(bound) > 1:
                selected = [s for s in item.get("slots", bound) if s in slots]
                if not selected:
                    continue
                item = dict(item, slots=selected)
            if command == "switch":
                # M4's default weights prioritize threats, not the player's lock.
                item["policy"].update(assist=100, protect=0)
            yield item

    async def _begin(self, retry=False, initial_low=False, *, utterance=None):
        if self._input is not utterance or self._closed:
            return
        if not utterance and self.pending:
            # Neither task cancellation nor a replacement is an autonomous option
            # while a previous write awaits its final outcome.
            self.events.clear()
            return
        command = utterance.instruction.kind if utterance else "event"
        epoch, generation = self.epoch, self._last_input
        history = await self._history(self.history_limit)
        if (history is None or self._closed or epoch != self.epoch or self._input is not utterance
                or generation != self._last_input or self._bound_role is not self.role):
            return
        if utterance:
            self._input = None
        field = utterance.field if utterance else self.field
        observed = utterance.observed if utterance else self.observed
        data = observation(self.role, field, self.targets, self.events, self.pending, self.result)
        # Legacy tools and an empty Bridge history can still have verified local receipts.
        if not any(row["kind"] != row["code"] for row in history):
            cutoff = self.field["context"]["sample_ms"] - 120000
            recent = [r for r in self._receipts if r["sample_ms"] >= cutoff]
            history = project_history(recent, tuple(t["slot"] for t in self.targets)) or history
        data["history"] = history
        source = "event"
        if utterance:
            source = "review" if command == "review" else "player"
            data["actions"] = list(self._player_choices(utterance))
            if command == "review":
                data["can_speak"] = True
        alert = not utterance and (initial_low or any(
            e["kind"] == "player_low_hp" for e in self.events))
        if alert and not low(self.field["player"]):
            self.events.clear()
            return
        self._decision_id += 1
        try:
            request = wire.event("decide", self.sid, self._decision_id, self.epoch,
                                 at_ms=utterance.final["at_ms"] if utterance else self._now(),
                                 source=source, text=utterance.final["text"] if utterance else "",
                                 budget_ms=BUDGET_MS, view=wire.project(data))
        except ValueError:
            self.emit("discard", "invalid voice observation")
            self.events.clear()
            self.result = None
            return
        self.emit("wake", dict(events=self.events, result=self.result, **self._summary(),
                               turn=request["turn"], source=source,
                               input_turn=utterance.turn if utterance else None))
        self.events = []
        self.result = None
        # Keep an independent copy of the invitation for accept(), even for an in-process B.
        decision = self._decide(deepcopy(request), field["context"]["snapshot_seq"], self.clock())
        self.turn = Decision(asyncio.create_task(decision), request, field["context"],
                             observed, utterance, command, alert)

    async def _expire(self):
        turn = self.turn
        if not expression_safe(self.field, self.targets, self.events):
            turn.interrupted = True
        if turn.low_alert and not low(self.field["player"]):
            self._drop("recovered")
        elif turn.command == "lock" and turn.utterance.lock_lost:
            self._drop("target changed")
        elif self._now() - turn.request["at_ms"] >= turn.request["budget_ms"]:
            self._drop("timeout")

    def _fresh(self, context, observed):
        return (self.clock() - observed < 1.9
                and self.field["context"]["sample_ms"] - context["sample_ms"] <= 2000)

    def _reconsider(self, turn, intent, allowed):
        """Decide again from live candidates. Only retain an approved relative offset
        or the need for support, never a previous action envelope or enemy reference.
        """
        if not self._fresh(self.field["context"], self.observed):
            return None
        if turn.low_alert and low(self.field["player"]) and intent == {"action": "recall"}:
            return next((item for item in allowed if item == {"action": "recall"}), None)
        if turn.command == "follow":
            template = next((item for item in allowed if _matches(turn.command, item, self.field)), None)
            if template:
                def relative(item):
                    plan = deepcopy(template)
                    for key in ("forward_m", "right_m"):
                        plan["plan"][key] = item["plan"][key]
                    if "slots" in item:
                        plan["slots"] = item["slots"]
                    return plan
                if "orders" in intent:
                    return dict(orders=[relative(item) for item in intent["orders"]])
                return relative(intent)
        return None

    async def _finish(self):
        turn, self.turn = self.turn, None
        req = turn.request
        if (turn.task.cancelled() or req["epoch"] != self.epoch or self._closed
                or self._bound_role is not self.role or not self.ready):
            self.emit("discard", "invalidated")
            return
        try:
            intent = wire.accept(req, turn.task.result(), at_ms=self._now())
        except (OSError, ValueError, TimeoutError, RecursionError, TypeError):
            self.emit("discard", "model_error")
            return
        explicit = turn.utterance is not None
        allowed = choices(self.role, self.field, self.pending, explicit=explicit, events=self.events)
        can_speak = not self.pending or req["source"] == "review"
        kind = intent_kind(intent, allowed, can_speak, self.targets, not explicit and self.role.mode == "B")
        if (kind == "invalid" or (turn.interrupted and any(
                item.get("action") == "gesture" for item in intent.get("orders", [intent])))):
            self.emit("discard", "unavailable")
            return
        if kind in ("silent", "say"):
            self._decision(kind, turn.utterance, req)
            if kind == "say":
                self.emit("say", intent["say"])
            return
        if explicit and not turn.utterance.instruction.agrees(intent, self.targets):
            self.emit("discard", "wrong direction")
            return
        if turn.command == "switch" and any(
                not item["policy"]["assist"] for item in intent.get("orders", [intent])):
            self.emit("discard", "missing lock preference")
            return
        context, observed = turn.context, turn.observed
        if not self._fresh(context, observed):
            intent = self._reconsider(turn, intent, allowed)
            if intent is None:
                self.emit("discard", "stale")
                return
            context, observed = self.field["context"], self.observed
            self.emit("reconsider", dict(turn=req["turn"], snapshot=context["snapshot_seq"]))
        await self._apply(intent, turn.utterance, req, context, observed)

    async def _apply(self, intent, utterance, request, context, observed):
        if not self._fresh(context, observed):
            self.emit("discard", "stale")
            return
        self._decision(intent.get("action", "orders"), utterance, request)
        self._sending = (self.epoch, self._last_input)
        try:
            await self._dispatch(intent, context, observed, explicit=utterance is not None)
        finally:
            self._sending = None

    async def _send(self, intent, context, observed=None):
        # A new start may arrive while an earlier group awaits its first receipt.
        if (self._closed or self._sending != (self.epoch, self._last_input)
                or self.role is not self._bound_role):
            self.emit("discard", "interrupted")
            return False
        return await super()._send(intent, context, observed)

    async def _record(self, key, reply, *, query=False):
        request = self.pending[key]
        before = request.receipt
        epoch = self.epoch
        await super()._record(key, reply, query=query)
        if epoch != self.epoch or request.detached or request.receipt is before:
            return
        for i, row in enumerate(request.receipt["outcomes"]):
            if not before or row != before["outcomes"][i]:
                self._receipts.append(dict(sample_ms=self.field["context"]["sample_ms"],
                                       slot=row["target"]["slot"], kind=request.tool, code=row["code"]))

    async def _terminal(self, request, rows):
        if any(r["state"] == "preempted" and r["code"] not in ("superseded", "cancelled")
               for r in rows):
            await self._forget("preempted", keep_requests=True)
        elif not self.pending and not all(r["state"] == "preempted" for r in rows):
            if self.turn and not self.turn.utterance:
                self._drop("new result")
            self.result = dict(tool=request.tool, outcomes=rows)
