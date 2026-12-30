"""Voice 0.1 single-writer host. All game I/O stays on the M4 step loop."""
import asyncio
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
import re
from time import perf_counter

import voice_contract as wire

from .host import Host, Stopped, low, scope
from .role import (cast, choices, equipped_spells, expression_safe, focus, intent_kind,
                   observation, player_threat, position, spell_error, visible)
from .stdio import project_history
from .voice_feedback import Feedback, FRESH_MS, NUMBERS, follow_up


BUDGET_MS = 12000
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
    everyone: bool = False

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
    source: str
    final: dict | None = None
    lock_lost: bool = False
    instruction: Instruction | None = None
    alternatives: tuple = ()
    resolution: object | None = None
    playback: int = 0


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
    playback: int = 0


CHAT = Instruction("chat")
AMBIGUOUS = Instruction("clarify")
LOCAL = {"recall", "cancel", "lock", "heal", "protect", "clarify"}
DANGER = {"hit", "death", "player_low_hp"}

# Require a complete clause. Never extract an order from a sentence merely
# because a speech recognizer put a comma or a full stop before the verb.
SHORT = (
    ("recall", re.compile(r"回来|归队|回到我身边")),
    ("cancel", re.compile(r"停|停下|停止|取消指令")),
    ("lock", re.compile(r"(?:打|攻击|集火)(?:这个|它|我锁定的目标)")),
    ("heal", re.compile(r"奶我|治疗我|给我加血|给我治疗")),
    ("protect", re.compile(r"保护我|掩护我|护住我")),
)
NUMBER = rf"(?:第)?({SLOT})(号位?)?"
NEXT_SLOT = re.compile(rf"(?:和|与|、|,)?{NUMBER}")
PLURAL = re.compile(r"全体|全队|大家|你们|全部|所有人")
CORRECTION = re.compile(r",不,|,?(?:不对|改成|改叫|算了),?")
PREFACE = re.compile(r"^(?:请|麻烦|拜托|劳驾),?")
PLAYER_PREFACE = re.compile(r"^我(?:要|来|去|先)?(?:引怪|拉怪|探路),?")
WIDE_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


def _short_clause(s):
    s = PREFACE.sub("", s)
    all_slots = PLURAL.match(s)
    slots = []
    if all_slots:
        s = s[all_slots.end():].removeprefix(",")
    elif ADDRESS.match(s) or re.match(rf"(?:第)?(?:{SLOT})[和与、,]", s):
        marked = False
        while m := NEXT_SLOT.match(s):
            n = m[1]
            slots.append(int(n) if n.isascii() else NUMBERS.index(n) + 1)
            s = s[m.end():]
            marked = bool(m[2])
            if not marked and not re.match(r"[和与、,]", s):
                return AMBIGUOUS
        if not marked or len(slots) != len(set(slots)):
            return AMBIGUOUS
        s = s.removeprefix(",")
    s = PREFACE.sub("", s).removeprefix("现在")
    if all_slots or len(slots) > 1:
        s = s.removeprefix("都")
    else:
        s = s.removeprefix("你")
    if not s and slots:
        return Instruction("address", tuple(slots))
    for command, pattern in SHORT:
        if pattern.fullmatch(s):
            return Instruction(command, tuple(slots), everyone=bool(all_slots))
    if s in ("打他", "打那个", "打它们", "打那边", "奶一下", "保护", "集火", "攻击"):
        return AMBIGUOUS
    return CHAT


def _short(text):
    s = re.sub(r"\s", "", text).rstrip("。!！").replace("，", ",")
    s = PLAYER_PREFACE.sub("", s.translate(WIDE_DIGITS))
    parts = CORRECTION.split(s)
    if len(parts) == 1 or (len(parts) == 2 and not parts[0] and s.startswith("算了")):
        order = _short_clause(parts[-1])
        return AMBIGUOUS if order.kind == "address" else order
    if len(parts) == 2 and parts[0]:
        first, last = map(_short_clause, parts)
        if first.kind not in ("chat", "clarify") and last.kind in LOCAL - {"clarify"}:
            # "二号打这个，不对，回来" still refers to slot 2.
            if not last.slots and not last.everyone:
                return Instruction(last.kind, first.slots, everyone=first.everyone)
            return last
    return CHAT


