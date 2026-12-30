"""Local spoken replies. Only validated, current-binding receipts enter the report."""
from collections import defaultdict
from dataclasses import dataclass, field
import re


FRESH_MS = 1900
PROGRESS_MS = 400
HISTORY_MS = 120000
NUMBERS = "一二三四五六七八九十"
_NONE = "我还没有可核实的执行记录。"
_ACTIONS = {
    "move": "归队", "gesture": "动作", "cancel": "撤销", "focus": "选敌",
    "position": "站位", "cast": "施法", "set_rule": "规则",
}
_STATUS = {
    "animation_started": "正在做动作", "animation_finished": "动作已结束",
    "ending": "正在收势", "targeting": "正在选敌", "tracking": "正在追踪目标",
    "following": "正在跟随", "target_down": "的目标已倒下",
    "preparing": "正在准备施法", "casting": "正在施法，效果尚未确认",
    "armed": "的规则已启用", "returning": "正在回护", "cooldown": "还在冷却",
    "waiting_fp": "蓝量不足，还在等恢复", "healed": "观察到一次治疗，规则仍在执行",
    "effect_observed": "观察到施法效果", "effect_unknown": "施法结束，效果尚未确认",
    "cancelled": "的任务已取消", "superseded": "的任务已被替换",
    "deadline": "的指令已过期", "dead": "已经倒下", "busy": "正忙，没能执行",
    "unreachable": "无法到达", "unsupported": "不支持这个动作",
    "interrupted": "的动作被打断了", "not_active": "的原任务不在执行",
    "not_granted": "没有授权", "no_fp": "蓝量不足，施法失败",
    "no_catalyst": "缺少施法媒介", "requirements": "不满足施法条件",
    "not_equipped": "没有装备这个法术", "wrong_target": "的施法目标不适用",
    "out_of_range": "超出施法距离", "target_lost": "失去了目标", "no_contact": "没有可用目标",
}

# Do not read out the UI's executable examples, or echo an ASR candidate.
_PROMPTS = {
    "ambiguous": "请问要找几号队友，做什么？",
    "no_lock": "请先锁定要攻击的目标。",
    "identify_target": "我没认出那个敌人，能先锁定他吗？",
    "ask_action": "要做什么？",
    "possible_heal": "你是要治疗吗？",
    "possible_slot": "是这个号位吗？请再说一遍完整指令。",
    "speech_local_only": "这条复杂指令请用文字输入。",
    "group_blocked": "这次没有下达治疗指令。",
}
# Clarifications and pending-task warnings can never stand in for an outcome.
_TRANSIENT = {
    "ambiguous", "ambiguous_name", "possible_heal", "possible_slot", "uncertain",
    "identify_target", "ask_action", "lost_reference", "speech_local_only",
    "pending", "unverified_task",
}


def _names(slots):
    return "、".join(NUMBERS[n - 1] + "号" for n in slots)


def _status(tool, state, code):
    if code == "queued":
        return "的" + _ACTIONS[tool] + "指令还在排队"
    if code == "moving":
        return "正在归队" if tool == "move" else "正在移动"
    if code == "holding":
        return "正在保持动作" if tool == "gesture" else "正在守位"
    if code == "arrived":
        return "已归队" if tool == "move" else "已到达指定位置"
    if code in _STATUS:
        return _STATUS[code]
    if state == "failed":
        return _ACTIONS[tool] + "失败，原因未确认"
    return "的" + _ACTIONS[tool] + "结果尚未确认"


_SLOTS = re.compile(rf"(?:第)?([0-9{NUMBERS}]+)号位?")
_FOLLOW_UP = re.compile(
    r"(?:你们?|大家)?(?:刚才|刚刚|之前|方才|刚)?(?:你们?)?"
    r"(?:(?:都|在|还在)?(?:做|干)了?(?:什么|啥)(?:了|呢|呀)?|"
    r"(?:上(?:一)?条)?(?:指令|命令|任务|执行|施法|治疗|归队|行动)?"
    r"(?:结果(?:怎么样|如何|呢)?|完成了吗|成功了吗|执行了吗|执行得怎么样|怎么样了|到哪了)|"
    r"(?:为什么|怎么|为啥)没(?:奶上|奶到|治疗|加血|成功|执行|回来|跟上)(?:我|呢)?)")


def follow_up(text):
    """A question grants no action, even if it happens to mention an order."""
    text = re.sub(r"[\s,，]", "", text).rstrip("。!！?？")
    return _FOLLOW_UP.fullmatch(_SLOTS.sub("", text)) is not None


def _hint_lines(hints, slots=()):
    groups = defaultdict(list)
    for members, line in hints:
        selected = [n for n in members if not slots or n in slots]
        if selected or not members:
            groups[line].extend(selected)
    return "".join((_names(group) + "，" if group else "") + line for line, group in groups.items())


@dataclass(frozen=True)
class _Outcome:
    number: int
    state: str
    tool: str
    phrase: str
    transient: bool
    at: int = field(compare=False)  # Polling the same evidence is not a new speech event.


