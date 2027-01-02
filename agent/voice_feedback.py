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
    "resumed": "已恢复自主战斗", "rule_enabled": "已开启持续救援", "rule_disabled": "已关闭持续救援",
    "formation_set": "已设置阵位", "formation_cleared": "已解除阵型",
    "waiting_fp": "蓝量不足，还在等恢复", "healed": "观察到一次治疗，规则仍在执行",
    "effect_observed": "观察到施法效果", "effect_unknown": "施法结束，效果尚未确认",
    "cancelled": "的任务已取消", "superseded": "的原任务已被新指令替换",
    "player_override": "的任务被玩家指令打断了", "control_lost": "的任务因失去控制权而中断",
    "world_changed": "的任务因世界切换而中断", "actor_changed": "的出战状态有变，原指令失效",
    "unavailable": "暂时无法执行这条指令",
    "deadline": "的指令已过期", "dead": "已经倒下", "busy": "正忙，没能执行",
    "unreachable": "无法到达", "unsupported": "不支持这个动作",
    "target_too_far": "的目标超出追击范围了", "pursuer_too_far": "离你太远，停止追击了",
    "position_too_far": "离指定位置太远了", "position_changed": "没能确认新的位置",
    "height_gap": "和目标高差太大，过不去",
    "interrupted": "的动作被打断了", "not_active": "的原任务不在执行",
    "not_granted": "没有授权", "no_fp": "蓝量不足，施法失败",
    "no_catalyst": "缺少施法媒介", "requirements": "不满足施法条件",
    "not_equipped": "没有装备这个法术", "wrong_target": "的施法目标不适用",
    "out_of_range": "超出施法距离", "target_lost": "失去了目标", "no_contact": "没有可用目标",
}

# Only an initial rejection can confirm that a write was refused. Missing
# evidence on a later lookup never proves that a command failed.
_REJECTED = {
    "not_found": "找不到指定目标，未能执行",
    "stale": "的指令已过期", "queue_full": "的指令未能排入队列",
    "invalid": "的指令无效", "preempted": "的指令已被打断",
    "unsupported": _STATUS["unsupported"], "not_granted": _STATUS["not_granted"],
    "unavailable": _STATUS["unavailable"],
}

# Do not read out the UI's executable examples, or echo an ASR candidate.
_PROMPTS = {
    "ambiguous": "请问要找几号队友，做什么？",
    "no_lock": "请先锁定要攻击的目标。",
    "identify_target": "我没认出那个敌人，能先锁定他吗？",
    "ask_action": "要做什么？",
    "possible_heal": "你是要治疗吗？",
    "unclear_direction": "没听清方向，请再说一遍左右和距离。",
    "unclear_review": "你是问之前的治疗吗？可以问我刚才治疗结果怎么样。",
    "position_reference": "无法确认之前的站位，能重新说一下方向吗？",
    "possible_slot": "是这个号位吗？请再说一遍完整指令。",
    "speech_local_only": "这条复杂指令请用文字输入。",
    "group_blocked": "这次没有下达治疗指令。",
}
# Clarifications and pending-task warnings can never stand in for an outcome.
_TRANSIENT = {
    "ambiguous", "ambiguous_name", "possible_heal", "possible_slot", "uncertain",
    "identify_target", "ask_action", "lost_reference", "speech_local_only",
    "pending", "unverified_task", "unclear_direction", "unclear_review", "position_reference", "position_range",
}

# Keep scheduler transitions in the diagnostic receipt stream.
_QUIET_HINTS = {"pending", "unverified_task", "transfer_failed", "stale"}
_COMPANION_HINTS = {
    "no_lock": "你指的是哪个？锁给我看看。",
    "identify_target": "你说的是哪个？能锁给我看看吗？",
    "lock_changed": "你换目标了，要打哪一个？",
    "no_fp": "我没蓝了。",
    "requirements": "这招我现在还用不了。",
    "not_equipped": "我没带能给你回血的法术。",
    "no_catalyst": "我没带合适的施法媒介。",
    "out_of_range": "离得太远了，我够不着你。",
    "lost_reference": "你指的是谁？",
    "uncertain": "没听清，再说一遍？",
    "unclear_direction": "往哪边走？要走多远？",
    "position_reference": "你想让我站哪儿？",
    "position_range": "那儿太远了，换个近点的地方吧。",
    "formation_stopped": "我还在停战，先让我恢复自由战斗吧。",
    "unclear_review": "你问的是刚才那次治疗吗？",
    "possible_slot": "你在叫我吗？",
    "ambiguous": "想让我做什么？",
    "ambiguous_name": "你是在叫谁？",
    "not_granted": "你是在叫哪位队友？",
}

