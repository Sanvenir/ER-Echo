"""Narrow an explicit placement to a live model choice. Never issue a move."""
from dataclasses import dataclass
import math
import re
import unicodedata

from .role import position, valid_plan


@dataclass(frozen=True)
class Placement:
    mode: str = ""
    offset: tuple[int, int] = (0, 0)
    # A relative adjustment refers to the *requested* position. The actor
    # may be moving or fighting elsewhere while the model is thinking.
    base: tuple[int, int] | None = None
    error: str | None = None


_STANDING = ("formation", "disband")
_TEAM = r"(?:阵型|阵形|阵位|阵列|队形|队型|编队)"
_KEEP = r"(?:一直|始终|持续|全程|长期|以后都|接下来都)"
_SIDE = r"(?:[左右][前后]|[前后][左右]|[前后左右])"
_METERS = r"(?:[0-9零〇一二三四五六七八九十百两]+米)"
_ADDRESS = re.compile(r"第?(10|[1-9一二三四五六七八九十])号位?,?")
_NAME = re.compile(r"[A-Za-z0-9\u3400-\u9fff·]{2,16}")
_NUMBERS = "零一二三四五六七八九"
_ADJUST = re.compile(
    rf"(?:把)?(?:{_TEAM})?再(?:往|向)?(?P<side>{_SIDE})(?:方|面|边|侧)?"
    rf"(?:移动|挪|移|走|靠)?(?P<distance>{_METERS}|一点点?|一些|半步)")
_DESTINATION = re.compile(
    rf"(?P<keep>{_KEEP})?(?P<verb>保持|维持|跟随|跟紧|跟|站|待|呆|走|守|留|去|到|绕到|移动到|"
    rf"往|向|靠|挪到|移到|换到|改到|改成|换成)?(?P<prep>在|到)?"
    rf"(?P<player>我的?)?(?:身|正)?(?P<side>{_SIDE})(?:手边|手侧|方|面|边|侧)?"
    rf"(?:(?:,|隔|距离|相距|移动|挪|移|走|靠)?(?P<distance>{_METERS}|一点点?|一些|半步)(?:处|的位置|左右)?)?"
    rf"(?P<tail>等我|等着我|等着|守着|待命|站住|驻守|跟着我?|跟紧我?|跟随我?|跟我走|跟着走)?"
    rf"(?P<team>,?(?:保持|维持){_TEAM})?")
_DISBAND = re.compile(rf"(?:解除|取消|解散|结束|撤销|退出)(?:当前|现在的)?{_TEAM}")
_MAINTAIN = re.compile(rf"(?:{_KEEP})?(?:保持|维持|进入|恢复){_TEAM}")
_WALK = re.compile(rf"{_KEEP}(?:跟着我|跟随我|跟紧我|跟我走)")
# Speech may lose the entire direction while retaining the order and
# distance. Recognise that shape only to withhold actions, never to infer
# a side (SenseVoice has returned "保持在我又感三米" for a right offset).
_OFFSET_SHAPE = re.compile(
    rf"(?:(?:保持|维持|改到|换到)(?:在|到)?(?:我的?)?|再[往向])"
    rf"[\u3400-\u9fff]{{0,6}},?{_METERS}(?:处|的位置|左右)?")
_RELATED = re.compile(
    rf"{_TEAM}|(?:保持|维持)(?:在|到)我|(?:保持|维持|{_KEEP})(?:站|待|呆|跟|走|守|留|跟随|跟紧)?(?:在|到)?"
    rf"(?:我的?)?(?:身|正)?[左右前后]|{_KEEP}(?:跟着我|跟随我|跟紧我|跟我走)(?!转火)|"
    rf"再(?:往|向)?[左右前后]|走(?:在)?我的?(?:身|正)?[左右前后]|"
    rf"(?:往|向|去|到|站|走|跟|守|留|待|改成|换成)在?(?:我的?)?(?:身|正)?[左右前后]|"
    rf"(?:我的?)?(?:身|正)?{_SIDE}(?:手边|手侧|方|面|边|侧)?{_METERS}(?:等我|等着|守着|待命|跟)")
_UNSAFE = re.compile(
    r"""[?？“”‘’「」『』"'《》]|不|没|别|勿|禁止|假如|假设|如果|要是|据说|说过|听到|刚才|吗|么|呢|是否|能否""")


def _meters(raw):
    """Only whole metres, no prefix matching, truncation or clamping."""
    digits = raw[:-1].replace("两", "二")
    if digits.isascii():
        return int(digits) if len(digits) <= 2 else 0
    if re.fullmatch("[一二三四五六七八九]", digits):
        return _NUMBERS.index(digits)
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", digits):
        tens, ones = digits.split("十")
        return 10 * _NUMBERS.index(tens or "一") + _NUMBERS.index(ones)
    return 0


def _actor(field, targets):
    if len(targets) == 1:
        return next((a for a in field["party"] if a["target"] == targets[0]), None)


def _base(actor):
    active = actor.get("formation")
    if active:
        return active["forward_m"], active["right_m"]


def _check(mode, offset, base, field, actor):
    if mode in _STANDING:
        if not field["abilities"].get("formation"):
            return Placement(error="unsupported")
        if mode == "formation" and actor.get("combat_order") in ("cease", "retreat"):
            return Placement(error="formation_stopped")
        if mode == "disband" and base is None:
            return Placement(error="position_reference")
    if mode != "disband" and offset == (0, 0):
        return Placement(error="unclear_direction")
    if not valid_plan(position(mode, *offset)["plan"]):
        return Placement(error="position_range")
    return Placement(mode, offset, base)