class Feedback:
    """One command's latest evidence, plus one replaceable line for this step.

    An interruption revokes automatic speech. A later explicit question may
    still use the updated evidence until the binding or the task changes.
    """
    def __init__(self, *, coalesce=False):
        self.coalesce = coalesce
        self.version = 0
        self.receipt_floor = 0
        self.active = {}
        self.prompts = []
        self.begin(0)

    def begin(self, version):
        self.origin = version
        self.rows = {}
        self.hints = []
        self.hint_tool = None
        self.at = -HISTORY_MS
        self.dirty = False

    def interrupt(self, *, clear=False, tentative=False):
        # Even a false wake stops the old audio and invalidates a model line.
        # Keep independently verified task updates eligible until a final
        # actually replaces that turn, or the player explicitly skips it.
        self.version += 1
        if clear or not tentative:
            self.receipt_floor = self.version
            self.dirty = False
        elif self.hints:
            self.dirty = False
        self.prompts.clear()
        if clear:
            self.active.clear()
            self.begin(self.version)

    def hint(self, version, reason, slots, default, now, *, tool=None):
        if version != self.version:
            return
        item = tuple(slots), _PROMPTS.get(reason, default)
        if reason in _TRANSIENT:
            self.prompts.append(item)
            self.prompt_at = now
            return
        if version != self.origin:
            self.begin(version)
        self.hints.append(item)
        self.hint_tool = tool
        self.dirty = True
        self.at = now

    def reuse(self, slots):
        """A repeated assignment needs no write. Preserve its actual outcome."""
        for slot in slots:
            if slot in self.active:
                row = self.active[slot]
                self.rows[slot] = row
                self.at = max(row.at, self.at)

    def record(self, request, *, query, error, now):
        # Host._record already checked identities, revisions and legal outcomes.
        # Keep no game/session IDs or text. The local ordinal separates a poll
        # of an older assignment from the latest order for the same slot.
        receipt = request.receipt
        changed = False
        for index, target in enumerate(request.targets):
            slot = target["slot"]
            active = self.active.get(slot)
            if query and (not active or active.number != request.number):
                continue
            if error:
                state, code = "unknown", ""
            else:
                row = receipt["outcomes"][index]
                state, code = row["state"], row["code"]
            current = _Outcome(request.number, state, request.tool, _status(request.tool, state, code),
                               code in ("queued", "moving", "preparing"), now)
            # One entry per slot. An older assignment cannot overwrite a new one.
            if state in ("accepted", "running", "unknown"):
                self.active[slot] = current
            else:
                self.active.pop(slot, None)
            before = self.rows.get(slot)
            if query and (not before or before.number != request.number):
                continue
            if before != current:
                self.rows[slot] = current
                changed = True
        if changed:
            self.at = now
            self.dirty = self.origin >= self.receipt_floor

    def _summary(self, slots=(), tools=()):
        groups = defaultdict(list)
        for slot, row in sorted(self.rows.items()):
            if (not slots or slot in slots) and (not tools or row.tool in tools):
                groups[row.phrase].append(slot)
        parts = [_names(members) + phrase + "。" for phrase, members in groups.items()]
        if not tools or self.hint_tool in tools:
            parts.append(_hint_lines(self.hints, slots))
        return "".join(parts)

    def review(self, text, now):
        if now - self.at >= HISTORY_MS:
            return _NONE
        slots = set()
        for n in _SLOTS.findall(re.sub(r"\s", "", text)):
            if not re.fullmatch(rf"10|[1-9{NUMBERS}]", n):
                return _NONE
            slots.add(int(n) if n.isascii() else NUMBERS.index(n) + 1)
        tools = ()
        if re.search("奶|施法|治疗|加血", text):
            tools = ("cast", "set_rule")
        elif re.search("归队|回来", text):
            tools = ("move",)
        return self._summary(slots, tools) or _NONE

    def take(self, now):
        # Progress can change several times in a single animation. Keep polling
        # normally, but let the terminal receipt replace a short-lived cue
        # before it starts synthesis. Explicit questions bypass this delay.
        if (self.coalesce and self.dirty and not self.prompts
                and any(row.transient for row in self.rows.values())):
            # A recall may finish on the very next game frame even after a
            # long run. Announce its outcome once instead of cutting a spoken
            # progress report mid-word. Failure and missing evidence stay loud.
            if not self.hints and all(row.tool == "move" and row.state in
                                      ("accepted", "running", "completed")
                                      for row in self.rows.values()):
                self.dirty = False
                return None
            if now - self.at < PROGRESS_MS and all(row.transient for row in self.rows.values()):
                return None
        line = ""
        if self.dirty and self.origin >= self.receipt_floor and now - self.at < FRESH_MS:
            line = self._summary()
        if self.prompts and now - self.prompt_at < FRESH_MS:
            line += _hint_lines(self.prompts)
        self.dirty = False
        self.prompts.clear()
        return line or None