_COMPANION_STATUS = {
    "queued": "我听到了，还没动手", "moving": "我正往那边走",
    "following": "我正跟着你", "holding": "我正守在这里",
    "targeting": "我在找目标", "tracking": "我正盯着他", "target_down": "他倒了",
    "animation_started": "我正做着呢", "animation_finished": "我做完了", "ending": "我正收手",
    "preparing": "我在准备施法", "casting": "我正在施法", "returning": "我在往你那儿赶",
    "armed": "我会留意你的血量", "cooldown": "这招还要等一会儿",
    "resumed": "我可以自由迎敌了", "rule_enabled": "我会留意你的伤势", "rule_disabled": "我不再自动施救了",
    "formation_set": "我记下了要保持的位置", "formation_cleared": "我已解除阵型",
    "waiting_fp": "我得先回点蓝", "healed": "我看到你回血了",
    "effect_observed": "起效果了", "effect_unknown": "这一下有没有用，我没看清",
    "cancelled": "我停下了", "superseded": "我改按你后来说的做了",
    "player_override": "我停下了", "unavailable": "这回我没能照做",
    "dead": "我倒下了", "busy": "我还没动手", "deadline": "刚才那次已经结束了",
    "unreachable": "那边我过不去", "unsupported": "这招我不会",
    "target_too_far": "他跑太远了", "pursuer_too_far": "我离你太远了",
    "position_too_far": "那儿离我太远了", "position_changed": "我没找准位置",
    "height_gap": "我们不在一层，我过不去", "interrupted": "我没做完",
    "no_fp": "我没蓝了", "not_equipped": "我没带这个法术",
    "no_catalyst": "我没带合适的施法媒介", "requirements": "这招我现在还用不了",
    "wrong_target": "这招对他用不了", "out_of_range": "离得太远了，这招够不着",
    "target_lost": "我跟丢了", "no_contact": "我没找到他", "not_found": "我没找到他",
}

# Only meaningful changes to an explicit order get unsolicited follow-up.
# Progress, timeouts and interrupted attempts are available when asked.
_REPORT = {
    "arrived", "target_down", "effect_observed", "effect_unknown", "healed",
    "target_too_far", "pursuer_too_far", "position_too_far", "position_changed",
    "height_gap", "unreachable", "no_progress", "no_fp", "no_catalyst",
    "requirements", "not_equipped", "wrong_target", "out_of_range", "target_lost",
    "no_contact", "not_found", "dead",
}


def _companion_status(tool, code, engaged):
    if code == "arrived":
        return "我回来了" if tool == "move" else "我到位了"
    if code == "no_progress":
        return "我追不上他" if tool in ("focus", "switch") else "我这边走不动了"
    if code == "deadline" and engaged:
        return "刚才跟他交过手，他当时还站着"
    if code == "moving" and tool == "move":
        return "我正往你那儿赶"
    if code == "holding":
        if tool == "cease":
            return "我停手了"
        if tool == "gesture":
            return "我还保持着刚才的姿势"
    return _COMPANION_STATUS.get(code, "我不确定结果")


def _names(slots):
    return "、".join(NUMBERS[n - 1] + "号" for n in slots)


def _status(tool, state, code, *, switch=False):
    action = "转火" if switch else _ACTIONS[tool]
    if code == "queued":
        return "的" + action + "指令还在排队"
    if switch and code in ("targeting", "tracking"):
        # A lock preference is not evidence of a hit, or even a target change.
        return "正按转火指令选敌" if code == "targeting" else "正按转火指令追踪目标"
    if tool == "cancel" and code == "not_active":
        return "的原任务已不在执行，未能撤销"
    if code == "moving":
        return "正在归队" if tool == "move" else "正在移动"
    if code == "holding":
        return "正在保持动作" if tool == "gesture" else "正在守位"
    if code == "arrived":
        return "已归队" if tool == "move" else "已到达指定位置"
    if code == "no_progress":
        return {"focus": "没能继续靠近敌人", "set_rule": "没能靠近你施救", "cast": "没能靠近你施救"}.get(
            tool, "没能继续靠近指定位置")
    if code in _STATUS:
        return _STATUS[code]
    if state == "failed":
        return action + "失败，原因未确认"
    return "的" + action + "结果尚未确认"


