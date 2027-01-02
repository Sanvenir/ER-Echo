"""Contract 1.0–1.2 client. Only B's public tools cross this boundary."""
import asyncio
import json
import math
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]
DEFS = json.loads((ROOT / "docs/agent/v1.schema.json").read_text("utf-8"))["$defs"]
DEFAULT_SESSION = (sys.executable, "-B", "-m", "bridge.agent_cli", "session")
LIMIT = 65536


def _unique(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError("duplicate key")
    return obj


def _finite(text):
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("non-finite number")
    return number


def decode(line):
    if not line.endswith(b"\n") or len(line) > LIMIT + 1:
        raise ValueError("expected a bounded UTF-8 line")
    return json.loads(line.decode("utf-8"), object_pairs_hook=_unique,
                      parse_constant=_finite, parse_float=_finite)


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            + "\n").encode("utf-8")


def _matches(rule, value):
    """The fixed v1 tool subset only. Integer fields require integer tokens."""
    if "$ref" in rule:
        return _matches(DEFS[rule["$ref"].split("/")[-1]], value)
    if "oneOf" in rule:
        return sum(_matches(r, value) for r in rule["oneOf"]) == 1
    if "const" in rule:
        return type(value) is type(rule["const"]) and value == rule["const"]
    if "enum" in rule:
        return value in rule["enum"]
    kind = rule["type"]
    if kind == "object":
        fields = rule["properties"]
        return (isinstance(value, dict)
                and set(rule.get("required", ())) <= value.keys() <= fields.keys()
                and all(_matches(fields[k], v) for k, v in value.items()))
    if kind == "array":
        return (isinstance(value, list) and rule.get("minItems", 0) <= len(value) <= rule.get("maxItems", LIMIT)
                and all(_matches(rule["items"], v) for v in value)
                and (not rule.get("uniqueItems")
                     or all(v not in value[:i] for i, v in enumerate(value))))
    if kind == "string":
        return (isinstance(value, str) and rule.get("minLength", 0) <= len(value) <= rule.get("maxLength", LIMIT)
                and not re.search(r"[\ud800-\udfff]", value)
                and ("pattern" not in rule or re.fullmatch(rule["pattern"], value) is not None))
    if kind == "null":
        return value is None
    if kind == "boolean":
        return type(value) is bool
    if kind in ("number", "integer"):
        return ((type(value) is int or (kind == "number" and type(value) is float and math.isfinite(value)))
                and rule.get("minimum", -math.inf) <= value <= rule.get("maximum", math.inf))
    return False


def validate(name, value):
    if name not in DEFS or not _matches(DEFS[name], value):
        version = "1.2" if "get_historyCall" in DEFS else "1.1" if "focusCall" in DEFS else "1.0"
        raise ValueError(f"invalid {version} {name}")


async def _start(argv, cwd=None):
    return await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=LIMIT + 1)


async def _stop(child, graceful=False):
    child.stdin.close()
    if graceful:
        # Allow B to release control on EOF before forcibly reaping a stalled client.
        try:
            async with asyncio.timeout(0.3):
                await child.wait()
        except TimeoutError:
            pass
    if child.returncode is None:
        try:
            child.kill()
        except ProcessLookupError:
            pass
    # Drain buffered bytes even when the child exceeded the line limit.
    await child.stdout.read()
    await child.wait()


async def _exchange(child, obj):
    child.stdin.write(encode(obj))
    await child.stdin.drain()
    raw = await child.stdout.readline()
    if not raw:
        raise EOFError("session EOF")
    return decode(raw)


