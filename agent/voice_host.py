"""Voice 0.1 single-writer host. All game I/O stays on the M4 step loop."""
import asyncio
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, replace
import re
from time import perf_counter

import voice_contract as wire

from .host import Host, ObservationUnavailable, Stopped, low, scope
from .role import (Role, alive, can_cease, cast, choices, equipped_spells, expression_safe, focus, intent_kind,
                   observation, player_threat, position, pursuit_height_ok, spell_error, visible)
from .stdio import project_history
from .voice_feedback import Feedback, FRESH_MS, NUMBERS, follow_up
from .voice_scout import choices as scout_choices
from .voice_social import Social
from .voice_tactics import STOP, Tactics, fighting_at_expiry, offensive, stand_down


BUDGET_MS = 12000
_KEEP = object()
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
    placement: tuple = ()

    def agrees(self, intent, targets):
        if self.placement:
            # A nudge is an exact amendment, not permission to change the
            # formation, its members or its movement parameters.
            slots = self.slots or tuple(t["slot"] for t in targets)
            return (intent.get("action") == "position" and
                    intent.get("plan") == position(*self.placement)["plan"] and
                    set(intent.get("slots", [t["slot"] for t in targets])) == set(slots))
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
    provider_revision: int = 0
    position_base: int | None = None
    placement: object | None = None
    reading: str | None = None
    spoken_alias: str | None = None
    pact_revision: int = 0
    pact: object | None = None

    def conflicts_with_member(self, field):
        return self.spoken_alias and any(a.get("name") == self.spoken_alias for a in field["party"])


@dataclass
class WaitingOrder:
    """One unsent player instruction for one actor, never a saved tool call."""
    utterance: Utterance
    intent: dict
    deadline: float
    after_seq: int
    poll_at: float
    cancel_key: str | None = None
    ack: str | None = None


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
    cancel_key: str | None = None
    fallback: bool = False


CHAT = Instruction("chat")
AMBIGUOUS = Instruction("clarify")
LOCAL = {"recall", "cancel", "lock", "heal", "protect", "clarify"}
DANGER = {"hit", "death", "player_low_hp"}