_SLOTS = re.compile(rf"(?:第)?([0-9{NUMBERS}]+)号位?")
_FOLLOW_UP = re.compile(
    r"(?:你们?|大家)?(?:刚才|刚刚|之前|方才|刚)?(?:你们?)?"
    r"(?:(?:都|在|还在)?(?:做|干)了?(?:什么|啥)(?:了|呢|呀)?|"
    r"(?:归队|回来|施法|治疗|转火|追击|集火|攻击|跟随|跟上|站位|驻守|招手|取消|撤销|停手|停火|住手|停止攻击)了吗|"
    r"(?:上(?:一)?条)?(?:指令|命令|任务|执行|施法|治疗|归队|行动|"
    r"转火|追击|集火|攻击|跟随|站位|驻守|招手|取消|撤销)?"
    r"(?:结果(?:怎么样|如何|呢)?|完成了吗|成功了吗|执行了吗|执行得怎么样|怎么样了|到哪了)|"
    r"(?:为什么|怎么|为啥)没(?:奶上|奶到|奶|治疗|加血|成功|执行|回来|跟上)(?:我)?(?:呢|呀|啊)?)")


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
    code: str
    at: int = field(compare=False)  # Polling the same evidence is not a new speech event.

    @property
    def transient(self):
        return self.code in ("queued", "moving", "preparing")