_HINTS = {
    "ambiguous": "请说清号位和动作，例如「二号回来」或「全体打这个」。",
    "not_granted": "有未授权的号位，请重新点名。",
    "unsupported": "当前无法执行这条指令。",
    "pending": "上一条指令还在处理中。",
    "group_blocked": "本次未下达治疗指令，请点名能施法的队友。",
    "no_lock": "请先锁定要攻击的敌人，再说「打这个」。",
    "lock_changed": "锁定目标已经变化，请重新指定。",
    "stale": "战况已经过期，请重说。",
    "no_fp": "蓝量不足，无法治疗。",
    "requirements": "未达到治疗法术的使用条件。",
    "not_equipped": "没有装备可用的队友治疗法术。",
    "no_catalyst": "缺少施法媒介。",
    "out_of_range": "超出治疗距离。",
    "unavailable": "暂时无法确认施法条件。",
    "speech_local_only": "语音仅开放本地短令，复杂指令请用文字输入。",
    "identify_target": "我无法从战况确认敌人的名字。请锁定目标，再说「就是我现在锁定的那个」。",
    "ask_action": "需要做什么？请说动作。",
    "lost_reference": "无法确认刚才指的是谁，请重新点名或锁定目标。",
    "unverified_task": "无法确认原追击任务，请核对当前任务和号位。",
    "transfer_failed": "无法确认原任务已停止，请核对后重新下令。",
    "uncertain": "没有听清指令或号位，请再说一次。",
    "ambiguous_name": "这个称呼无法确定唯一的队友，请说号位。",
    "possible_heal": "你是要治疗吗？请明确说「奶我」或点名治疗。",
}


def clarify_text(data):
    """Local UI hint. Neither a character line nor a game receipt."""
    slots = data["slots"]
    if data["reason"] == "possible_slot":
        return f"你是在叫{slots[0]}号吗？请再说一次完整指令。"
    prefix = "、".join(f"{n}号" for n in slots) + "，" if slots else ""
    return prefix + _HINTS[data["reason"]]


