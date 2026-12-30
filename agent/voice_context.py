"""Local, bounded references for VoiceHost. No game connection or model access."""
import asyncio
from collections import deque
from dataclasses import dataclass
import re

import voice_contract as wire
from voice.context import Context, rank

from .role import visible
from .voice_host import ADDRESS, CHAT, LOCAL, NUMBERS, WIDE_DIGITS, Instruction, _short


MAX_AGE = 15000
ANSWER_MS = 5000
MAX_WAIT = .20
_UNSAFE = re.compile(r"[?？“”‘’「」『』\"'《》]|不|不要|别|没|如果|要是|假如|假设|比如|刚才说|喊|说|吗|呢|是否|能否|禁止")
_REFER = re.compile(r"^(?:去)?(?:打|攻击|集火|追)(?:他|它|那(?:一)?个|刚才(?:的)?那个)$")
_OBJECT = re.compile(r"^(?:去)?(?:打|攻击|集火|追)(?:这个|那个|那名|那只|那位)?(?:骑士|法师|士兵|弓箭手|敌人|怪物|怪|首领|精英|守卫|龙)$")
_LOCK = re.compile(r"^(?:对,?)?(?:就|就是|是)?(?:打|攻击|集火)?(?:我)?(?:现在|当前)?锁定的(?:这个|那个|目标|敌人)?$")
_STOP = re.compile(r"^(?:先)?(?:别|不要)(?:再)?(?:追|打|管|攻击)(?:他|它|那个|刚才那个)(?:了)?$")
_REDIRECT = re.compile(r"^(?:还是|改成|换成)(?:让|叫)?(.+?)(?:去|去吧|上)$")
_HEARD = re.compile(r"^(?:乃我|耐我|哪我|奶我|奶一下|奈我)$")
_NAME = re.compile(r"[A-Za-z0-9\u3400-\u9fff·]{2,16}")


def _normalize(text):
    return re.sub(r"\s", "", text).rstrip("。!！").replace("，", ",").translate(WIDE_DIGITS)


def _address(text):
    match = ADDRESS.match(text)
    if not match:
        return None, text
    number = match[1]
    slot = int(number) if number.isascii() else NUMBERS.index(number) + 1
    return slot, text[match.end():].removeprefix("位").removeprefix(",")


def valid_candidates(text, rows):
    return (type(rows) is tuple and len(rows) <= 5
            and all(type(row) is tuple and len(row) == 2 and wire.printable(row[0], 512)
                    and (row[1] is None or (type(row[1]) in (float, int) and 0 <= row[1] <= 1))
                    for row in rows) and (not rows or rows[0][0] == text))


async def advice(rows, lexicon, targets):
    """The only possible result for rejected speech is a local clarification."""
    async with asyncio.timeout(MAX_WAIT):
        result = await asyncio.to_thread(rank, rows, lexicon)
    if result.reason == "ambiguous_name":
        return "ambiguous_name", ()
    if any(_UNSAFE.search(text) for text, _ in rows):
        return "uncertain", ()
    if result.reason == "possible_heal":
        return "possible_heal", ()
    allowed = {target["slot"] for target in targets}
    for phrase, _ in result.candidates:
        slot, body = _address(_normalize(phrase))
        if slot in allowed:
            return "possible_slot", (slot,)
        if _HEARD.fullmatch(body):
            return "possible_heal", ()
    return "uncertain", ()


def _conflict(rows, order):
    """Only examine alternatives already in hand. No second pass on a clear command."""
    if len(rows) < 2:
        return False
    text, top = rows[0]
    for other, score in rows[1:]:
        if top is not None and score is not None and top - score > .100001:
            continue
        if _normalize(other) == _normalize(text):
            continue
        if (order.kind in LOCAL - {"clarify"} and _short(other) == order
                and (order.kind != "lock" or _normalize(text).endswith("它") == _normalize(other).endswith("它"))):
            continue
        return True
    return False


@dataclass(frozen=True)
class Mention:
    """A verified player action or a question. No raw transcript is retained."""
    at: int
    kind: str
    targets: tuple
    key: str | None = None
    enemy: str | None = None


@dataclass(frozen=True)
class Resolution:
    order: Instruction = CHAT
    reason: str | None = None
    ref: Mention | None = None
    name: str | None = None


def _party(field, name):
    return [a["target"]["slot"] for a in field["party"] if a.get("name") == name]