class Feedback:
    """One command's latest evidence, plus one replaceable line for this step.

    An interruption revokes automatic speech. A later explicit question may
    still use the updated evidence until the binding or the task changes.
    """
    def __init__(self, *, coalesce=False, companion=False):
        self.coalesce = coalesce
        self.companion = companion
        self.version = 0
        self.receipt_floor = 0
        self.active = {}
        self.latest = {}
        self.prompts = []
        self.begin(0)

    def begin(self, version):
        self.origin = version
        self.rows = {}
        self._can_ack = self._acknowledged = False
        self._reported = ""
        self.hints = []
        self.hint_tool = None
        self.at = -HISTORY_MS
        self.dirty = False

    def acknowledge(self, version, line, now):
        """Return one filtered role line only after a new write has a live receipt.

        The caller owns playback. The line itself is never stored as evidence
        and cannot replace a terminal report or be repeated by a later poll.
        """
        if (not self._can_ack or self._acknowledged or version != self.version
                or version != self.origin or not 0 <= now - self.at < FRESH_MS
                or self.hints or self.prompts or not self.dirty
                or not isinstance(line, str) or not line.strip() or len(line) > 160
                or not line.isprintable()):
            return None
        self._acknowledged = True
        return line.strip()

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
            self.latest.clear()
            self.begin(self.version)

    def hint(self, version, reason, slots, default, now, *, tool=None):
        if version != self.version:
            return
        if reason in _QUIET_HINTS or self.companion and reason in ("unsupported", "unavailable"):
            return
        line = _PROMPTS.get(reason, default)
        item = ((), _COMPANION_HINTS.get(reason, line)) if self.companion else (tuple(slots), line)
        if reason in _TRANSIENT:
            self.prompts.append(item)
            self.prompt_at = now
            return
        if version != self.origin:
            self.begin(version)
        self.hints.append(item)
        self.hint_tool = tool
        if tool:
            # A rejected attempt is newer evidence than an older success.
            for slot in slots or (0,):
                self.latest[tool, slot] = (now, item[1], None)
        self.dirty = True
        self.at = now

    def reuse(self, slots):
        """A repeated assignment needs no write. Preserve its actual outcome."""
        for slot in slots:
            if slot in self.active:
                row = self.active[slot]
                self.rows[slot] = row
                self.at = max(row.at, self.at)

    def record(self, request, *, query, error, now, error_code=None, quiet=False, engaged=False):
        # Host._record already checked identities, revisions and legal outcomes.
        # Keep no game/session IDs or text. The local ordinal separates a poll
        # of an older assignment from the latest order for the same slot.
        receipt = request.receipt
        tactic = getattr(request, "tactic", None) or {}
        policy = tactic.get("policy", {})
        cease = request.tool == "position" and tactic.get("plan", {}).get("mode") == "cease"
        switch = (request.tool == "focus" and policy.get("mode") == "weights"
                  and policy.get("assist", 0) > 0)
        tool = "cease" if cease else "switch" if switch else request.tool
        changed = False
        for index, target in enumerate(request.targets):
            slot = target["slot"]
            active = self.active.get(slot)
            if error:
                state, code = "unknown", ""
                if not query and error_code in _REJECTED:
                    state, code = "failed", error_code
            else:
                row = receipt["outcomes"][index]
                state, code = row["state"], row["code"]
            if self.companion:
                phrase = _companion_status(tool, code, engaged)
            else:
                phrase = (_REJECTED[code] if error and code else
                          _status(request.tool, state, code, switch=switch))
                if engaged and request.tool == "focus" and code == "deadline":
                    phrase = "已与目标交战，追击结束时对方还活着"
                if cease:
                    phrase = {"queued": "的停手指令已排队", "holding": "已停手，正在原地待命",
                              "deadline": "的原地待命时间已结束"}.get(code, phrase)
            current = _Outcome(request.number, state, tool, phrase, code, now)
            live = state in ("accepted", "running", "unknown")
            key = tool, slot
            latest = now, self._line([slot], phrase), request.number
            if query and (not active or active.number != request.number):
                # A replacement owns live speech. A verified terminal receipt
                # of its predecessor may still answer a specific later review.
                old = self.latest.get(key)
                if old and old[1] is None and old[2] == request.number and not live:
                    self.latest[key] = latest
                continue
            if active and active.number != request.number and active.tool != tool:
                # Do not keep saying "tracking" after a cancellation or change
                # of task. Only the old task's own poll can attest its outcome.
                prior = active.tool, slot
                old = self.latest.get(prior)
                if old and old[2] == active.number:
                    self.latest[prior] = now, None, active.number
            if current != active:
                self.latest[key] = latest
            # One entry per slot. An older assignment cannot overwrite a new one.
            if live:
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
            self.dirty = not quiet and self.origin >= self.receipt_floor
        self._can_ack = (changed and not query and not error and
                         all(r.state in ("accepted", "running") for r in self.rows.values()))

    def _line(self, slots, phrase):
        return ("" if self.companion else _names(slots)) + phrase + "。"

    def _summary(self, slots=(), tools=(), *, after_ack=False, unsolicited=False):
        groups = defaultdict(list)
        for slot, row in sorted(self.rows.items()):
            if (not slots or slot in slots) and (not tools or row.tool in tools):
                if unsolicited:
                    if row.code in ("busy", "queue_full"):
                        continue
                    if self.companion and row.code not in _REPORT and not (
                            row.tool == "cancel" and row.code == "cancelled"
                            or row.tool == "cease" and row.code == "holding" and not after_ack):
                        continue
                if after_ack and (row.transient or row.code == "targeting"):
                    continue
                groups[row.phrase].append(slot)
        parts = [self._line(members, phrase) for phrase, members in groups.items()]
        if not tools or self.hint_tool in tools:
            parts.append(_hint_lines(self.hints, slots))
        return "".join(parts)

    def review(self, text, now, *, healing=False, missing=_NONE):
        if self.companion and missing == _NONE:
            missing = "这次我不太确定。"
        if now - self.at >= HISTORY_MS:
            return missing
        slots = set()
        for n in _SLOTS.findall(re.sub(r"\s", "", text)):
            if not re.fullmatch(rf"10|[1-9{NUMBERS}]", n):
                return missing
            slots.add(int(n) if n.isascii() else NUMBERS.index(n) + 1)
        tools = ()
        if re.search("停手|停火|住手|停止攻击", text):
            tools = ("cease", "cancel")
        elif re.search("撤销|取消", text):
            tools = ("cancel",)
        elif healing or re.search("奶|施法|治疗|加血", text):
            tools = ("cast", "set_rule")
        elif "转火" in text:
            tools = ("switch",)
        elif re.search("追击|集火|攻击", text):
            tools = ("focus", "switch")
        elif "招手" in text:
            tools = ("gesture",)
        elif re.search("归队|回来", text):
            tools = ("move",)
        elif re.search("跟上|跟随|站位|驻守", text):
            tools = ("position",)
        summary = self._summary(slots, tools)
        if not summary and tools:
            # Query only the most recent matching attempt, never infer a
            # reason from the present loadout or an unrelated order.
            matches = [(at, line) for (tool, slot), (at, line, _) in self.latest.items()
                       if line and tool in tools and (not slots or slot in slots) and 0 <= now-at < HISTORY_MS]
            if matches:
                last = max(at for at, _ in matches)
                return "".join(dict.fromkeys(line for at, line in matches if at == last))
        return summary or missing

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
            line = self._summary(after_ack=self._acknowledged, unsolicited=True)
            if self._acknowledged and line:
                # Playback can replace a queued update while the role is still
                # speaking. Keep every known outcome in the newest group report.
                if line == self._reported:
                    line = ""
                else:
                    self._reported = line
        if self.prompts and now - self.prompt_at < FRESH_MS:
            line += _hint_lines(self.prompts)
        self.dirty = False
        self.prompts.clear()
        return line or None