# Require a complete clause. Never extract an order from a sentence merely
# because a speech recognizer put a comma or a full stop before the verb.
SHORT = (
    ("recall", re.compile(r"回来|归队|回到我身边")),
    ("cancel", re.compile(r"停|停下|停止|停手|住手|停火|停止攻击|取消指令")),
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
    "ambiguous": "请说清号位和动作，例如「一号回来」或「全体打这个」。",
    "not_granted": "有未授权的号位，请重新点名。",
    "unsupported": "当前无法执行这条指令。",
    "pending": "上一条指令还在处理中。",
    "group_blocked": "本次未下达治疗指令，请点名能施法的队友。",
    "no_lock": "请先锁定要攻击的敌人，再说「打这个」。",
    "height_gap": "我和目标高差太大，先找个同层的位置吧。",
    "target_too_far": "目标离你太远了，得再靠近一些。",
    "pursuer_too_far": "我离你太远，得先归队。",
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
    "position_reference": "无法确认之前的站位。请重新说方向，例如「去我右边两米」。",
    "position_range": "这次调整会超出站位范围，请换个位置。",
    "formation_stopped": "我还在停战，先让我恢复自由战斗吧。",
    "unclear_direction": "没有听清方向，请重说左右和距离，例如「去我右侧两米」。",
    "unclear_review": "是问之前的治疗吗？可以说「刚才治疗结果怎么样」。",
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


_DISTANCE = r"(?:10|[1-9一二三四五六七八九十两])米"
_DIRECTION = r"(?:左前|左后|右前|右后|前|后|左|右)"
_PLACE = re.compile(
    rf"(?:请|麻烦)?(?:你们?|大家|全体)?(?P<again>再)?"
    rf"(?P<verb>去|到|绕到|走到|移动到|站到|站在|往|向|靠|挪到|移到|在)?"
    rf"(?:我(?:的)?)?(?P<side>{_DIRECTION})(?:手边|方|面|边|侧)?"
    rf"(?P<move>移动|挪|移|走|靠)?(?P<distance>{_DISTANCE}|一点点?|一些|半步)?"
    rf"(?P<hold>等我|等着我|等着|守着|待命|站住)?(?:吧)?")
_UNCLEAR_DIRECTION = re.compile(
    rf"(?:我(?:要|去|来)?(?:引怪|探路))?(?:第?(?:{SLOT})号)?你?"
    rf"(?:去|到|往|向|绕道|绕到|站在|在)我?(?:又干|又敢|又赶|右赶|又边|左编)"
    rf"(?:一点点?|{_DISTANCE})?(?:等我|等着|跟着我)?")
_UNCLEAR_REVIEW = re.compile(
    rf"(?:第?(?:{SLOT})号)?你?(?:刚才|刚刚|之前|方才|刚)?你?"
    r"(?:为什么|怎么|为啥)没(?:来|乃|耐|哪|奈)(?:到|上)?我(?:呢|啊|呀)?")


def _speech_hint(text):
    """Recognize a possible confusion without granting a command."""
    phrase = re.sub(r"[\s，,]", "", text).rstrip("。!！?？")
    if _UNCLEAR_DIRECTION.fullmatch(phrase):
        return "unclear_direction"
    if _UNCLEAR_REVIEW.fullmatch(phrase):
        return "unclear_review"


def _placement(s, slots):
    """Only complete, explicit player-relative placements can offer a move."""
    m = _PLACE.fullmatch(s)
    if not m or not (m["verb"] or m["move"] or m["hold"] or m["again"]):
        return None
    if m["verb"] == "在" and not m["hold"] and not m["move"]:
        return None
    side, distance = m["side"], m["distance"]
    nudge = bool(m["again"] or m["move"] or distance in ("一点", "一点点", "一些", "半步"))
    if distance and distance.endswith("米"):
        n = distance[:-1].replace("两", "二")
        meters = int(n) if n.isascii() else NUMBERS.index(n) + 1
    else:
        # An isolated once target must clear the DLL's 1.25 m arrival band.
        meters = 2
    if len(side) == 2:
        meters = max(1, round(meters / 2 ** .5))
    forward = meters * (int("前" in side) - int("后" in side))
    right = meters * (int("右" in side) - int("左" in side))
    mode = "hold" if m["hold"] else "again" if m["again"] else "nudge" if nudge else "once"
    return Instruction("position", slots, placement=(mode, forward, right))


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
    placement = _placement(s, slots)
    if placement:
        return placement
    if re.fullmatch(r"(?:你们?|全体|大家)?(?:跟我走|跟上|跟紧|跟着|跟随)(?:吧)?", s):
        return Instruction("follow", slots, ((slots, 0, 0),))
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
    s = re.sub(r"\s", "", text).rstrip("。!！").translate(WIDE_DIGITS)
    # A reference to the previous conversation ("刚才说了什么") is not
    # a request for a game receipt. Keep ordinary follow-ups conversational.
    if (re.match(r"^(?:你们?)?(?:刚刚|刚才|之前|方才)", s)
            and re.search(r"什么|为啥|为什么|怎么|如何|吗|呢|哪|结果|做了|干了|发生", s)
            and re.search(r"做了|干了|发生|结果|指令|命令|行动|任务|奶|治疗|治上|加血|施法|"
                          r"归队|回来|跟随|跟上|站位|驻守|攻击|追击|招手|执行|成功|失败", s)):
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
    if command == "position":
        return kind == "position"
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
                 spoken_feedback=False, coalesce_feedback=False, conversation=None, pacts=None,
                 semantic=False):
        super().__init__(role, call, provider, emit, clock=clock, timing=timing)
        if not all(type(v) is bool for v in (local_commands, allow_speech_provider,
                                             context_enabled, spoken_feedback, coalesce_feedback, semantic)):
            raise ValueError("expected boolean voice options")
        self.local_commands = local_commands or context_enabled
        self.pacts = pacts if self.local_commands else None
        self.allow_speech_provider = allow_speech_provider
        self.semantic = semantic
        self.companion_name = None
        self._last_formation = None
        self._scope_slots = role.slots
        self.paused = False
        self._waiting_for_frame = False
        self._social = Social(conversation, self._now())
        self._tactics = Tactics()
        self._scout_wait = (None, 0)
        self._spoken_feedback = spoken_feedback
        self._coalesce = coalesce_feedback
        self._feedback = (Feedback(coalesce=coalesce_feedback, companion=role.tactical)
                          if spoken_feedback or conversation is not None else None)
        self._provider_revision = 0
        self._local_floor = 0
        self._model_writing = False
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
        self._binding_notice = None
        self._closed = self._started = False
        self._last_input = self._last_start = self._decision_id = 0
        self._last_ms = -1
        self._input = self._passive = None
        self._cancelled = set()
        self._receipts = deque(maxlen=16)
        self._sending = None
        self._stop_id = None
        self._stopped_slots = {}
        self._waiting: dict[int, WaitingOrder] = {}
        self._issuing = self._retrying = None
        self._quiet_requests = set()

    def _now(self):
        return int(self.clock() * 1000)

    def _ttl(self, tool):
        # A valid gesture can still be animating at the usual six-second
        # deadline. This affects the game task, never the age of a decision.
        if self.role.tactical and tool in ("recall", "move", "focus", "position", "cast"):
            return 15000
        return 15000 if tool == "gesture" else super()._ttl(tool)

    @property
    def conversation(self):
        return self._social.mode

    @property
    def ready(self):
        return not self._waiting_for_frame and super().ready

    def activity(self):
        """Local diagnostics. No utterances, role descriptions or game IDs."""
        return dict(conversation=self.conversation, paused=self.paused,
                    mode=self.role.mode, epoch=self.epoch, **self._social.counts)

    def reconfigure(self, *, role=None, conversation=_KEEP, paused=_KEEP, reset=False):
        """Apply local settings synchronously on the single writer's loop."""
        if self._closed:
            raise Stopped("inactive voice session")
        role = self.role if role is None else role
        if (not isinstance(role, Role) or not wire.printable(role.persona, 1024)
                or (self._scope_slots != "all" and (role.slots == "all"
                    or not set(role.slots) <= set(self._scope_slots)))):
            raise ValueError("invalid voice role or slots")
        paused = self.paused if paused is _KEEP else paused
        conversation = self.conversation if conversation is _KEEP else conversation
        if type(paused) is not bool or type(reset) is not bool:
            raise ValueError("invalid voice configuration")
        if not reset and (role, conversation, paused) == (self.role, self.conversation, self.paused):
            return False
        # Validate the whole selection before invalidating the previous one.
        settings = Social(conversation, self._now())
        targets = role.bind(self.field) if self.field else []
        detach = reset or (role.persona, role.slots) != (self.role.persona, self.role.slots)
        self.role = self._bound_role = role
        self.paused = paused
        self._social = settings
        self.targets = targets
        if self._started:
            self._invalidate("paused" if paused else "reconfigured", keep_requests=True, detach=detach)
        if self._spoken_feedback or conversation is not None:
            if self._feedback is None or self._feedback.companion != role.tactical:
                self._feedback = Feedback(coalesce=self._coalesce, companion=role.tactical)
        else:
            self._feedback = None
        return True

    def reset_provider(self):
        """Fence decisions across reconnects without touching the local command path."""
        if self._closed:
            return
        self._provider_revision += 1
        self._waiting.clear()
        self._tactics.scout.reset_walk()
        self._drop("provider changed")
        if self._model_writing:
            self._sending = None
        if self._external_line:
            self.interrupt_playback("provider changed")
        self._receipts.clear()
        self.events.clear()
        self.result = self.retry_after = None
        self.retired.update(self.issued)
        if self.field:
            self.history_floor = self.field["context"]["sample_ms"]
        self._social.pending_since = None

    def clear_recall(self):
        """A correction cannot let a stale answer through or revoke a game receipt."""
        if self.turn and self.turn.command == "chat":
            self._drop("memory changed")
        if self._external_line:
            self.interrupt_playback("memory changed")

    async def start(self, *, reconnecting=False):
        if self._closed or self._started:
            raise Stopped("voice session already used")
        self._rebinding = reconnecting
        await super().start()
        if reconnecting and not self.ready:
            raise Stopped("not_granted")
        self._scene = scope(self.field)[:3]
        self._binding_ms = self._now()
        self._started = True
        self._binding_status()
        if reconnecting:
            # A new link grants no new intent. Ignore events up to this
            # snapshot and never initiate a second turn for the old scene.
            self.low_seen = low(self.field["player"])
            self.fresh_bind = False
            self.history_floor = self.field["context"]["sample_ms"]
            self._tactics.next_check = self._now() + 7000
            self._rebinding = False
            return
        if (self.conversation in ("B", "C") and self.ready and not self.role.proactive
                and low(self.field["player"])):
            self.low_seen = True
            await self._begin(initial_low=True)

    def _retire(self, task):
        self._cancelled.discard(task)
        if not task.cancelled():
            task.exception()  # Retrieve errors even from a provider that ignored cancellation.

    def _drop(self, reason=None):
        if self.turn:
            if self.turn.command == "scout":
                self._tactics.scout.aborted(self._now())
                if reason:
                    self._scout_log("dropped", reason, turn=self.turn.request["turn"])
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
        self._waiting.clear()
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

    def _invalidate(self, reason, *, keep_requests, detach=True):
        self.epoch += 1
        self._waiting.clear()
        self._quiet_requests.clear()
        if self.pacts:
            self.pacts.reset()
        self._provider_revision += 1
        self._local_floor = self.submissions
        self._drop()
        self._sending = None
        self.interrupt_playback(reason, clear=True)
        self._binding_ms = self._now()
        self._bound_role = self.role
        self._input = self._passive = None
        self._stopped_slots.clear()
        self._drop_context()
        if self.dialogue:
            self.dialogue.clear()
        self._receipts.clear()
        self._social.reset(self._now())
        self._tactics = Tactics()
        self._scout_wait = (None, 0)
        self.low_seen = False
        self.history_floor = self.field["context"]["sample_ms"]
        self.retired.update(self.issued)
        if detach:
            self.issued.clear()
            for request in self.pending.values():
                request.detached = True
                request.poll_at = 0
        self._clear_state(reason, keep_requests=keep_requests)
        self.emit("voice_reset", dict(epoch=self.epoch, reason=reason))

    async def _forget(self, reason, *, keep_requests=False):
        self._invalidate(reason, keep_requests=keep_requests)

    async def _reset_scope(self, field, *, keep_requests, reason="control or binding changed"):
        # Same-session, same-world commands can still be looked up by their original
        # ID across a player takeover. Only poll them, never rebind them or speak.
        scene = scope(field)[:3]
        keep = bool(field["player"]) and (keep_requests or scene == self._scene)
        self._scene = scene
        await super()._reset_scope(field, keep_requests=keep, reason=reason)
        self._binding_status()

    def _binding_status(self):
        slots = self.role.slots
        if slots == "all" or len(slots) != 1 or self.paused:
            return
        if self.ready:
            state = "ready"
        elif not alive(self.field["player"]) or self.field["control"] != "ready":
            state = "waiting"
        elif not any(a["target"]["slot"] == slots[0] and alive(a) for a in self.field["party"]):
            state = "missing"
        else:
            state = "ungranted"
        previous, self._binding_notice = self._binding_notice, state
        if state != previous and (previous or state != "ready"):
            self.emit("voice_binding", dict(state=state))

    def discard_speech(self):
        """Invalidate speech without cancelling text, autonomous turns or game writes."""
        self.interrupt_playback("speech stopped")
        self._waiting = {s: w for s, w in self._waiting.items() if w.utterance.source == "text"}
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
        self._tactics.interrupt(self._now())
        self._drop_context()
        self._drop("interrupted")
        if self._input:
            self.emit("discard", "interrupted")
        self._last_input = utterance.turn
        self._input = utterance

    def feed(self, message, *, alternatives=(), uncertain=False,
             speech_names=None, uncertain_name=False) -> bool:
        """Bind at start, queue one final, and never issue a tool call from the input path."""
        try:
            wire.validate(message)
        except (ValueError, TypeError, RecursionError):
            return False
        kind, turn, at = message["kind"], message["turn"], message["at_ms"]
        if type(uncertain) is not bool or type(alternatives) is not tuple:
            return False
        if (type(uncertain_name) is not bool or (uncertain_name and speech_names is None)
                or speech_names is not None and (kind != "final" or type(speech_names) is not tuple
                    or alternatives or uncertain or not self.dialogue or not self.allow_speech_provider
                    or self.conversation not in ("B", "C"))):
            return False
        if alternatives or uncertain:
            if kind != "final" or not self.dialogue:
                return False
            from .voice_context import valid_candidates
            if not valid_candidates(message["text"], alternatives):
                return False
        if (not self._started or self.paused or self._closed or not self.ready or self.role is not self._bound_role
                or kind not in wire.INPUTS or message["sid"] != self.sid
                or message["epoch"] != self.epoch or at < self._last_ms
                or not 0 <= self._now() - at < 1900):
            return False
        if kind == "start":
            if (turn <= self._last_start or self.clock() - self.observed >= 1.9
                    or at < self._binding_ms):
                return False
            if message["source"] != "free":
                self._drop_advice()
            self._last_start = turn
            self._passive = None
            current = Utterance(turn, at, deepcopy(self.field), self.observed, message["source"])
            current.provider_revision = self._provider_revision
            if self.pacts:
                current.pact_revision = self.pacts.revision
            passive = current.source in ("wake", "open", "free")
            if self._feedback:
                # Automatic free capture can still turn out to be noise or
                # echo. Don't invalidate the last reply until a real final.
                if current.source != "free":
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
                if speech_names is not None and current.source != "ptt":
                    return False
                current.final = dict(message)
                if (self.role.tactical and not (self.semantic and current.source == "free")
                        and stand_down(message["text"])):
                    self._tactics.stop(self._now())
                # A voice captured in the room is not necessarily speaking to
                # this character. Do not turn a matching substring or short
                # command into an order before the provider has decided.
                ambient = self.semantic and current.source in ("free", "wake")
                current.instruction = CHAT if ambient else _classify(message["text"])
                if self.local_commands and not ambient:
                    order = _short(message["text"])
                    if order != CHAT or current.instruction.kind in LOCAL:
                        current.instruction = order
                if (current.source == "text" and self.semantic and self.role.tactical
                        and current.instruction.kind == "cancel" and not self.pending
                        and can_cease(current.field, self.targets)):
                    # Only the dedicated PTT control can stop native combat locally.
                    current.instruction = CHAT
                if self.semantic and self.role.tactical and len(self.targets) == 1:
                    from .voice_formation import parse
                    current.placement = parse(message["text"], current.field, self.targets, name=self.companion_name)
                    if (not ambient and current.placement and current.placement.error == "position_reference"
                            and current.instruction.kind == "position" and self._standing_order(current)):
                        current.placement = None  # Prefer the existing timed order's incremental adjustment.
                    if current.placement:
                        # A parsed offset only constrains the invitation. The
                        # provider can still decline or choose to stay silent.
                        current.instruction = CHAT
                if (self._feedback and current.instruction == CHAT
                        and follow_up(message["text"].translate(WIDE_DIGITS))):
                    current.instruction = Instruction("review")
                self.emit("voice_input", dict(input_turn=current.turn, epoch=self.epoch,
                          origin=current.source, kind=current.instruction.kind))
                if speech_names is not None and not current.placement:
                    from .voice_transcript import interpret
                    reading = interpret(message["text"], speech_names, uncertain_name=uncertain_name,
                                        field=current.field, targets=self.targets)
                    if reading:
                        current.instruction = reading.order
                        current.reading = reading.reason
                        current.spoken_alias = reading.alias
                current.alternatives = alternatives
                uncertain = uncertain or bool(self.dialogue and alternatives and self.dialogue.conflict(current))
                if self.dialogue and not ambient:
                    self.dialogue.reserve_address(current, uncertain=uncertain)
                if uncertain:
                    self._drop_advice()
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
                        if current.source == "free":
                            # Stop playback now. A model may still choose silence,
                            # so retain independent evidence from earlier writes.
                            self.interrupt_playback("new input", tentative=ambient)
                        elif not ambient:
                            self._feedback.interrupt()
                        current.playback = self._feedback.version
                    self._interrupt(current)
                if (self.pacts and current.source in ("text", "ptt") and current.instruction == CHAT
                        and not alternatives and not uncertain_name and current.reading is None):
                    current.pact = self.pacts.classify(message["text"])
                elif self.pacts and current.source == "free" and self.semantic and self.allow_speech_provider:
                    current.pact = self.pacts.classify_free(message["text"], alternatives=alternatives)
                if (not ambient and not current.pact and not current.placement
                        and self.dialogue and current.reading is None
                        and self.dialogue.needs_context(current)):
                    self._resolving = asyncio.create_task(
                        self.dialogue.resolve(current, self.targets, self._now()))
        self._last_ms = at
        return True

    @property
    def _free_pending(self):
        return self._passive is not None and self._passive.source == "free"

    def _wait_timeout(self):
        if self._free_pending:
            # A completed decision or queued final can't be consumed yet.
            # Don't spin on Host's zero timeout, but still poll due receipts.
            due = min((r.poll_at for r in self.pending.values()), default=None)
            return 30 if due is None else min(30, max(0, int((due - self.clock()) * 1000)))
        if self._input and self._input.final:
            if self._resolving and not self._resolving.done():
                return min(15, super()._wait_timeout())
            return 0
        if self._passive or (self._input and self._input.source != "text"):
            # Do not spend a full idle poll waiting for the ASR final.
            return min(30, super()._wait_timeout())
        return super()._wait_timeout()

    # Setup opts in only while monitoring the specific game it launched.
    game_bound = False

    def _can_wait_for_frame(self, error):
        return (isinstance(error, ObservationUnavailable)
                or self.game_bound and str(error) == "inactive")

    async def step(self):
        if not self._started or self._closed:
            raise Stopped("inactive voice session")
        try:
            try:
                await super().step()
            except Stopped as exc:
                if not self._can_wait_for_frame(exc):
                    raise
                await self._wait_for_frame()
                return
            if (self._feedback and not self.paused and not self._passive and self.ready
                    and self.role is self._bound_role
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

    async def _wait_for_frame(self):
        # The Bridge has already fenced writes. Keep only this connection and
        # ask for a newer observation. Never retry a command or replay a turn.
        previous = self.field["context"]
        perception, targets = self.field["perception"], self.targets
        self._waiting_for_frame = True
        self._invalidate("waiting for game frame", keep_requests=True)
        # The Bridge marks its lease inactive after two seconds without a
        # snapshot. On resumption one or more inactive frames can arrive
        # before the next heartbeat reactivates the *same* authenticated link.
        limit = 10 if self.game_bound else 3
        deadline = self.clock() + limit
        try:
            async with asyncio.timeout(limit):
                while self.clock() < deadline:
                    await asyncio.sleep(.08)
                    try:
                        field = await super()._snapshot()
                    except Stopped as exc:
                        if self._can_wait_for_frame(exc):
                            continue
                        raise
                    ctx = field["context"]
                    if ctx["session_id"] != previous["session_id"]:
                        raise Stopped("session_changed")
                    if ctx["controller_id"] != previous["controller_id"]:
                        raise Stopped("not_granted")
                    if self.game_bound:
                        if ctx["world_id"] != previous["world_id"]:
                            raise Stopped("world_changed")
                        if field["perception"] != perception or (
                                field["control"] == "ready" and targets and targets != self.targets):
                            raise Stopped("not_granted")
                    if self.clock() >= deadline:
                        break
                    if ctx["snapshot_seq"] <= previous["snapshot_seq"]:
                        continue
                    if field["control"] == "ready" and not self.targets:
                        raise Stopped("not_granted")
                    self._waiting_for_frame = False
                    await self._reset_scope(field, keep_requests=False,
                                            reason="game frame restored")
                    # Waiting is not itself a new invitation to act or speak.
                    self.fresh_bind = not self.game_bound and self.ready and not self.pending
                    return
        except TimeoutError:
            pass
        raise Stopped("unavailable")

    async def _snapshot(self, *, initial=False):
        field = await super()._snapshot(initial=initial)
        formation = self.formation()
        if formation != self._last_formation:
            self._last_formation = formation
            self.emit("formation", formation or {"state": "off"})
        if self.pacts:
            self.pacts.observe(self)
        if self.dialogue and self.ready and not self.paused:
            self.dialogue.observe(field, self.targets, self._now())
        for utterance in (self._passive, self._input, self.turn and self.turn.utterance,
                          *(w.utterance for w in self._waiting.values())):
            if not utterance:
                continue
            lock = utterance.field["player"].get("enemy_id")
            if lock and (lock != (field["player"] or {}).get("enemy_id")
                         or visible(field).get(lock, {}).get("hp", 0) == 0):
                utterance.lock_lost = True
        return field

    def formation(self):
        """Only report a position actually observed on the current authorized actor."""
        if self.ready and self.role.tactical and self.field and len(self.targets) == 1:
            actor = Tactics.member(self.field, self.targets)
            if actor and actor.get("exclusive") and actor.get("formation"):
                return dict(actor["formation"])

    def _merge(self, events):
        if (self.conversation or self.pacts or self._waiting) and any(
                (e["kind"] == "death" and e["subject"] is None)
                or (e["kind"] in ("gone", "summoned", "death") and e["subject"] in self.targets)
                for e in events):
            # A death and resummon can fit between observations. A public
            # lifecycle event takes priority even if the same slot reappears.
            self._invalidate("actor lifecycle", keep_requests=True)
            return
        if self._external_line and any(e["kind"] in DANGER for e in events):
            self.interrupt_playback("combat changed")
        if (self.pacts and not self.paused and self.ready and low(self.field["player"])
                and any(e["kind"] == "player_low_hp" for e in events)):
            self.pacts.offer("observation", [], "low_hp")
        if self.dialogue and self.dialogue.last and any(e["kind"] == "lock_changed" for e in events):
            self.dialogue.changed_lock = True
        for utterance in (self._passive, self._input, self.turn and self.turn.utterance,
                          *(w.utterance for w in self._waiting.values())):
            if utterance and any(e["kind"] == "lock_changed" and e["seq"] > utterance.field["cursor"]
                                 for e in events):
                # A switch away and back between two snapshots is still ambiguous.
                utterance.lock_lost = True
        if not self.events:
            self._social.pending_since = None
        super()._merge(events)
        if self.conversation:
            self._social.collect(self.events, self._now())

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
        if (result.reason == "possible_heal" and current.source == "text"
                and self.conversation in ("B", "C") and current.instruction == CHAT):
            # Preserve literal typed puns in a live conversation. Command-only
            # clients keep their existing prompt for an ambiguous request.
            return True
        if result.name:
            matches = [a["target"]["slot"] for a in self.field["party"] if a.get("name") == result.name]
            if tuple(matches) != order.slots:
                self._hint("ambiguous_name")
                return False
        if (self.semantic and result.reason in ("ambiguous", "lost_reference", "identify_target")
                and current.instruction.kind in ("chat", "clarify", "lock")
                and not self.dialogue.last and current.field["player"].get("enemy_id")
                and not current.lock_lost):
            from .voice_semantics import eligible
            if eligible(current, self.targets):
                # No earlier task is being redirected. Let the companion decide
                # whether this utterance refers to the live lock or needs a question.
                current.instruction = CHAT
                return True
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
        if self.paused:
            self.events.clear()
            self.result = None
            await super()._advance(finished, True)  # Original-ID queries only.
            return
        # Free capture is tentative. Track travel through it, including real
        # turns and threats. The read-only gate below still blocks dispatch.
        if (self._scout_gate(observing=True) is None
                and self._tactics.scout_safe(self.field, self.targets, self._now())):
            self._tactics.scout.observe(self.field, self._now())
        else:
            self._tactics.scout.reset_walk()
        holding = self._free_pending
        if (self._advice and self._advice.done() and not draining and not holding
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
            if (current.final and not holding and self.cursor == self.field["cursor"]
                    and (not draining or (self.conversation and self.local_commands
                                            and (current.pact and current.source != "free"
                                                 or current.instruction.kind in LOCAL)))):
                self._cue = current.playback
                if current.pact:
                    rule = self.pacts.resolve(self, current)
                    if not rule:
                        self._input = None
                        return
                    # Room audio must still go through the model. Only typed
                    # and push-to-talk invocations become local short orders.
                    current.instruction = (CHAT if current.source == "free"
                                           else Instruction(rule["verb"], tuple(rule["slots"])))
                if self._resolving:
                    if not self._resolving.done():
                        await super()._advance(finished, draining)
                        return
                    if not self._take_context(current):
                        self._input = None
                        return
                # Collect an arriving receipt once before selecting the reply.
                # A pending movement alone is not evidence of a healing attempt.
                if (self._feedback and current.instruction.kind == "review"
                        and self._now() - current.final["at_ms"] < FRESH_MS
                        and any(r.poll_at <= self.clock() for r in self.pending.values())):
                    await super()._advance(finished, draining)
                    return
                if current.reading == "heal_review" and self._feedback.review(
                        current.final["text"].translate(WIDE_DIGITS), self._now(), healing=True, missing=None) is None:
                    # No matching receipt. The character may respond to the
                    # question, but may not inherit an unrelated order.
                    current.instruction, current.reading = CHAT, "conversation"
                if (current.conflicts_with_member(self.field)
                        or current.reading == "heal" and not low(self.field["player"])):
                    current.instruction, current.reading = CHAT, "conversation"
                command = current.instruction.kind
                if current.reading:
                    self.emit("speech_context", dict(turn=current.turn, kind=current.reading))
                if self.conversation:
                    self._social.engaged(self._now())
                    if (command == "chat" and not current.placement
                            and not (self.semantic and current.source in ("free", "wake"))):
                        if (current.source != "text" and not current.reading
                                and (hint := _speech_hint(current.final["text"]))):
                            self._input = None
                            self._hint(hint)
                            return
                        category = self._social.player(current.final["text"])
                        self.emit("conversation", dict(kind=category, input_turn=current.turn, epoch=self.epoch))
                        if self.conversation == "A" or category == "aside":
                            self._input = None
                            self._decision("silent", current)
                            return
                if (self._feedback and command == "review"
                        and not (self.semantic and current.source in ("free", "wake"))):
                    self._input = None
                    if (current.playback == self._feedback.version
                            and self._now() - current.final["at_ms"] < FRESH_MS):
                        self._decision("say", current)
                        self._external_line = False
                        text = current.final["text"].translate(WIDE_DIGITS)
                        self.emit("feedback", self._feedback.review(
                            text, self._now(), healing=current.reading == "heal_review"))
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
                elif current.provider_revision != self._provider_revision:
                    self._input = None
                    self.emit("discard", "provider changed")
                elif current.source != "text" and not self.allow_speech_provider:
                    self._input = None
                    if command != "chat":
                        self._hint("speech_local_only")
                    self.emit("discard", "speech_local_only")
                elif self.conversation and command in ("position", "follow", "beckon", "switch") and not set(
                        current.instruction.slots) <= {t["slot"] for t in self.targets}:
                    self._input = None
                    self._hint("not_granted", current.instruction.slots)
                elif command == "position" and not self._resolve_placement(current):
                    self._input = None
                else:
                    await self._begin(utterance=current)
                return
        # A new emergency may interrupt conversation, never a player's order.
        if (self.turn and (not self.turn.utterance or (self.conversation and self.turn.command == "chat"))
                and not self.turn.low_alert
                and any(e["kind"] == "player_low_hp" for e in self.events)):
            self._drop("low hp")
        # Use the existing read-only path during free capture. Expiry and
        # original-ID polling continue. Abort leaves the same decision to be
        # checked against the next live frame, final preempts it in feed().
        await super()._advance(finished, draining or holding)

    def _scout_gate(self, *, observing=False):
        if not (self.semantic and self.role.tactical and self.role.mode == "C"
                and self.role.slots != "all" and len(self.targets) == 1 and self.ready and not self.paused):
            return "unsupported"
        if self._input or (self._passive and not (observing and self._free_pending)):
            return "input"
        if self._waiting or self.pending or self.events or self.result or (self.turn and self.turn.command != "scout"):
            return "busy"
        if self.cursor != self.field["cursor"] or not self._fresh(self.field["context"], self.observed):
            return "stale"
        return None

    def _scout_log(self, stage, reason, **extra):
        # Relative distances only. Don't persist movement samples, headings or text.
        if self.field and self.field.get("player"):
            actor = Tactics.member(self.field, self.targets)
            if actor and actor.get("distance_m") is not None:
                extra["distance_m"] = round(actor["distance_m"], 1)
                lead = self._tactics.scout.lead_m(self.field, actor)
                if lead is not None:
                    extra["lead_m"] = round(lead, 1)
        self.emit("scout", dict(stage=stage, reason=reason, **extra))

    def _scout_ready(self, *, returning=False, observing=False):
        now = self._now()
        reason = self._scout_gate(observing=observing) or self._tactics.scout_reason(
            self.field, self.targets, now, returning=returning)
        if reason is None:
            return True
        if returning and self.turn:
            self._scout_log("invalid", reason, turn=self.turn.request["turn"])
        elif (not returning and reason != "unsupported" and not self.pending
              and self.field["player"].get("action") == "moving"):
            previous, after = self._scout_wait
            if reason != previous and now >= after:
                self._scout_wait = (reason, now + 3000)
                self._scout_log("waiting", reason)
        return False

    async def _autonomous(self):
        if self._waiting:
            if not (self.paused or self._input or self._passive):
                await self._resume_order()
            return
        if self.conversation is None and not self.role.tactical:
            return await super()._autonomous()
        if self.paused or self._input or self.clock() - self.observed >= 1.9 or (
                self.role.tactical and self._passive):
            return
        now, policy = self._now(), self._social
        if self.role.tactical and self.ready and self._fresh(self.field["context"], self.observed):
            order = self._tactics.standing(self.field, self.targets, self.pending, now)
            if order:
                # The player already arranged this support. Still use a fresh
                # ordinary write and the same receipt / priority machinery.
                await self._apply(order, None, None, self.field["context"], self.observed)
                return
        fresh, self.fresh_bind = self.fresh_bind, False
        alert = any(e["kind"] == "player_low_hp" for e in self.events)
        if fresh and low(self.field["player"]):
            self.low_seen = alert = True
        if self.events and not alert and policy.pending_since is not None:
            age = now - policy.pending_since
            if age < policy.MERGE_MS:
                return
            if age >= policy.MAX_AGE_MS:
                self.events.clear()
        idle = (self.conversation == "C" and not policy.idle_sent and not self.events and not self.result
                and not self._passive and not self.pending and now >= policy.idle_at)
        if idle:
            policy.idle_sent = True
        check = (self.role.tactical and self.role.proactive and (
                 not self.pending or self._tactics.interruptible_follow(self.pending, self.field, self.targets))
                 and self._tactics.ready(self.field, self.targets, now))
        if self.events or self.result or alert or idle or check or (fresh and self.role.proactive):
            await self._begin(initial_low=alert, idle=idle)
        elif self._scout_ready():
            await self._begin(scout=True)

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
            if (command not in ("cancel", "recall", "stop_focus") and not same_guard
                    and not (self.role.tactical and command == "lock")):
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
            if (utterance.source == "ptt" and not self.pending and not utterance.pact
                    and can_cease(before, self.targets) and can_cease(now, self.targets)):
                await self._apply(position("cease"), utterance, None, now["context"], self.observed)
                return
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
                if self.role.tactical:
                    from .role import focus_options
                    options = focus_options(now, self.targets)
                    plan = next((a for a in options if a["policy"]["mode"] == "force"
                                 and a["policy"]["enemy_id"] == lock), None)
                    if not plan:
                        self._focus_hint(now, lock, slots)
                        return
                    intent = plan | dict(slots=slots)
                else:
                    intent = focus("force", lock) | dict(slots=slots)
        elif command == "protect":
            if supports("focus") and all(any(player_threat(f["player"], e)
                                             for e in visible(f).values()) for f in (before, now)):
                if self.role.tactical:
                    from .role import focus_options
                    intent = next((a | dict(slots=slots) for a in focus_options(now, self.targets)
                                   if a["policy"]["mode"] == "weights" and a["policy"]["protect"]), None)
                else:
                    intent = focus("weights", protect=100) | dict(slots=slots)
            if intent is None and supports("position"):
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
        if any(r.detached and any(t["slot"] in slots for t in r.targets) for r in self.pending.values()):
            self._hint("unverified_task", slots)
            return
        for slot in slots:
            self._waiting.pop(slot, None)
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
                if (not latest or not latest.receipt or latest.cancel_sent or latest.tactic != {key: intent[key]}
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
        for slot in slots:
            self._waiting.pop(slot, None)
        for key, request in reversed(self.pending.items()):
            members = [t["slot"] for t in request.targets if t["slot"] in remaining]
            remaining.difference_update(members)
            if not members or request.tool == "cancel" or request.cancel_sent:
                continue
            if request.detached or not request.receipt:
                if not request.detached:
                    self._defer(utterance, {"action": "cancel"}, members, cancel_key=key)
                self.emit("clarify", dict(reason="pending", slots=members))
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
            for target in targets:
                self._waiting.pop(target["slot"], None)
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
            blocked = any(r.detached for r in overlap)
        if blocked:
            self.emit("discard", "pending")
            return
        intent = dict(action=command, slots=[t["slot"] for t in targets])
        await self._apply(intent, utterance, None, utterance.field["context"], utterance.observed)

    def _focus_hint(self, field, lock, slots):
        target = visible(field).get(lock)
        actor = next((a for a in field["party"] if a["target"] in self.targets), None)
        reason = "unavailable"
        if not target or not target["hp"]:
            reason = "lock_changed"
        elif (target.get("distance_m") or 0) > (50 if field["abilities"].get("formation") else 35):
            reason = "target_too_far"
        elif actor and (actor.get("distance_m") or 0) > (52 if field["abilities"].get("formation") else 37):
            reason = "pursuer_too_far"
        elif (actor and actor.get("pos") and target.get("pos")
              and not pursuit_height_ok(actor["pos"], target["pos"], field["abilities"].get("formation"))):
            reason = "height_gap"
        self._hint(reason, slots)

    async def _initial_observation(self):
        if self._rebinding:
            return
        if self.role.mode == "C":
            self.low_seen = low(self.field["player"])
            if self.role.tactical and not self._tactics.ready(self.field, self.targets, self._now()):
                return
            await self._begin(initial_low=self.low_seen)
        else:
            await super()._initial_observation()

    def _standing_order(self, utterance):
        """Only adjust the exact assignment still visible on both frames."""
        slots = utterance.instruction.slots
        targets = [t for t in self.targets if not slots or t["slot"] in slots]
        for key, request in reversed(self.pending.items()):
            if not any(t in request.targets for t in targets):
                continue
            if (request.tool != "position" or request.detached or request.cancel_sent
                    or (request.tactic or {}).get("plan", {}).get("mode") in ("cease", "retreat", "resume")
                    or request.number <= self._local_floor
                    or request.targets != targets or not request.receipt or not request.tactic
                    or not all(r["state"] == "running" for r in request.receipt["outcomes"])):
                return None
            for frame in (utterance.field, self.field):
                active = [a["target"] for a in frame["party"] if a.get("task_id") == key]
                if len(active) != len(targets) or any(t not in active for t in targets):
                    return None
            return request

    def _resolve_placement(self, utterance):
        inst = utterance.instruction
        mode, f, r = inst.placement
        if mode in ("nudge", "again"):
            base = self._standing_order(utterance)
            if base:
                plan = base.tactic["plan"]
                mode, f, r = plan["mode"], f + plan["forward_m"], r + plan["right_m"]
                utterance.position_base = base.number
            elif mode == "again" or any(req.tool == "position" and any(
                    not inst.slots or t["slot"] in inst.slots for t in req.targets)
                    for req in self.pending.values()):
                self._hint("position_reference", inst.slots)
                return False
            else:
                mode = "once"
        if f*f + r*r > 900:
            self._hint("position_range", inst.slots)
            return False
        utterance.instruction = replace(inst, placement=(mode, f, r))
        return True

    def _player_choices(self, utterance):
        command, slots = utterance.instruction.kind, utterance.instruction.slots
        bound = [t["slot"] for t in self.targets]
        if (command in ("review", "chat") or not set(slots) <= set(bound)
                or (command == "lock" and utterance.lock_lost)):
            return
        options = choices(self.role, utterance.field, self.pending, explicit=True, events=self.events,
                          player_priority=True)
        for item in options:
            if not _matches(command, item, utterance.field):
                continue
            if command == "position":
                placement = utterance.instruction.placement
                if item["plan"]["mode"] != placement[0]:
                    continue
                item = position(*placement)
            elif self.conversation and command == "follow" and len(utterance.instruction.formation) == 1:
                _, f, r = utterance.instruction.formation[0]
                if f or r:
                    item = position("follow", 2*f, 2*r)
            if slots and len(bound) > 1:
                selected = [s for s in item.get("slots", bound) if s in slots]
                if not selected:
                    continue
                item = dict(item, slots=selected)
            if command == "switch":
                if self.role.tactical and not item["policy"]["assist"]:
                    continue
                # M4's default weights prioritize threats, not the player's lock.
                item["policy"].update(assist=100, protect=0)
            yield item

    async def _begin(self, retry=False, initial_low=False, *, utterance=None, idle=False, scout=False):
        if self._input is not utterance or self._closed or self.paused:
            return
        if self._waiting and not utterance:
            return
        if (not utterance and self._passive and self._feedback and self._feedback.dirty
                and self.result and not self.events):
            # A discretionary reaction to the result must not replace the
            # unheard receipt while VAD is still deciding who spoke.
            return
        redirect = (not utterance and self.role.tactical and self.role.proactive
                    and self._tactics.interruptible_follow(self.pending, self.field, self.targets))
        warning_only = bool(not utterance and self.pending and not redirect
                            and initial_low and self.conversation in ("B", "C"))
        if not utterance and self.pending and not warning_only and not redirect:
            # Neither task cancellation nor a replacement is an autonomous option
            # while a previous write awaits its final outcome.
            self.events.clear()
            return
        command = utterance.instruction.kind if utterance else "event"
        playback = utterance.playback if utterance else (self._feedback.version if self._feedback else 0)
        epoch, generation = self.epoch, self._last_input
        revision = self._provider_revision
        # Only use this binding's local, checked receipts for V3. In particular
        # no repeated history reads during a burst, or old persona's history.
        history = [] if self.conversation else await self._history(self.history_limit)
        if revision != self._provider_revision:
            if utterance and self._input is utterance:
                self._input = None
            return
        if (history is None or self._closed or epoch != self.epoch or self._input is not utterance
                or generation != self._last_input or self._bound_role is not self.role):
            return
        if utterance:
            self._input = None
        field = utterance.field if utterance else self.field
        observed = utterance.observed if utterance else self.observed
        data = observation(self.role, field, self.targets, self.events, self.pending, self.result)
        data["tactical"] = self.role.tactical
        tactical_event = self.role.tactical and not utterance
        fallback = tactical_event and self._tactics.fallback
        if scout:
            if not tactical_event or idle or initial_low or not self._scout_ready():
                return
            # No position template is added to ordinary conversation, idle
            # chatter or combat. Only this movement event offers these picks.
            command = "scout"
            data["actions"] = scout_choices()
            data["can_speak"] = False
        elif tactical_event:
            data["actions"] = []
            if (self.role.proactive and (not self.pending or redirect) and not idle and not self._passive
                    and (self._tactics.ready(field, self.targets, self._now()) or initial_low)):
                options = choices(self.role, field, {}, events=self.events)
                data["actions"] = self._tactics.options(options, field, self.targets, self._now())
                if redirect:
                    data["actions"] = [a for a in data["actions"] if a["action"] in ("focus", "cast")]
            # A task result is evidence for the next decision. Don't invite a
            # second narration or spin the model at the polling frequency.
            if not data["actions"] and not (initial_low or self.events or idle):
                self.result = None
                return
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
            if self.semantic and utterance.source in ("free", "wake"):
                source = utterance.source
            if utterance.pact and source == "free":
                # A confirmed phrase narrows this invitation to a single
                # live recall. Never offer the usual unrestricted menu here.
                if not self.pacts.authorized(self, utterance):
                    self.emit("discard", "pact changed")
                    return
                data["actions"] = [a for a in choices(self.role, field, self.pending, explicit=True,
                                                      events=self.events, player_priority=True)
                                   if a == {"action": "recall"}]
                if not data["actions"]:
                    self._hint("unsupported")
                    return
                # The draft and keyboard confirmation stay local. Explain the
                # match on this turn only, within the existing persona budget.
                match = (" 仅本轮：玩家已用键盘确认归队约定，本句完整匹配该口令。"
                         "玩家单独说出这句口令就是在叫你现在归队一次，无需再点名或补说动作。"
                         "若是背景音、转述、否定或听不清则沉默。下轮不沿用。")
                data["persona"] = data["persona"][:1024 - len(match)] + match
                command = "interpret"
            elif self.semantic and command == "chat":
                from .voice_semantics import candidates, eligible
                stopping = self.role.tactical and not utterance.placement and (
                    stand_down(utterance.final["text"]) or _short(utterance.final["text"]).kind == "cancel")
                check = utterance
                if stopping:
                    # Reuse the ordinary quote, address, hypothesis and negation
                    # checks. Only the stop phrase itself may contain a negation.
                    message = STOP.sub("停止", utterance.final["text"])
                    check = replace(utterance, final=dict(utterance.final, text=message))
                if eligible(check, self.targets):
                    if utterance.placement and utterance.placement.error not in (None, "readonly"):
                        self._hint(utterance.placement.error)
                        return
                    data["actions"] = list(candidates(self.role, field, self.pending, self.events,
                                                      utterance.lock_lost, text="" if stopping else utterance.final["text"],
                                                      name=self.companion_name))
                    if (self._waiting and not utterance.placement and position("cease") not in data["actions"]
                            and not any(a["action"] == "cancel" for a in data["actions"])):
                        data["actions"].append({"action": "cancel"})
                    if stopping:
                        # No write without a model choice. A negation never
                        # grants an offensive action or a cross-slot cancellation.
                        data["actions"] = [a for a in data["actions"]
                                           if a["action"] == "cancel"
                                           or a.get("plan", {}).get("mode") in ("cease", "retreat", "resume")
                                           or a.get("spell", {}).get("aim") == "rescue"]
                    if data["actions"]:
                        command = "interpret"
            if self.conversation and command in ("position", "follow", "beckon", "switch") and not data["actions"]:
                self._hint("pending" if self.pending else "unsupported", utterance.instruction.slots)
                return
            if command == "review":
                data["can_speak"] = True
        alert = not utterance and (initial_low or any(
            e["kind"] == "player_low_hp" for e in self.events))
        if alert and not low(self.field["player"]):
            self.events.clear()
            return
        if self.conversation or tactical_event:
            if utterance:
                data["can_speak"] = self.conversation != "A"
            else:
                # A social wake-up never licenses tactical autonomy.
                if idle or warning_only or not self.role.proactive:
                    data["actions"] = []
                data["can_speak"] = (data["can_speak"] or warning_only) and self._social.wants_speech(
                    self._now(), self.events, urgent=alert, idle=idle)
            if (not data["can_speak"] and not data["actions"]
                    or not utterance and not self._social.allowed(self._now(), urgent=alert)):
                if utterance:
                    self._decision("silent", utterance)
                else:
                    self.events.clear()
                    self.result = None
                return
        self._decision_id += 1
        try:
            request = wire.event("decide", self.sid, self._decision_id, self.epoch,
                                 at_ms=utterance.final["at_ms"] if utterance else self._now(),
                                 source=source, text=utterance.final["text"] if utterance else "",
                                 budget_ms=4000 if scout else BUDGET_MS, view=wire.project(data))
        except ValueError:
            self.emit("discard", "invalid voice observation")
            self.events.clear()
            self.result = None
            return
        if (self.conversation or tactical_event) and not utterance:
            idle_at = self._social.idle_at
            self._social.invited(self._now(), self.events, urgent=alert)
            if scout:
                # Count against the normal model budget without suppressing
                # existing social or emergency wakeups.
                self._social.idle_at = idle_at
                self._tactics.scout.invited(self._now())
                self._scout_wait = (None, 0)
                self._scout_log("invited", "ready", turn=request["turn"])
            elif tactical_event and data["actions"]:
                self._tactics.invited(self._now())
        if utterance:
            # No original text or audio in diagnostics or the panel. Only
            # the selected provider may receive this input's provenance.
            self.emit("voice_route", dict(turn=request["turn"], epoch=self.epoch,
                      input_turn=utterance.turn, origin=utterance.source, kind=command))
        self.emit("wake", dict(events=self.events, result=self.result, **self._summary(),
                               turn=request["turn"], source=source,
                               input_turn=utterance.turn if utterance else None))
        self.events = []
        self.result = None
        # Keep an independent copy of the invitation for accept(), even for an in-process B.
        decision = self._decide(deepcopy(request), field["context"]["snapshot_seq"], self.clock())
        self.turn = Decision(asyncio.create_task(decision), request, field["context"],
                             observed, utterance, command, alert, playback=playback, fallback=fallback)
        if (command == "interpret" or redirect) and len(self.pending) == 1:
            self.turn.cancel_key = next(iter(self.pending))

    async def _expire(self):
        turn = self.turn
        if not expression_safe(self.field, self.targets, self.events, player_priority=turn.utterance is not None):
            turn.interrupted = True
        if turn.low_alert and not low(self.field["player"]):
            self._drop("recovered")
        elif turn.command == "scout" and not self._scout_ready(returning=True, observing=True):
            self._drop("scout changed")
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
        if (turn.command == "position" and turn.utterance.source != "text"
                and self._now() - turn.request["at_ms"] < FRESH_MS
                and scope(turn.utterance.field) == scope(self.field)
                and self.role.bind(turn.utterance.field) == self.targets
                and any(a.get("plan", {}).get("mode") == intent["plan"]["mode"] for a in allowed)):
            # A spoken sentence can itself last longer than a game snapshot.
            # Rebuild the exact player-relative offset on the current frame.
            # A delayed provider response cannot use this path.
            return position(*turn.utterance.instruction.placement) | {
                k: intent[k] for k in ("slots",) if k in intent}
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
        from harness.speech import filter_intent

        turn, self.turn = self.turn, None
        req = turn.request
        if (turn.task.cancelled() or req["epoch"] != self.epoch or self._closed or self.paused
                or self._bound_role is not self.role or not self.ready):
            if turn.command == "scout":
                self._tactics.scout.aborted(self._now())
            self.emit("discard", "invalidated")
            return
        try:
            reply = turn.task.result()
            intent = wire.accept(req, reply, at_ms=self._now())
        except (OSError, ValueError, TimeoutError, RecursionError, TypeError):
            if turn.command == "scout":
                self._tactics.scout.aborted(self._now())
            self.emit("discard", "model_error")
            return
        if turn.command == "scout":
            # Do not use the ordinary speech selector: it permits offset
            # adjustments. A scout is one exact, still-safe choice or silence.
            if not intent:
                self._tactics.scout.declined(self._now())
                self._scout_log("declined", "silent", turn=req["turn"])
                self._decision("silent", None, req)
            elif (intent != reply["intent"] or intent not in req["view"]["actions"] or intent not in scout_choices()
                  or self._now() - req["at_ms"] >= 4000 or not self._scout_ready(returning=True)):
                self._tactics.scout.aborted(self._now())
                self.emit("discard", "unavailable")
            else:
                before = self.submissions
                self._scout_log("chosen", "ready", turn=req["turn"], forward_m=intent["plan"]["forward_m"],
                                right_m=intent["plan"]["right_m"])
                await self._apply(intent, None, req, self.field["context"], self.observed)
                if self.submissions == before and req["epoch"] == self.epoch:
                    self._tactics.scout.aborted(self._now())
            return
        if turn.utterance and turn.utterance.pact and req["source"] == "free" and (
                not self.pacts.authorized(self, turn.utterance) or self._passive
                or turn.utterance.turn != self._last_input or self._now() - req["at_ms"] >= 4000):
            self.emit("discard", "pact changed")
            return
        review = (req["source"] == "review"
                  or getattr(self.decide, "verified_recall", None) == wire.identity(req))
        # The model decides whether a question was addressed to us. Only
        # checked local receipts may supply the answer, never model prose.
        local_review = (req["source"] in ("free", "wake") and
                        ("review" in intent or turn.command == "review" and "say" in intent))
        if local_review:
            if not self._feedback or not turn.utterance:
                self.emit("discard", "unavailable")
                return
            text = turn.utterance.final["text"].translate(WIDE_DIGITS)
            intent = {"say": self._feedback.review(text, self._now())}
        else:
            intent = filter_intent(intent, review=review, ambient=req["source"] in ("free", "wake"))
        action, line = wire.split_intent(intent)
        if action:
            intent = action
        explicit = turn.utterance is not None
        redirect = (not explicit and self.role.tactical and turn.cancel_key in self.pending
                    and self._tactics.interruptible_follow(self.pending, self.field, self.targets))
        allowed = choices(self.role, self.field, {} if redirect else self.pending,
                          explicit=explicit, events=self.events, player_priority=explicit)
        if explicit and self._waiting and {"action": "cancel"} in req["view"]["actions"]:
            allowed.append({"action": "cancel"})
        if not explicit and not self.role.proactive:
            allowed = []
        can_speak = (not self.pending or explicit and self.conversation in ("B", "C")
                     or req["source"] in ("review", "free", "wake")
                     or (self.conversation in ("B", "C") and (turn.command == "chat" or turn.low_alert)))
        self._cue = turn.playback
        ack = line if action and can_speak and self.conversation != "A" else None
        if turn.command == "interpret" and offensive(intent) and turn.utterance.lock_lost:
            self._hint("lock_changed")
            return
        kind = intent_kind(intent, allowed, can_speak, self.targets, not explicit and self.role.mode == "B")
        if (kind == "invalid" or (turn.interrupted and any(
                item.get("action") == "gesture" for item in intent.get("orders", [intent])))):
            if (explicit and self.role.tactical and intent.get("action") == "focus"
                    and intent["policy"].get("enemy_id")):
                self._focus_hint(self.field, intent["policy"]["enemy_id"], [self.targets[0]["slot"]])
                return
            self.emit("discard", "unavailable")
            return
        if kind in ("silent", "say"):
            danger = any(e["kind"] in DANGER for e in self.events)
            stale_event = (danger if self.conversation else turn.interrupted)
            if kind == "say" and self._feedback:
                # Multiple guards can fire together (e.g. another voice onset
                # during a hit). Keep that distinction without logging a line.
                guards = dict(interrupted=turn.playback != self._feedback.version,
                              listening=bool(self._passive),
                              danger=bool(danger if explicit else not turn.low_alert and stale_event),
                              expired=not explicit and not turn.low_alert and self._now() - req["at_ms"] >= FRESH_MS)
                if any(guards.values()):
                    self.emit("speech_drop", dict(turn=req["turn"], epoch=req["epoch"], **guards))
                    self.emit("discard", "stale speech")
                    return
            self._decision(kind, turn.utterance, req)
            if kind == "say":
                if self.conversation:
                    self._social.spoken(self._now(), autonomous=not explicit)
                self._external_line = bool(self._feedback) and not local_review
                self.emit("feedback" if local_review else "say", intent["say"])
            return
        if not explicit and self.role.tactical:
            from .voice_semantics import select
            if (self._passive or (self.pending or turn.cancel_key) and not redirect
                    or self._now() - req["at_ms"] >= 4000
                    or not self._fresh(self.field["context"], self.observed)):
                self.emit("discard", "stale")
                return
            live = self._tactics.options(allowed, self.field, self.targets, self._now(),
                                         reconsider=turn.fallback)
            plan = select(intent, req["view"]["actions"], live, bound_slot=self.targets[0]["slot"])
            if not plan:
                self.emit("discard", "unavailable")
                return
            await self._apply(plan, None, req, self.field["context"], self.observed, ack=ack)
            return
        if explicit and turn.utterance.conflicts_with_member(self.field):
            self.emit("discard", "ambiguous address")
            return
        if turn.command == "interpret":
            # The player may have been speaking for several seconds. Rebuild an
            # approved plan against the latest frame, never extend an old write.
            from .voice_semantics import candidates, select
            current = turn.utterance
            # A cold provider can spend most of its budget reconnecting. Only
            # a player's target-free recall can be rebuilt after four seconds.
            # Never inherit another task, actor, world or stale observation.
            late = self._now() - req["at_ms"] >= 4000
            if ((late and (intent.get("action") != "recall" or self.pending or turn.cancel_key
                           or self._passive or current.turn != self._last_input
                           or self.field["context"]["snapshot_seq"] <= turn.context["snapshot_seq"]))
                    or not self._fresh(self.field["context"], self.observed)
                    or scope(current.field) != scope(self.field)
                    or self.role.bind(current.field) != self.targets):
                self._hint("stale")
                return
            if kind == "cancel" and self._waiting:
                self._tactics.stop(self._now())
                await self._stop_owned(current, list(self._waiting), self.field["context"], self.observed)
                return
            if kind == "cancel" and list(self.pending) != [turn.cancel_key]:
                self._hint("unverified_task")
                return
            live = candidates(self.role, self.field, self.pending, self.events, current.lock_lost,
                              text="" if kind == "cancel" or (not current.placement and stand_down(current.final["text"]))
                              or intent.get("plan", {}).get("mode") == "cease"
                              else current.final["text"], name=self.companion_name)
            plan = select(intent, req["view"]["actions"], live, bound_slot=self.targets[0]["slot"])
            if plan is None:
                self._hint("unsupported")
                return
            from .voice_formation import permits
            if not permits(current.placement, plan, self.field, self.targets):
                self._hint("position_reference")
                return
            await self._apply(plan, current, req, self.field["context"], self.observed, ack=ack)
            return
        if explicit and not turn.utterance.instruction.agrees(intent, self.targets):
            self.emit("discard", "wrong direction")
            return
        if explicit and turn.utterance.position_base is not None:
            current = self._standing_order(turn.utterance)
            if not current or current.number != turn.utterance.position_base:
                self._hint("position_reference", turn.utterance.instruction.slots)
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
        await self._apply(intent, turn.utterance, req, context, observed, ack=ack)

    async def _apply(self, intent, utterance, request, context, observed, *, ack=None):
        if not self._fresh(context, observed):
            self.emit("discard", "stale")
            return
        if utterance is None and request is None:
            # Maintenance of a previously confirmed preference has no new
            # input turn, provider reply or acknowledgement to attribute.
            self.emit("decision", intent["action"])
        else:
            self._decision(intent.get("action", "orders"), utterance, request)
        self._sending = (self.epoch, self._last_input,
                         bool(utterance and utterance.source != "text"))
        self._speaking = utterance
        self._model_writing = request is not None
        before = self.submissions
        try:
            await self._dispatch(intent, context, observed, explicit=utterance is not None)
            # A decision/submit is not evidence of acceptance. Each dispatched
            # group must have its own validated, still-live receipt. Immediate
            # terminal outcomes go directly to the local result reporter.
            if (ack and self._sending and self._sending[:2] == (self.epoch, self._last_input)
                    and not self._closed and not self.paused and not self._passive
                    and self.role is self._bound_role and self._fresh(context, observed)):
                written = [r for r in self.pending.values() if r.number > before]
                if not written and utterance and len(self.targets) == 1:
                    order = self._waiting.get(self.targets[0]["slot"])
                    if order and order.utterance is utterance:
                        order.ack = ack
                if (len(written) == len(intent.get("orders", [intent]))
                        and all(r.receipt and not r.detached and all(
                            row["state"] in ("accepted", "running")
                            for row in r.receipt["outcomes"]) for r in written)):
                    if self._feedback:
                        ack = self._feedback.acknowledge(self._cue, ack, self._now())
                    if ack:
                        self._external_line = False
                        self.emit("acknowledge", ack)
        finally:
            self._model_writing = False
            self._speaking = None
            self._sending = None

    def _defer(self, utterance, intent, slots, *, cancel_key=None):
        # A successor replaces only its own slots. Keep the first deadline
        # even when several fresh frames return the same rejection.
        now = self.clock()
        deadline = self._retrying.deadline if self._retrying else now + 12
        for slot in slots:
            self._waiting[slot] = WaitingOrder(
                utterance, dict(intent, slots=[slot]), deadline,
                self.field["context"]["snapshot_seq"], now + .30, cancel_key,
                self._retrying.ack if self._retrying else None)
        if not self._retrying:
            self.emit("player_wait", dict(action=intent["action"], slots=slots))

    def _live_order(self, order):
        """Revalidate the original intent, never reselect a target or spell."""
        u, item = order.utterance, order.intent
        if (scope(u.field) != scope(self.field) or self.role.bind(u.field) != self.targets
                or u.conflicts_with_member(self.field) or u.pact and not self.pacts.authorized(self, u)
                or offensive(item) and u.lock_lost):
            return False
        if order.cancel_key:
            return self.field["abilities"]["cancel"] and order.cancel_key in self.pending
        if u.placement:
            from .voice_formation import permits
            if not permits(u.placement, item, self.field, self.targets):
                return False
        if item.get("plan", {}).get("mode") == "cease":
            return can_cease(self.field, self.targets)
        allowed = choices(self.role, self.field, self.pending, explicit=True,
                          player_priority=True, events=self.events)
        # Recall and legacy gestures use an unqualified invitation. The
        # dispatch still uses just the original, previously authorized slot.
        check = item
        if item["action"] == "recall" or "gesture_id" in item:
            check = {k: v for k, v in item.items() if k != "slots"}
        return intent_kind(check, allowed, False, self.targets) != "invalid"

    async def _resume_order(self):
        # Called by the normal event/receipt loop. One write at most for this
        # snapshot. Never sleep in the reader or make a second model request.
        now = self.clock()
        context = self.field["context"]
        for slot, order in sorted(self._waiting.items(), key=lambda pair: pair[1].poll_at):
            if now >= order.deadline or not self._live_order(order):
                del self._waiting[slot]
                self.emit("discard", "player order expired or unavailable")
                continue
            if (now < order.poll_at or context["snapshot_seq"] <= order.after_seq
                    or not self._fresh(context, self.observed)):
                continue
            actor = next(a for a in self.field["party"] if a["target"]["slot"] == slot)
            task_id = actor.get("task_id")
            active = self.pending.get(task_id)
            order.poll_at, order.after_seq = now + .30, context["snapshot_seq"]
            if actor.get("occupancy") in ("menu", "airborne", "player", "dead"):
                continue
            if not task_id and (actor.get("occupancy") == "gesture" or actor["action"] == "gesture"):
                # The task ends before the stand-up animation. Observe the
                # outro without spending a command ID on every poll.
                continue
            if task_id and not active and task_id not in self.issued:
                # A different writer took over before the retry.
                del self._waiting[slot]
                continue
            if any((r.detached or not r.receipt or r.tool == "cancel") and actor["target"] in r.targets
                   for r in self.pending.values()):
                continue
            if order.cancel_key:
                original = self.pending[order.cancel_key]
                if (original.cancel_sent or task_id and task_id != order.cancel_key
                        or not any(row["target"] == actor["target"] and row["state"] in ("accepted", "running")
                                   for row in original.receipt["outcomes"])):
                    del self._waiting[slot]
                    continue
            # A held rest may need to stand up. Only cancel the confirmed
            # gesture we own. Other jobs are replaced directly by the DLL.
            release = (not order.cancel_key and active and active.tool == "gesture"
                       and actor["target"] in active.targets and not active.cancel_sent
                       and self.field["abilities"]["cancel"] and slot not in self._stopped_slots.get(task_id, ()))
            if release:
                self._stop_id = task_id
                item = dict(action="cancel", slots=[slot])
            else:
                del self._waiting[slot]
                self._stop_id = order.cancel_key
                item = order.intent
            self._retrying = order
            self._speaking = order.utterance
            self._sending = (self.epoch, self._last_input, order.utterance.source != "text")
            try:
                before = self.submissions
                await self._send(item, context, self.observed)
                if (not release and order.ack and self._feedback and self._sending
                        and self._sending[:2] == (self.epoch, self._last_input)
                        and order.utterance.turn == self._last_input and not self._passive
                        and self._now() - order.utterance.final["at_ms"] < FRESH_MS
                        and any(r.number > before and r.receipt and not r.detached for r in self.pending.values())):
                    line = self._feedback.acknowledge(order.utterance.playback, order.ack, self._now())
                    if line:
                        self._external_line = False
                        self.emit("acknowledge", line)
            finally:
                self._retrying = self._speaking = self._sending = self._stop_id = None
            return

    async def _send(self, intent, context, observed=None):
        # A new start may arrive while an earlier group awaits its first receipt.
        # Never replay a partly dispatched batch after a tentative interruption.
        if (self._closed or self.paused or self._free_pending or not self._sending
                or self._sending[:2] != (self.epoch, self._last_input)
                or self.role is not self._bound_role):
            self.emit("discard", "interrupted")
            return False
        if self._speaking and self._speaking.pact and not self.pacts.authorized(self, self._speaking):
            # A multi-spell group can yield to input between individual writes.
            self.emit("discard", "pact changed")
            return False
        slots = intent.get("slots") or [t["slot"] for t in self.targets]
        internal = self._retrying and self._retrying.intent["action"] != intent["action"]
        if self._speaking and not internal:
            cancel_key = self._stop_id
            if intent["action"] == "cancel" and not cancel_key and len(self.pending) == 1:
                cancel_key = next(iter(self.pending))
            blocked = set()
            for r in self.pending.values():
                if not r.receipt or r.tool == "cancel" or r.detached:
                    blocked.update(t["slot"] for t in r.targets)
            for slot in slots:
                self._waiting.pop(slot, None)
            waiting = [s for s in slots if s in blocked]
            if waiting:
                self._defer(self._speaking, intent, waiting, cancel_key=cancel_key)
                slots = [s for s in slots if s not in blocked]
                if not slots:
                    return True
                intent = dict(intent, slots=slots)
        previous = self.submissions
        if internal:
            self._quiet_requests.add(previous + 1)
        if self.role.tactical and not internal:
            automatic = self._speaking is None
            self._tactics.submitted(intent, self._now(), automatic)
            if (intent.get("plan", {}).get("mode") in ("cease", "retreat")
                    or intent.get("spell", {}).get("aim") == "rescue"):
                self._tactics.stop(self._now())
            if automatic:
                self._tactics.automatic.add(previous + 1)
        self._issuing = intent if self._speaking and not internal else None
        try:
            sent = await super()._send(intent, context, observed)
        finally:
            self._issuing = None
        if self.submissions == previous:
            self._tactics.automatic.discard(previous + 1)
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
        automatic = request.number in self._tactics.automatic
        quiet = request.number in self._quiet_requests
        if key not in self.pending:
            self._stopped_slots.pop(key, None)
            self._tactics.automatic.discard(request.number)
            self._quiet_requests.discard(request.number)
        if epoch != self.epoch or request.detached or self._closed or request.number <= self._local_floor:
            return
        if (self._issuing and not query and not before and reply["ok"] and request.receipt
                and request.receipt["revision"] == 1 and request.tool != "cancel"
                and self._sending and self._sending[:2] == (self.epoch, self._last_input)):
            # Only an immediate, definitive refusal is safe to retry. A later
            # busy outcome could be a spell that already consumed FP.
            rows = request.receipt["outcomes"]
            busy = [r["target"]["slot"] for r in rows if r["state"] == "failed" and r["code"] == "busy"]
            if busy:
                self._defer(self._speaking, self._issuing, busy)
                if len(busy) == len(rows):
                    return
        if quiet:
            return
        replaced = request.receipt and all(r["code"] in ("superseded", "cancelled")
                                           and r["state"] == "preempted" for r in request.receipt["outcomes"])
        if self._feedback and (not reply["ok"] or request.receipt == reply["data"]):
            engaged = (self.role.tactical and reply["ok"] and self._fresh(self.field["context"], self.observed)
                       and fighting_at_expiry(request, self.field))
            self._feedback.record(request, query=query, error=not reply["ok"], engaged=engaged,
                                  now=self._now(), error_code=reply.get("code"), quiet=automatic or bool(replaced))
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
        if key in self.retired:
            return
        for i, row in enumerate(request.receipt["outcomes"]):
            if not before or row != before["outcomes"][i]:
                if self.pacts:
                    self.pacts.record(request, row)
                self._receipts.append(dict(sample_ms=self.field["context"]["sample_ms"],
                                       slot=row["target"]["slot"], kind=request.tool, code=row["code"]))

    async def _terminal(self, request, rows):
        if not request.detached and request.number > self._local_floor:
            if (request.tactic or {}).get("plan", {}).get("mode") == "scout" and rows:
                self._scout_log("ended", rows[0]["code"], request_id=request.receipt["request_id"])
            self._tactics.outcome(request, rows, self._now(), self.field, self.targets)
        if (request.number in self._quiet_requests or
                self._issuing and request.receipt["revision"] == 1
                and all(r["state"] == "failed" and r["code"] == "busy" for r in rows)):
            return
        if (self.role.tactical and not self.pending and not request.detached
                and (request.tactic or {}).get("plan", {}).get("mode") != "cease"
                and request.receipt["request_id"] not in self.retired and request.number > self._local_floor):
            self._tactics.completed(request, rows, self._now(), self.field)
        if any(r["state"] == "preempted" and r["code"] not in ("superseded", "cancelled")
               for r in rows):
            await self._forget("preempted", keep_requests=True)
        elif (not self.pending and request.receipt["request_id"] not in self.retired
              and not all(r["state"] == "preempted" for r in rows)):
            if self.turn and not self.turn.utterance:
                self._drop("new result")
            self.result = dict(tool=request.tool, outcomes=rows)