def _address(text, field, target, name):
    text = re.sub(r"^我(?:要|来|去|先)?(?:引怪|拉怪|探路),?", "", text)
    text = re.sub(r"^(?:麻烦|拜托|请),?", "", text)
    if name and not _ADDRESS.match(text) and text[:len(name)].casefold() == name.casefold():
        if any(a.get("name") == name for a in field["party"]):
            return None
        text = text[len(name):].lstrip(",")
    if addr := _ADDRESS.match(text):
        n = addr[1]
        slot = int(n) if n.isascii() else (_NUMBERS + "十").index(n)
        if slot != target["slot"]:
            return None
        text = text[addr.end():]
    else:
        matches = [a for a in field["party"] if _NAME.fullmatch(a.get("name") or "")
                   and text.startswith(a["name"])]
        if matches:
            if len(matches) != 1 or matches[0]["target"] != target:
                return None
            text = text[len(matches[0]["name"]):].lstrip(",")
    return re.sub(r"^(?:麻烦|拜托|请)?你?,?", "", text).removesuffix("吧")


def parse(text, field, targets, *, name=None):
    """None preserves ordinary speech. A recognised but unsafe request is read-only."""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).rstrip("。!")
    if not text:
        return None
    actor = _actor(field, targets)
    related = _RELATED.search(text) or _OFFSET_SHAPE.search(text)
    readonly = Placement(error="readonly") if related else None
    if not actor or _UNSAFE.search(text):
        return readonly
    body = _address(text, field, targets[0], name)
    if not body:
        return readonly
    base = _base(actor)
    if _DISBAND.fullmatch(body):
        return _check("disband", (0, 0), base, field, actor)
    # This clause expressly leaves combat to the game's native AI. It
    # never adds a second command or clears a previous stand-down.
    body = re.sub(r",?遇敌(?:时)?(?:可|可以)?自由(?:迎战|战斗)$", "", body)
    if _MAINTAIN.fullmatch(body) or _WALK.fullmatch(body):
        return _check("formation", base or (-3, 0), base, field, actor)

    delta = _ADJUST.fullmatch(body)
    if delta:
        if base is None:
            if actor.get("task_id") and actor.get("occupancy") == "position":
                # A live short placement can still be adjusted through the
                # existing task/receipt path. It grants no standing command.
                return None
            return Placement(error="position_reference")
        mode = "formation"
        distance = delta["distance"]
        meters = _meters(distance) if distance.endswith("米") else 1
        side = delta["side"]
    else:
        explicit = re.match(rf"^(?:保持|维持)?{_TEAM}(?:改成|换成|改到|换到)?,?", body)
        dest = _DESTINATION.fullmatch(body[explicit.end():] if explicit else body)
        if not dest:
            if _OFFSET_SHAPE.fullmatch(body):
                return Placement(error="unclear_direction")
            return readonly
        side, distance, verb, tail = dest["side"], dest["distance"], dest["verb"], dest["tail"]
        persistent = (explicit or dest["keep"] or dest["team"] or verb in ("保持", "维持")
                      or verb == "走" and dest["player"] and dest["prep"] != "到")
        follow = verb in ("跟", "跟随", "跟紧") or tail and tail.startswith("跟")
        hold = tail and not tail.startswith("跟")
        if hold and (persistent or follow):
            return Placement(error="readonly")
        if persistent:
            mode = "formation"
        elif verb in ("换到", "改到", "改成", "换成"):
            if base is None:
                return Placement(error="position_reference")
            mode = "formation"
        elif not verb and not tail:
            return readonly
        else:
            mode = "hold" if hold else "follow" if follow else "once"
        if verb not in ("换到", "改到", "改成", "换成"):
            base = None
        if distance and not distance.endswith("米"):
            return Placement(error="unclear_direction") if mode == "formation" else None
        meters = _meters(distance) if distance else (3 if mode == "formation" else 2)
        # Do not take over the legacy short commands and local nudges.
        if mode != "formation" and 1 <= meters <= 10:
            return None
    if not 1 <= meters <= 30:
        return Placement(error="position_range")
    axis = round(meters / math.sqrt(2)) if len(side) == 2 else meters
    forward = axis * (int("前" in side) - int("后" in side))
    right = axis * (int("右" in side) - int("左" in side))
    if delta:
        forward += base[0]
        right += base[1]
    return _check(mode, (forward, right), base, field, actor)


def restrict(placement, options):
    """An offset can narrow a live offer, never supply a missing ability."""
    if placement is None:
        return [a for a in options if a.get("plan", {}).get("mode") not in _STANDING]
    if not placement.error:
        for item in options:
            if item["action"] == "position" and item["plan"]["mode"] == placement.mode:
                return [position(placement.mode, *placement.offset)]
    return []


def permits(placement, chosen, field, targets):
    if placement is None:
        return chosen.get("plan", {}).get("mode") not in _STANDING
    actor = _actor(field, targets)
    if (placement.error or not actor or not field["abilities"].get("position")
            or placement.base is not None and placement.base != _base(actor)):
        return False
    if placement.mode in _STANDING and (not actor.get("exclusive") or not actor.get("combat_order")):
        return False
    if _check(placement.mode, placement.offset, placement.base, field, actor).error:
        return False
    if chosen.get("slots") == [targets[0]["slot"]]:
        chosen = {k: v for k, v in chosen.items() if k != "slots"}
    return chosen == position(placement.mode, *placement.offset)