def _member(text, field, targets, lexicon):
    """Match complete, public names only. An ungranted namesake vetoes the guess."""
    for actor in field["party"]:
        name = actor.get("name")
        if (not name or not _NAME.fullmatch(name) or not text.startswith(name)
                or name in ("大家", "全队", "全体", "你们", "全部", "所有人")):
            continue
        tail = text[len(name):].removeprefix(",")
        order = _short(tail)
        if order.kind not in LOCAL - {"clarify"} or order.slots or order.everyone:
            continue
        matches = _party(field, name)
        if len(matches) != 1:
            return Resolution(reason="ambiguous_name")
        if actor["target"] not in targets:
            return Resolution(reason="not_granted")
        if lexicon and dict(lexicon.members).get(name, ()) != tuple(matches):
            return Resolution(reason="ambiguous_name")
        return Resolution(Instruction(order.kind, tuple(matches)), name=name)


def _parse(text, field, targets, last, lexicon):
    slot, body = _address(text)
    selected = (slot,) if slot else ()
    prior = last.targets[0][0] if last and len(last.targets) == 1 else None
    past = (prior,) if prior else ()
    if _STOP.fullmatch(body):
        if not last or last.kind != "lock" or not last.key or not (selected or past):
            return Resolution(reason="unverified_task")
        return Resolution(Instruction("stop_focus", selected or past), ref=last)
    if _UNSAFE.search(text):
        return Resolution()
    if slot and not body:
        return Resolution(Instruction("address", selected), "ask_action")
    if _HEARD.fullmatch(body):
        return Resolution(reason="possible_heal")
    if _OBJECT.fullmatch(body):
        # The game does not publish enemy names. Never assume an enemy type
        # from a lock or use the closest contact as a substitute.
        if not slot and len(targets) == 1:
            selected = (targets[0]["slot"],)
        return Resolution(Instruction("ask_target", selected), "identify_target")
    if _LOCK.fullmatch(body):
        if not last or last.kind != "ask_target" or not prior or (slot and slot != prior):
            return Resolution(reason="ambiguous")
        return Resolution(Instruction("lock", past), ref=last)
    if _REFER.fullmatch(body) or body == "刚才那个":
        if not prior or last.kind != "lock" or not last.enemy:
            return Resolution(reason="lost_reference")
        if body == "刚才那个":
            return Resolution(reason="ambiguous")
        if slot and slot != prior:
            return Resolution(reason="ambiguous")
        return Resolution(Instruction("lock", past), ref=last)
    if redirect := _REDIRECT.fullmatch(text):
        new, rest = _address(redirect[1])
        if rest or not new:
            return Resolution(reason="ambiguous")
        if last and last.kind == "ask_target":
            return Resolution(Instruction("ask_target", (new,)), "identify_target", ref=last)
        if not prior or last.kind not in ("lock", "protect") or not last.key:
            return Resolution(reason="lost_reference")
        return Resolution(Instruction("redirect", (new,)), ref=last)
    if body in ("去打这个", "去攻击这个", "去集火这个"):
        if not slot and len(targets) != 1:
            return Resolution(reason="ambiguous")
        return Resolution(Instruction("lock", selected or (targets[0]["slot"],)))
    if not slot and (m := re.fullmatch(r"(?:让|叫)?他,?(回来|归队|保护我|奶我|停下?)", text)):
        if prior and last.kind != "ask_target":
            command = _short(m[1]).kind
            return Resolution(Instruction("stop_focus" if command == "cancel" else command, past), ref=last)
        return Resolution(reason="lost_reference")
    return _member(text, field, targets, lexicon) or Resolution()