def _healer(before, now):
    """Select one ready heal from the intersection of both loadouts."""
    ready = []
    current = equipped_spells(now)
    reason = "not_equipped"
    for sid, spell in equipped_spells(before).items():
        if spell["kind"] != "heal":
            continue
        error = spell_error(before, spell, "player") or spell_error(now, current.get(sid), "player")
        if not error:
            ready.append((current[sid]["fp_cost"], sid))
        elif reason == "not_equipped":
            reason = "unavailable" if error == "wrong_target" else error
    return (min(ready), None) if ready else (None, reason)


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
    def __init__(self, role, call, provider, emit, *, sid, clock=perf_counter, timing=False,
                 local_commands=False, allow_speech_provider=False, context_enabled=False,
                 spoken_feedback=False, coalesce_feedback=False):
        super().__init__(role, call, provider, emit, clock=clock, timing=timing)
        if not all(type(v) is bool for v in (local_commands, allow_speech_provider,
                                             context_enabled, spoken_feedback, coalesce_feedback)):
            raise ValueError("expected boolean voice options")
        self.local_commands = local_commands or context_enabled
        self.allow_speech_provider = allow_speech_provider
        self._feedback = Feedback(coalesce=coalesce_feedback) if spoken_feedback else None
        self._cue = 0
        self._hint_tool = None
        self._external_line = False
        self.dialogue = self._resolving = self._speaking = self._advice = None
        self._cancel_ok = False
        if context_enabled:
            from .voice_context import Dialogue
            self.dialogue = Dialogue()
        wire.event("abort", sid, 1, 0, at_ms=0)  # Validate the alias before touching the session.
        self.sid, self.epoch = sid, 0
        self._bound_role = role
        self._scene = None
        self._closed = self._started = False
        self._last_input = self._last_start = self._decision_id = 0
        self._last_ms = -1
        self._input = self._passive = None
        self._cancelled = set()
        self._receipts = deque(maxlen=16)
        self._sending = None
        self._stop_id = None
        self._stopped_slots = {}

    def _now(self):
        return int(self.clock() * 1000)

    async def start(self):
        if self._closed or self._started:
            raise Stopped("voice session already used")
        await super().start()
        self._scene = scope(self.field)[:3]
        self._binding_ms = self._now()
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

    def _drop_context(self):
        self._drop_advice()
        if self._resolving:
            task, self._resolving = self._resolving, None
            task.add_done_callback(self._retire)
            task.cancel()

    def _drop_advice(self):
        if self._advice:
            task, self._advice = self._advice, None
            task.add_done_callback(self._retire)
            task.cancel()

    async def _cancel_turn(self):
        self._drop()

    def interrupt_playback(self, reason="barge in", *, clear=False, tentative=False):
        """Invalidate lines only. Even a late game reply must still be polled."""
        if self._feedback:
            self._feedback.interrupt(clear=clear, tentative=tentative)
            self._external_line = False
            self.emit("interrupt", reason)

    async def close(self):
        if self._closed:
            return
        self._closed = True
        self.interrupt_playback("closed", clear=True)
        self._input = self._passive = None
        self._stopped_slots.clear()
        self._drop()
        self._drop_context()
        if self.dialogue:
            self.dialogue.clear()
            await self.dialogue.vocabulary.close()
        self._receipts.clear()
        self.events.clear()
        self.result = None
        # Give B a chance to start cleanup. G owns the provider and awaits aclose().
        await asyncio.sleep(0)

    async def _forget(self, reason, *, keep_requests=False):
        self.epoch += 1
        self.interrupt_playback(reason, clear=True)
        self._binding_ms = self._now()
        self._bound_role = self.role
        self._input = self._passive = None
        self._stopped_slots.clear()
        self._drop_context()
        if self.dialogue:
            self.dialogue.clear()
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

    def discard_speech(self):
        """Invalidate speech without cancelling text, autonomous turns or game writes."""
        self.interrupt_playback("speech stopped")
        self._passive = None
        self._drop_advice()
        if self._input and self._input.source != "text":
            self._input = None
            self._drop_context()
        if self.turn and self.turn.utterance and self.turn.utterance.source != "text":
            self._drop("speech stopped")
        if self._sending and self._sending[2]:
            self._sending = None
        if self.dialogue:
            self.dialogue.clear()

    def _interrupt(self, utterance):
        self._drop_context()
        self._drop("interrupted")
        if self._input:
            self.emit("discard", "interrupted")
        self._last_input = utterance.turn
        self._input = utterance

    def feed(self, message, *, alternatives=(), uncertain=False) -> bool:
        """Bind at start, queue one final, and never issue a tool call from the input path."""
        try:
            wire.validate(message)
        except (ValueError, TypeError, RecursionError):
            return False
        kind, turn, at = message["kind"], message["turn"], message["at_ms"]
        if type(uncertain) is not bool or type(alternatives) is not tuple:
            return False
        if alternatives or uncertain:
            if kind != "final" or not self.dialogue:
                return False
            from .voice_context import valid_candidates
            if not valid_candidates(message["text"], alternatives):
                return False
        if (not self._started or self._closed or not self.ready or self.role is not self._bound_role
                or kind not in wire.INPUTS or message["sid"] != self.sid
                or message["epoch"] != self.epoch or at < self._last_ms
                or not 0 <= self._now() - at < 1900):
            return False
        if kind == "start":
            if (turn <= self._last_start or self.clock() - self.observed >= 1.9
                    or at < self._binding_ms):
                return False
            self._drop_advice()
            self._last_start = turn
            self._passive = None
            current = Utterance(turn, at, deepcopy(self.field), self.observed, message["source"])
            passive = current.source in ("wake", "open")
            if self._feedback:
                self.interrupt_playback("new input", tentative=passive)
                current.playback = self._feedback.version
            # A capture callback can reach the loop after a newer observation.
            # Its lock cannot establish which enemy the player meant at onset.
            current.lock_lost = int(self.received * 1000) > at
            if passive:
                # VAD opens a tentative utterance before the caller knows who
                # is speaking. Keep both the original lock and any live turn.
                self._passive = current
            else:
                self._interrupt(current)
        else:
            current = self._passive or self._input
            if (not current or current.turn != turn or current.final is not None
                    or turn != self._last_start or at - current.start_ms >= 30000):
                return False
            if kind == "abort":
                if self._passive:
                    self._passive = None
                else:
                    self._input = None
            elif kind == "final":
                current.final = dict(message)
                current.instruction = _classify(message["text"])
                if self.local_commands:
                    order = _short(message["text"])
                    if order != CHAT or current.instruction.kind in LOCAL:
                        current.instruction = order
                if (self._feedback and current.instruction == CHAT
                        and follow_up(message["text"].translate(WIDE_DIGITS))):
                    current.instruction = Instruction("review")
                current.alternatives = alternatives
                uncertain = uncertain or bool(self.dialogue and alternatives and self.dialogue.conflict(current))
                if self.dialogue:
                    self.dialogue.reserve_address(current, uncertain=uncertain)
                if uncertain:
                    if self._passive:
                        self._passive = None
                    else:
                        self._input = None
                    self._last_ms = at
                    self._advice_cue = current.playback, at
                    from .voice_context import advice
                    rows = alternatives or ((message["text"], None),)
                    self._advice = asyncio.create_task(advice(rows, self.dialogue.vocabulary.current,
                                                              self.targets))
                    return True
                if self._passive:
                    self._passive = None
                    if self._feedback and current.playback == self._feedback.version:
                        # A verified final, unlike background speech or an echo,
                        # takes precedence over the previous task's narration.
                        self._feedback.interrupt()
                        current.playback = self._feedback.version
                    self._interrupt(current)
                if self.dialogue and self.dialogue.needs_context(current):
                    self._resolving = asyncio.create_task(
                        self.dialogue.resolve(current, self.targets, self._now()))
        self._last_ms = at
        return True

    def _wait_timeout(self):
        if self._input and self._input.final:
            if self._resolving and not self._resolving.done():
                return min(15, super()._wait_timeout())
            return 0
        if self._passive or (self._input and self._input.source != "text"):
            # Do not spend a full idle poll waiting for the ASR final.
            return min(30, super()._wait_timeout())
        return super()._wait_timeout()

    async def step(self):
        if not self._started or self._closed:
            raise Stopped("inactive voice session")
        try:
            await super().step()
            if (self._feedback and not self._passive and self.ready and self.role is self._bound_role
                    and self.cursor == self.field["cursor"] and not self._closed
                    and self.clock() - self.observed < 1.9):
                line = self._feedback.take(self._now())
                if line:
                    self._external_line = False
                    self.emit("feedback", line)
        except (Stopped, OSError, ValueError):
            await self._forget("session lost")
            await self.close()
            raise

    async def _snapshot(self, *, initial=False):
        field = await super()._snapshot(initial=initial)
        if self.dialogue and self.ready:
            self.dialogue.observe(field, self.targets, self._now())
        for utterance in (self._passive, self._input, self.turn and self.turn.utterance):
            if not utterance:
                continue
            lock = utterance.field["player"].get("enemy_id")
            if lock and (lock != (field["player"] or {}).get("enemy_id")
                         or visible(field).get(lock, {}).get("hp", 0) == 0):
                utterance.lock_lost = True
        return field

    def _merge(self, events):
        if self._external_line and any(e["kind"] in DANGER for e in events):
            self.interrupt_playback("combat changed")
        if self.dialogue and self.dialogue.last and any(e["kind"] == "lock_changed" for e in events):
            self.dialogue.changed_lock = True
        for utterance in (self._passive, self._input, self.turn and self.turn.utterance):
            if utterance and any(e["kind"] == "lock_changed" and e["seq"] > utterance.field["cursor"]
                                 for e in events):
                # A switch away and back between two snapshots is still ambiguous.
                utterance.lock_lost = True
        super()._merge(events)

    def _take_context(self, current):
        """Consume one finished local interpretation, never wait on recognition."""
        from .voice_context import MAX_AGE
        job, self._resolving = self._resolving, None
        try:
            result = job.result()
        except (asyncio.CancelledError, TimeoutError, RuntimeError, OSError, ValueError, TypeError):
            self._hint("uncertain")
            return False
        if self._now() - current.final["at_ms"] >= 1900:
            self._hint("stale")
            return False
        if result.ref and (result.ref is not self.dialogue.last
                           or self._now() - result.ref.at >= MAX_AGE):
            self._hint("lost_reference")
            return False
        if result.ref and result.ref.kind == "ask_target" and result.ref.enemy:
            if self.dialogue.changed_lock or current.field["player"].get("enemy_id") != result.ref.enemy:
                self.dialogue.recent.clear()
                self._hint("lock_changed", result.order.slots)
                return False
        order = result.order
        if result.name:
            matches = [a["target"]["slot"] for a in self.field["party"] if a.get("name") == result.name]
            if tuple(matches) != order.slots:
                self._hint("ambiguous_name")
                return False
        if result.reason:
            self.dialogue.recent.clear()
            if order.kind in ("address", "ask_target"):
                if self.dialogue.address_turn > current.turn:
                    return False
                self.dialogue.address_turn = current.turn
                selected = [t for t in self.targets if t["slot"] in order.slots]
                if not selected:
                    self._hint("not_granted" if order.slots else "ambiguous", order.slots)
                    return False
                locked = current.field["player"].get("enemy_id") if order.kind == "ask_target" else None
                if locked and (current.lock_lost or locked not in visible(current.field)):
                    self._hint("lock_changed", order.slots)
                    return False
                self.dialogue.remember(self._now(), order.kind, selected, enemy=locked)
            self._hint(result.reason, order.slots)
            return False
        if order != CHAT:
            current.instruction = order
            current.resolution = result
        elif current.instruction.kind == "lock":
            self._hint("lost_reference")
            return False
        return True

    async def _advance(self, finished, draining):
        self._hint_tool = None
        if self._passive and self._now() - self._passive.start_ms >= 30000:
            # A missing abort must not leave the output gate closed forever.
            self._passive = None
        if self.role is not self._bound_role:
            await self._reset_scope(self.field, keep_requests=True, reason="role changed")
            return
        if (self._advice and self._advice.done() and not draining
                and self.cursor == self.field["cursor"]):
            job, self._advice = self._advice, None
            try:
                reason, slots = job.result()
            except (asyncio.CancelledError, TimeoutError, OSError, ValueError, TypeError, RuntimeError):
                reason, slots = "uncertain", ()
            self._cue, at = self._advice_cue
            if not self._feedback or self._now() - at < FRESH_MS:
                self._hint(reason, slots)
        current = self._input
        if current:
            if self._now() >= (current.final["at_ms"] + BUDGET_MS if current.final
                               else current.start_ms + 30000):
                self._input = None
                self._drop_context()
                self.emit("discard", "expired input")
                return
            if current.final and self.cursor == self.field["cursor"] and not draining:
                self._cue = current.playback
                if self._resolving:
                    if not self._resolving.done():
                        await super()._advance(finished, draining)
                        return
                    if not self._take_context(current):
                        self._input = None
                        return
                command = current.instruction.kind
                if self._feedback and command == "review":
                    # If a result event arrived with this question, let the normal
                    # single-writer poll collect it first. A new order can preempt.
                    if (self._now() - current.final["at_ms"] < FRESH_MS
                            and any(r.poll_at <= self.clock() for r in self.pending.values())):
                        await super()._advance(finished, draining)
                        return
                    self._input = None
                    if (current.playback == self._feedback.version
                            and self._now() - current.final["at_ms"] < FRESH_MS):
                        self._decision("say", current)
                        self._external_line = False
                        text = current.final["text"].translate(WIDE_DIGITS)
                        self.emit("feedback", self._feedback.review(text, self._now()))
                elif self.local_commands and (command in LOCAL or command in ("redirect", "stop_focus")):
                    self._input = None
                    self.events.clear()
                    self.result = None
                    self._hint_tool = {"recall": "move", "heal": "cast", "lock": "focus",
                                       "cancel": "cancel", "stop_focus": "cancel"}.get(command)
                    await self._short_command(current)
                elif command in ("recall", "cancel"):
                    self._input = None
                    self.events.clear()
                    self.result = None
                    await self._local(current)
                elif current.source != "text" and not self.allow_speech_provider:
                    self._input = None
                    if command != "chat":
                        self._hint("speech_local_only")
                    self.emit("discard", "speech_local_only")
                else:
                    await self._begin(utterance=current)
                return
        # A new emergency can interrupt a routine autonomous turn, never a player.
        if (self.turn and not self.turn.utterance and not self.turn.low_alert
                and any(e["kind"] == "player_low_hp" for e in self.events)):
            self._drop("low hp")
        await super()._advance(finished, draining)

    def _decision(self, action, utterance, request=None):
        if (self._feedback and action not in ("say", "silent")
                and (not utterance or not utterance.resolution
                     or utterance.resolution.order.kind != "redirect")):
            self._feedback.begin(self._cue)
        self.emit("decision", action)
        self.emit("voice_decision", dict(source="provider" if request else "local",
                  turn=request["turn"] if request else utterance.turn, action=action,
                  input_turn=utterance.turn if utterance else None, epoch=self.epoch,
                  elapsed_ms=self._now() - (utterance.final if utterance else request)["at_ms"]))

    def _hint(self, reason, slots=()):
        self.emit("clarify", dict(reason=reason, slots=list(slots)))
        if self._feedback:
            self._feedback.hint(self._cue, reason, slots, _HINTS.get(reason, _HINTS["uncertain"]),
                                self._now(), tool=self._hint_tool)

    def _heal(self, utterance, slots):
        explicit = utterance.instruction.slots or utterance.instruction.everyone
        before, now = ({a["target"]["slot"]: a for a in f["party"]}
                       for f in (utterance.field, self.field))
        candidates, errors = [], {}
        for slot in slots:
            heal, reason = _healer(before[slot], now[slot])
            if reason:
                errors.setdefault(reason, []).append(slot)
            else:
                candidates.append((*heal, slot))
        if not candidates or (explicit and errors):
            # Do not silently drop a named member of an explicit group.
            for reason, members in errors.items():
                self._hint(reason, members)
            if candidates:
                self._hint("group_blocked")
            return None
        if not explicit:
            # A single request for help does not spend every healer's FP.
            candidates = [min(candidates)]
        groups = {}
        for _, sid, slot in candidates:
            groups.setdefault(sid, []).append(slot)
        items = [cast(sid, "player") | {"slots": members} for sid, members in groups.items()]
        return items[0] if len(items) == 1 else dict(orders=items)

    async def _short_command(self, utterance):
        order = utterance.instruction
        command = order.kind
        if command == "clarify":
            self._hint("ambiguous")
            return
        before, now = utterance.field, self.field
        if (scope(before) != scope(now) or self.role.bind(before) != self.targets
                or not self.ready or not self._fresh(now["context"], self.observed)
                or self._now() - utterance.final["at_ms"] >= 1900):
            self._hint("stale")
            return
        bound = [t["slot"] for t in self.targets]
        if not set(order.slots) <= set(bound):
            if self.dialogue:
                self.dialogue.recent.clear()
                self.dialogue.address_turn = utterance.turn
            self._hint("not_granted", [n for n in order.slots if n not in bound])
            return
        if self.dialogue:
            order, reason = self.dialogue.short_answer(utterance, self.targets, before, self._now())
            if reason:
                self._hint(reason)
                return
            utterance.instruction = order
        slots = [s for s in bound if not order.slots or s in order.slots]
        context, observed = before["context"], utterance.observed
        ref = utterance.resolution and utterance.resolution.ref
        redirect = command == "redirect"
        old = self.pending.get(ref.key) if redirect else None
        same_guard = old and ref.kind == "protect" and old.tool == "position"
        if not self._fresh(context, observed) or self._now() - utterance.start_ms >= 1900:
            if command not in ("cancel", "recall", "stop_focus") and not same_guard:
                self._hint("stale", slots)
                return
            # A wake name or a long PTT press can predate the last command.
            # Re-evaluate the selection now, without recycling a game request.
            context, observed = now["context"], self.observed
            self.emit("reconsider", dict(input_turn=utterance.turn, snapshot=context["snapshot_seq"]))

        def supports(tool):
            return all(f["abilities"].get(tool) for f in (before, now))

        if command == "stop_focus":
            if not supports("cancel"):
                self._hint("unsupported", slots)
                return
            await self._stop_reference(utterance, slots[0], context, observed)
            return
        if redirect:
            command = ref.kind
            if not supports("cancel") or any(a["task_id"] for a in now["party"]
                    if a["target"]["slot"] in slots and a["task_id"] != ref.key):
                self._hint("pending", slots)
                return
        if ref and command == "lock" and ref.kind == "lock":
            if self.dialogue.changed_lock or before["player"].get("enemy_id") != ref.enemy:
                self._hint("lock_changed", slots)
                return
        if command == "cancel":
            if supports("cancel"):
                if self.dialogue:
                    self.dialogue.recent.clear()
                await self._stop_owned(utterance, slots, context, observed)
            else:
                self._hint("unsupported", slots)
            return
        intent = None
        if command == "recall" and supports("recall"):
            intent = dict(action="recall", slots=slots)
        elif command == "lock":
            lock = before["player"].get("enemy_id")
            if not lock or not visible(before).get(lock, {}).get("hp", 0):
                self._hint("no_lock", slots)
                return
            if (utterance.lock_lost or now["player"].get("enemy_id") != lock
                    or not visible(now).get(lock, {}).get("hp", 0)):
                self._hint("lock_changed", slots)
                return
            if supports("focus"):
                intent = focus("force", lock) | dict(slots=slots)
        elif command == "protect":
            if supports("focus") and all(any(player_threat(f["player"], e)
                                             for e in visible(f).values()) for f in (before, now)):
                intent = focus("weights", protect=100) | dict(slots=slots)
            elif supports("position"):
                intent = position("follow", -2, 0) | dict(slots=slots)
        elif command == "heal" and supports("cast"):
            intent = self._heal(utterance, slots)
            if not intent:
                return
            slots = [s for item in intent.get("orders", [intent]) for s in item["slots"]]
        if intent is None:
            self._hint("unsupported", slots)
            return
        if redirect and old and old.tactic != {k: intent[k] for k in ("plan", "policy") if k in intent}:
            # Reassignment must retain the original job, including the guard's mode.
            self._hint("lost_reference", slots)
            return
        for request in self.pending.values():
            if not any(t["slot"] in slots for t in request.targets):
                continue
            if (request.detached or request.cancel_sent or not request.receipt
                    or request.tool in ("move", "cancel")
                    or (command != "recall" and request.tool not in ("focus", "position"))):
                self._hint("pending", slots)
                return
        reused = []
        if self.dialogue and intent.get("action") in ("focus", "position"):
            key = "policy" if "policy" in intent else "plan"
            # M4 already deduplicates identical whole groups. A player may
            # now repeat a subset or expand it. Do not reissue the overlap.
            new = []
            for slot in slots:
                active = next(((k, r) for k, r in reversed(self.pending.items())
                               if any(t["slot"] == slot for t in r.targets)), None)
                latest = active and active[1]
                if (not latest or latest.tactic != {key: intent[key]}
                        or not any(r["target"]["slot"] == slot and r["state"] in ("accepted", "running")
                                   for r in latest.receipt["outcomes"])):
                    new.append(slot)
                else:
                    reused.append(slot)
            if not new:
                if not redirect and len(slots) == 1:
                    target = next(t for t in self.targets if t["slot"] == slots[0])
                    self.dialogue.remember(self._now(), command, [target], active[0],
                                           intent[key].get("enemy_id"))
                self.emit("unchanged", intent["action"])
                if self._feedback:
                    self._feedback.begin(self._cue)
                    self._feedback.reuse(reused)
                self._decision("silent", utterance)
                return
            intent["slots"] = new
        if redirect:
            previous = ref.targets[0][0]
            if previous == slots[0]:
                self._decision("silent", utterance)
                return
            if not await self._stop_reference(utterance, previous, context, observed, redirect=True):
                return
            utterance.instruction = Instruction(command, tuple(slots))
        await self._apply(intent, utterance, None, context, observed)
        if reused and self._feedback and self._feedback.origin == utterance.playback:
            self._feedback.reuse(reused)

    async def _stop_reference(self, utterance, slot, context, observed, *, redirect=False):
        from .voice_context import owned_order
        ref = utterance.resolution.ref
        if not owned_order(ref, slot, utterance.field, self.field, self.pending,
                           self._stopped_slots, self._now()):
            self._hint("unverified_task", [slot])
            return False
        if not redirect:
            self._decision("cancel", utterance)
        elif self._feedback:
            # One player correction can stop one actor and assign another.
            self._feedback.begin(self._cue)
        self._stop_id, self._cancel_ok = ref.key, False
        tool = self.pending[ref.key].tool
        self._sending = (self.epoch, self._last_input, utterance.source != "text")
        try:
            sent = await self._send(dict(action="cancel", slots=[slot]), context, observed)
            if not redirect:
                return sent
            if (self._closed or not self._sending
                    or self._sending[:2] != (self.epoch, self._last_input)):
                return False
            if not sent or not self._cancel_ok:
                self._hint("transfer_failed", [slot])
                return False
            old, binding = self.field, self.targets
            fresh = await self._snapshot()
            if scope(fresh) != scope(old) or self.targets != binding:
                await self._reset_scope(fresh, keep_requests=True, reason="transfer preempted")
                return False
            destination = utterance.instruction.slots[0]
            actor = next((a for a in fresh["party"] if a["target"]["slot"] == destination), None)
            if (not await self._stop_events(fresh) or not self._fresh(context, observed)
                    or not fresh["abilities"].get(tool)
                    or not actor or actor.get("task_id") is not None
                    or (ref.kind == "protect" and (tool == "focus") != any(
                        player_threat(fresh["player"], e) for e in visible(fresh).values()))
                    or (ref.enemy and (fresh["player"].get("enemy_id") != ref.enemy
                                       or not visible(fresh).get(ref.enemy, {}).get("hp", 0)
                                       or self.dialogue.changed_lock))
                    or self._closed or not self._sending
                    or self._sending[:2] != (self.epoch, self._last_input)):
                self.emit("discard", "transfer interrupted")
                return False
            return True
        finally:
            self._stop_id = self._sending = None

    def _cancel_reference(self, intent, targets):
        if self._stop_id is None:
            return super()._cancel_reference(intent, targets)
        key = self._stop_id
        original = self.pending.get(key)
        if (not original or original.detached or original.tool == "cancel" or original.cancel_sent
                or any(t not in original.targets or t not in self.targets for t in targets)):
            raise ValueError("cannot stop an unrelated task")
        stopped = self._stopped_slots.setdefault(key, set())
        stopped.update(t["slot"] for t in targets)
        original.cancel_sent = all(t["slot"] in stopped for t in original.targets)
        original.poll_at = 0
        return key, targets

    async def _stop_events(self, fresh):
        """Only the previous stop's own receipt traffic may precede the next group."""
        if self.cursor == fresh["cursor"]:
            return True
        ctx = fresh["context"]
        reply = await self.call("wait_events", session_id=ctx["session_id"],
                                world_id=ctx["world_id"], after=self.cursor, timeout_ms=0)
        if not reply["ok"]:
            return False
        page = reply["data"]
        if ((page["session_id"], page["world_id"]) != (ctx["session_id"], ctx["world_id"])
                or page["gap"] or page["cursor"] != fresh["cursor"]
                or self.cursor + len(page["events"]) != page["cursor"]
                or any(e["seq"] != self.cursor + i or e["kind"] != "result_changed"
                       or e["request_id"] not in self.issued
                       for i, e in enumerate(page["events"], 1))):
            return False
        self.cursor = page["cursor"]
        self._merge(page["events"])
        return True

    async def _stop_owned(self, utterance, slots, context, observed):
        # Group by the newest assignment for each requested slot. A partial
        # stop must not touch any other actor in the same game request.
        remaining, groups = set(slots), []
        for key, request in reversed(self.pending.items()):
            members = [t["slot"] for t in request.targets if t["slot"] in remaining]
            remaining.difference_update(members)
            if not members or request.tool == "cancel" or request.cancel_sent:
                continue
            if request.detached or not request.receipt:
                self._hint("pending", members)
                continue
            live = [r["target"]["slot"] for r in request.receipt["outcomes"]
                    if r["target"]["slot"] in members and r["state"] in ("accepted", "running")
                    and r["target"]["slot"] not in self._stopped_slots.get(key, ())]
            if live:
                groups.append((key, live))
        self._decision("cancel" if groups else "silent", utterance)
        self._sending = (self.epoch, self._last_input, utterance.source != "text")
        try:
            for i, (key, members) in enumerate(groups):
                if i:
                    previous, binding = self.field, self.targets
                    fresh = await self._snapshot()
                    if scope(fresh) != scope(previous) or self.targets != binding:
                        await self._reset_scope(fresh, keep_requests=True, reason="stop preempted")
                        return
                    if (not await self._stop_events(fresh) or not self._fresh(context, observed)
                            or not fresh["abilities"]["cancel"]):
                        self.emit("discard", "stop interrupted")
                        return
                self._stop_id = key
                if not await self._send(dict(action="cancel", slots=members), context, observed):
                    return
        finally:
            self._stop_id = self._sending = None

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
        if (not utterance and self._passive and self._feedback and self._feedback.dirty
                and self.result and not self.events):
            # A discretionary reaction to the result must not replace the
            # unheard receipt while VAD is still deciding who spoke.
            return
        if not utterance and self.pending:
            # Neither task cancellation nor a replacement is an autonomous option
            # while a previous write awaits its final outcome.
            self.events.clear()
            return
        command = utterance.instruction.kind if utterance else "event"
        playback = utterance.playback if utterance else (self._feedback.version if self._feedback else 0)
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
        if self._feedback and not utterance and self.result:
            # Evidence for an expression is not permission to narrate a result.
            # Only the local aggregate has all groups' receipts.
            data["can_speak"] = False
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
                             observed, utterance, command, alert, playback=playback)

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
        self._cue = turn.playback
        if kind in ("silent", "say"):
            if (kind == "say" and self._feedback
                    and (turn.playback != self._feedback.version or self._passive
                         or (explicit and any(e["kind"] in DANGER for e in self.events))
                         or (not explicit and not turn.low_alert
                             and (turn.interrupted or self._now() - req["at_ms"] >= FRESH_MS)))):
                self.emit("discard", "stale speech")
                return
            self._decision(kind, turn.utterance, req)
            if kind == "say":
                self._external_line = bool(self._feedback)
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
        self._sending = (self.epoch, self._last_input,
                         bool(utterance and utterance.source != "text"))
        self._speaking = utterance
        try:
            await self._dispatch(intent, context, observed, explicit=utterance is not None)
        finally:
            self._speaking = None
            self._sending = None

    async def _send(self, intent, context, observed=None):
        # A new start may arrive while an earlier group awaits its first receipt.
        if (self._closed or not self._sending or self._sending[:2] != (self.epoch, self._last_input)
                or self.role is not self._bound_role):
            self.emit("discard", "interrupted")
            return False
        previous = self.submissions
        sent = await super()._send(intent, context, observed)
        if self._feedback and sent and self.submissions == previous:
            # The M4 writer deduplicates whole groups even without Dialogue.
            slots = intent.get("slots") or [t["slot"] for t in self.targets]
            self._feedback.reuse(slots)
        return sent

    async def _record(self, key, reply, *, query=False):
        request = self.pending[key]
        before = request.receipt
        epoch = self.epoch
        await super()._record(key, reply, query=query)
        if key not in self.pending:
            self._stopped_slots.pop(key, None)
        if epoch != self.epoch or request.detached or self._closed:
            return
        if self._feedback and (not reply["ok"] or request.receipt == reply["data"]):
            self._feedback.record(request, query=query, error=not reply["ok"], now=self._now())
        if request.receipt is before:
            return
        if self.dialogue and not query:
            if request.tool == "cancel" and self._stop_id:
                self._cancel_ok = all(r["state"] == "completed" and r["code"] == "cancelled"
                                      for r in request.receipt["outcomes"])
                self.dialogue.recent.clear()
            elif self._speaking and self._sending and self._sending[:2] == (self.epoch, self._last_input):
                order = self._speaking.instruction
                enemy = (request.tactic or {}).get("policy", {}).get("enemy_id")
                mentioned = request.targets
                if order.kind in ("lock", "protect"):
                    # Deduplication may have shrunk only the actual game write.
                    mentioned = [t for t in self.targets if not order.slots or t["slot"] in order.slots]
                self.dialogue.remember(self._now(), order.kind, mentioned, key, enemy)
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