# History kind/code are free strings on the wire. Never use an unrecognized
# string as model input, a fallback display label or evidence of success.
_EVENTS = {
    "player_low_hp": "生命值偏低", "hit": "受到攻击", "death": "死亡",
    "summoned": "被召唤", "gone": "离场", "player_order": "玩家发出了指令",
    "control_changed": "控制权发生变化", "lock_changed": "锁定发生变化",
    "contacts_changed": "可见目标发生变化", "result_changed": "任务回执有更新，结果待核实",
}
_ACTIONS = {
    "move": "归队", "gesture": "表情", "cancel": "撤销", "focus": "选敌",
    "position": "站位", "cast": "施法", "set_rule": "规则",
}
_CODES = {
    "resumed": "允许自主战斗", "rule_enabled": "已开启持续救援", "rule_disabled": "已关闭持续救援",
    "formation_set": "已设置阵位", "formation_cleared": "已解除阵型",
    "queued": "已入队，结果未知", "moving": "正在移动", "arrived": "已到达",
    "animation_started": "动作已开始", "animation_finished": "动作已结束",
    "targeting": "正在选敌", "tracking": "正在追踪目标", "following": "正在跟随",
    "target_down": "目标已倒下", "holding": "正在保持",
    "preparing": "正在准备", "casting": "正在施法，效果尚未确认",
    "armed": "已启用，是否触发未知", "returning": "正在回护", "cooldown": "正在冷却",
    "waiting_fp": "FP 不足，仍在等待恢复", "healed": "观察到一次治疗", "ending": "正在收势",
    "effect_observed": "观察到施法效果", "effect_unknown": "施法效果未知",
    "player_override": "被玩家指令打断", "cancelled": "已取消", "control_lost": "失去控制权",
    "world_changed": "世界已切换", "actor_changed": "出战实例发生变化", "superseded": "被新任务替代",
    "deadline": "已过期", "dead": "角色已死亡", "busy": "角色正忙",
    "unreachable": "不可达", "unsupported": "不支持此动作", "interrupted": "被打断",
    "target_too_far": "目标超出追击范围", "pursuer_too_far": "追击时离玩家太远",
    "position_too_far": "离指定位置太远", "position_changed": "无法确认位置变化",
    "height_gap": "与目标高差太大", "no_progress": "未能继续接近目标",
    "not_active": "原任务未在执行", "not_granted": "缺少授权", "unavailable": "不可用，原因未知",
    "no_fp": "FP 不足", "no_catalyst": "缺少施法媒介", "requirements": "未满足施法条件",
    "not_equipped": "未装备", "wrong_target": "目标不适用", "out_of_range": "超出范围",
    "target_lost": "失去目标", "no_contact": "没有可用目标",
}


def _check_slots(slots):
    if slots != "all" and (not isinstance(slots, tuple) or not slots
                           or any(type(s) is not int or not 1 <= s <= 10 for s in slots)
                           or len(set(slots)) != len(slots)):
        raise ValueError("expected distinct slots 1..10 or all")


def _public_record(slot, kind, code):
    if (type(slot) is not int or not 0 <= slot <= 10
            or not isinstance(kind, str) or not isinstance(code, str)):
        return False
    if kind in _EVENTS:
        return kind == code
    if not slot or kind not in _ACTIONS or code not in _CODES:
        return False
    # In particular a malformed success must never become a positive report.
    return {
        "resumed": kind == "position", "rule_enabled": kind == "set_rule", "rule_disabled": kind == "set_rule",
        "formation_set": kind == "position", "formation_cleared": kind == "position",
        "arrived": kind in ("move", "position"), "animation_finished": kind == "gesture",
        "target_down": kind == "focus", "healed": kind == "set_rule", "waiting_fp": kind == "set_rule",
        "effect_observed": kind == "cast", "effect_unknown": kind in ("cast", "set_rule"),
        "armed": kind == "set_rule", "returning": kind == "set_rule", "cooldown": kind == "set_rule",
        "preparing": kind in ("cast", "set_rule"), "casting": kind in ("cast", "set_rule"),
        "ending": kind == "gesture",
        "target_too_far": kind == "focus", "pursuer_too_far": kind == "focus",
        "position_too_far": kind == "position", "position_changed": kind == "position",
        "height_gap": kind in ("focus", "position"),
        "no_progress": kind in ("focus", "position", "set_rule", "cast"),
    }.get(code, True)


def project_history(entries, slots):
    """Project only public evidence. Time is relative to the last *visible* record."""
    _check_slots(slots)
    if not isinstance(entries, list) or len(entries) > 64:
        raise ValueError("invalid history length")
    visible = []
    latest = 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("invalid history entry")
        slot, kind, code = entry.get("slot"), entry.get("kind"), entry.get("code")
        if not _public_record(slot, kind, code) or (slot and slots != "all" and slot not in slots):
            continue
        sample = entry.get("sample_ms")
        if type(sample) is not int or not latest <= sample <= 9007199254740991:
            raise ValueError("invalid history time")
        visible.append((sample, slot, kind, code))
        latest = sample
    return [dict(slot=s, kind=k, code=c, age_ms=latest - t) for t, s, k, c in visible]


def history_lines(entries):
    """One observation per line. No inferred links between unrelated requests."""
    lines = []
    for entry in entries:
        slot, kind, code = entry.get("slot"), entry.get("kind"), entry.get("code")
        if not _public_record(slot, kind, code):
            continue
        who = f"{slot} 号" if slot else ("玩家" if kind in ("hit", "death", "player_low_hp") else "")
        if kind in _EVENTS:
            lines.append(f"{who}{_EVENTS[kind]}。")
        elif kind == "cancel" and code == "cancelled":
            lines.append(f"{who}的原任务已撤销。")
        else:
            lines.append(f"{who}的{_ACTIONS[kind]}记录显示，{_CODES[code]}。")
    return lines or ["没有可核实的战斗记录，原因未知。"]