class Dialogue:
    """Per-session state. Async workers return suggestions and never write it."""
    def __init__(self):
        self.vocabulary = Context()
        self.recent = deque(maxlen=8)
        self.changed_lock = False
        self.address_turn = 0

    def clear(self):
        self.recent.clear()
        self.changed_lock = False
        self.address_turn = 0
        self.vocabulary.clear()

    def remember(self, at, kind, targets, key=None, enemy=None):
        bound = tuple((t["slot"], t["actor_id"]) for t in targets)
        self.recent.append(Mention(at, kind, bound, key, enemy))
        self.changed_lock = False

    @property
    def last(self):
        return self.recent[-1] if self.recent else None

    def observe(self, field, targets, at):
        while self.recent and at - self.recent[0].at >= MAX_AGE:
            self.recent.popleft()
        if self.last:
            enemy = self.last.enemy
            if enemy and (enemy != field["player"].get("enemy_id") or enemy not in visible(field)):
                self.changed_lock = True
        self.vocabulary.update(field, targets)

    def conflict(self, current):
        return _conflict(current.alternatives, current.instruction)

    def reserve_address(self, current, *, uncertain=False):
        """Prevent a bare follow-up expanding before (or after) resolution.

        Keep only a turn number when identity is in doubt. Unrelated background
        speech cannot set it and an untrusted address never selects an actor.
        """
        order = current.instruction
        if order.kind != "chat" and order.kind not in LOCAL:
            return
        if not order.slots:
            if order.kind in LOCAL - {"clarify"} and not uncertain:
                return
            rows = current.alternatives or ((current.final["text"], None),)
            for phrase, _ in rows:
                slot, body = _address(_normalize(phrase))
                if slot and (not body or _OBJECT.fullmatch(body) or _short(phrase).slots):
                    break
            else:
                return
        self.address_turn = current.turn
        if uncertain or order.kind in ("clarify", "chat"):
            self.recent.clear()

    def short_answer(self, current, targets, field, at):
        """An unfinished address may narrow one bare order, never emergency stop."""
        order = current.instruction
        last = self.last
        pending = last and last.kind in ("address", "ask_target")
        if pending:
            self.recent.clear()
        if order.slots or order.everyone or order.kind == "cancel":
            if current.turn >= self.address_turn:
                self.address_turn = 0
            return order, None
        if order.kind not in ("recall", "heal", "protect", "lock"):
            return order, None
        if not pending:
            return order, "lost_reference" if self.address_turn else None
        slot, actor = last.targets[0]
        if (at - last.at >= ANSWER_MS or {"slot": slot, "actor_id": actor} not in targets):
            return order, "lost_reference"
        if (order.kind == "lock" and last.enemy
                and (self.changed_lock or field["player"].get("enemy_id") != last.enemy)):
            return order, "lock_changed"
        self.address_turn = 0
        return Instruction(order.kind, (slot,)), None

    def needs_context(self, current):
        order = current.instruction
        if order.kind in LOCAL - {"clarify"}:
            return order.kind == "lock" and _normalize(current.final["text"]).endswith("它")
        return order.kind in ("chat", "clarify")

    async def resolve(self, current, targets, at):
        last = self.last
        if last and at - last.at >= MAX_AGE:
            last = None
        lexicon = self.vocabulary.current
        raw = current.final["text"]
        rows = current.alternatives or ((raw, None),)
        result = _parse(_normalize(raw), current.field, targets, last, lexicon)
        if len(rows) > 1 or result.reason == "possible_heal":
            async with asyncio.timeout(MAX_WAIT):
                ranked = await asyncio.to_thread(rank, rows, lexicon)
            if ranked.reason in ("possible_heal", "ambiguous_name", "uncertain"):
                return Resolution(reason=ranked.reason)
        return result


def owned_order(ref, slot, before, now, pending, stopped, at):
    """Prove the same actor, request and target at onset and at cancellation."""
    if not ref or ref.kind not in ("lock", "protect") or not ref.key or at - ref.at >= MAX_AGE:
        return False
    key = ref.key
    req = pending.get(key)
    if (not req or req.detached or not req.receipt or req.cancel_sent
            or slot in stopped.get(key, ()) or slot not in dict(ref.targets)):
        return False
    target = {"slot": slot, "actor_id": dict(ref.targets)[slot]}
    policy = (req.tactic or {}).get("policy", {})
    if ref.kind == "lock":
        if (req.tool != "focus" or not ref.enemy or policy.get("mode") != "force"
                or policy.get("enemy_id") != ref.enemy):
            return False
    elif not ((req.tool == "focus" and policy.get("mode") == "weights" and policy["protect"] == 100)
              or (req.tool == "position" and (req.tactic or {}).get("plan", {}).get("mode") == "follow")):
        return False
    codes = ("targeting", "tracking") if req.tool == "focus" else ("moving", "following")
    if (target not in req.targets
            or not any(row["target"] == target and row["state"] == "running"
                       and row["code"] in codes
                       for row in req.receipt["outcomes"])):
        return False
    for field in (before, now):
        actor = next((a for a in field["party"] if a["target"] == target), None)
        if not actor or actor["task_id"] != key:
            return False
        if ref.enemy and (actor.get("order_enemy_id") != ref.enemy
                          or not visible(field).get(ref.enemy, {}).get("hp", 0)):
            return False
    latest = next((k for k, r in reversed(pending.items()) if target in r.targets), None)
    return latest == key