async def read_history(limit, slots):
    """One read-only CLI invocation, without acquiring a control session."""
    _check_slots(slots)
    arguments = {"limit": limit}
    validate("get_historyCall", {"tool": "get_history", "arguments": arguments})
    child = await _start((sys.executable, "-B", "-m", "bridge.agent_cli", "call", "get_history"))
    try:
        async with asyncio.timeout(3):
            child.stdin.write(encode(arguments))
            await child.stdin.drain()
            child.stdin.close()
            reply = decode(await child.stdout.readline())
            validate("get_historyOutput", reply)
            if await child.stdout.read(1) or await child.wait() or not reply["ok"]:
                raise ValueError("history unavailable")
            entries = reply["data"]["entries"]
            if len(entries) > limit:
                raise ValueError("history exceeds requested limit")
            return project_history(entries, slots)
    finally:
        await _stop(child)


class SessionLost(ConnectionError):
    """A write lost in transit may already have been executed.

    The diagnostic fields contain only a fixed stage, a validated tool name
    and elapsed time. Never include the request, reply or raw exception.
    """
    def __init__(self, reason, *, stage="tool_io", tool=None, elapsed_ms=0):
        super().__init__(reason)
        self.stage = stage
        self.tool = tool
        self.elapsed_ms = elapsed_ms


class Session:
    """One owner, one outstanding call. Never reconnect or retry a write."""

    # Only the Setup console opts in. Other CLI clients keep their original
    # deadline. Writes and result queries never receive a grace period.
    read_grace = 0

    def __init__(self, argv=DEFAULT_SESSION, cwd=None):
        self.argv = argv
        self.cwd = cwd
        self.last_fault = None

    async def __aenter__(self):
        self.child = await _start(self.argv, self.cwd)
        return self

    async def __aexit__(self, *exc):
        await _stop(self.child, graceful=True)

    async def __call__(self, tool, **arguments):
        self.last_fault = None
        call = dict(tool=tool, arguments=arguments)
        validate(tool + "Call", call)
        loop = asyncio.get_running_loop()
        started = loop.time()

        def fault(stage, reason):
            return SessionLost(reason, stage=stage, tool=tool, elapsed_ms=int((loop.time() - started) * 1000))

        timeout = 2 + arguments.get("timeout_ms", 0) / 1000
        grace = self.read_grace if tool in ("get_battlefield", "wait_events") else 0
        try:
            async with asyncio.timeout(timeout + grace):
                reply = await _exchange(self.child, call)
            validate(tool + "Output", reply)
        except (OSError, EOFError) as exc:
            # Do not resume a FIFO after a lost or timed-out reply. Even the
            # next line could be an answer to the previous operation.
            uncertain = "request_id" in arguments
            stage = ("tool_timeout" if isinstance(exc, TimeoutError) else
                     "tool_eof" if isinstance(exc, EOFError) else "tool_io")
            raise fault(stage, "disconnected: unknown_result" if uncertain else "disconnected") from exc
        except ValueError:
            self.last_fault = fault("tool_invalid", "invalid")
            raise
        if grace and reply["ok"] and loop.time() - started >= timeout:
            # Drained exactly one matching answer. Keep the authenticated
            # stream, but never deliver stale observations to the decision
            # loop. Voice will discard its turn and require a newer frame.
            self.last_fault = fault("tool_slow", "unavailable")
            return dict(ok=False, code="unavailable")
        if not reply["ok"] and reply["code"] in ("disconnected", "unknown_result"):
            # Leave valid errors on the wire unchanged. The caller decides
            # whether to abandon this session and may inspect the cause.
            self.last_fault = fault("tool_reply", reply["code"])
        return reply


class LocalAgent:
    """Run a trusted local adapter once per decision. No shared model transcript."""

    def __init__(self, argv):
        self.argv = argv
        self.skill = (ROOT / "agent/skills/er-echo-role/SKILL.md").read_text("utf-8")

    async def __call__(self, observation):
        child = await _start(self.argv)
        try:
            child.stdin.write(encode(dict(observation, skill=self.skill)))
            await child.stdin.drain()
            child.stdin.close()
            intent = decode(await child.stdout.readline())
            if await child.stdout.read(1) or await child.wait():
                raise ValueError("expected one decision")
            return intent
        finally:
            await _stop(child)
