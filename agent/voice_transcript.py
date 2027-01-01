"""Narrow, single-member PTT readings. Never edit captions or model replies."""
from dataclasses import dataclass
import re

from .host import low
from .voice_host import (ADDRESS, CHAT, Instruction, WIDE_DIGITS, _classify,
                         _short, _speech_hint)


_HEAL = re.compile(r"你?(?:乃|耐|奈|哪)我")
_PROTECTED = re.compile(
    r"""[?？"'“”‘’「」『』《》]|别|不|没|莫|勿|禁止|如果|假如|假设|要是|说|喊|听到|叫|"""
    r"算了|改成|取消|吗|呢|什么|为何|谁|哪|全体|全部|大家|你们|全队|所有人")
_SIDE = re.compile(r"又干|又敢|又赶|右赶|又边|左编")


@dataclass(frozen=True)
class Reading:
    # A conversation-only reading has no actions, even if it contains an
    # apparently valid command as a substring. It bypasses local re-parsing.
    reason: str
    order: Instruction = CHAT
    alias: str | None = None


def interpret(raw, aliases, *, uncertain_name, field, targets):
    """Interpret only a complete, accepted PTT final from a trusted profile.

    Keep free-form language with the character. Only a local, independently
    verifiable request to one bound member may get a tactical reading.
    """
    phrase = re.sub(r"\s", "", raw.translate(WIDE_DIGITS)).rstrip("。!！")
    alias = next((s for s in aliases if phrase.startswith(s)), None)
    if uncertain_name and not alias:
        return Reading("conversation")
    if alias:
        if any(a.get("name") == alias for a in field["party"]):
            return Reading("conversation")
        phrase = phrase[len(alias):].lstrip(",，、：:")
    hint = _speech_hint(phrase)
    if hint == "unclear_review":
        return Reading("heal_review", Instruction("review"))

    compact = re.sub("[，,]", "", phrase)
    slot = ADDRESS.match(compact)
    body = compact[slot.end():] if slot else compact
    healing = _HEAL.fullmatch(body)
    if not (healing or hint or alias):
        return None
    if (len(targets) != 1 or _PROTECTED.search(phrase) or len(ADDRESS.findall(compact)) > 1):
        return Reading("conversation")
    if healing:
        # Low HP alone is never an order. The complete two-syllable request
        # and an unambiguous binding are both required. Recheck at dispatch.
        if not low(field["player"]):
            return Reading("conversation")
        order = _short(compact[:-2] + "奶我")
        return Reading("heal", order, alias) if order.kind == "heal" else Reading("conversation")
    if hint == "unclear_direction":
        # These confusions recurred in local SenseVoice replays. Require a
        # distance / wait phrase for the less distinctive sounds. No search
        # for relative directions inside arbitrary dialogue.
        if re.search("又干|又敢|又赶|右赶", compact) and not compact.endswith(
                ("一点", "一点点", "米", "等我", "等着")):
            return Reading("conversation")
        restored = _SIDE.sub(lambda m: "左边" if m[0] == "左编" else "右边",
                             compact.replace("绕道", "绕到"))
        order = _classify(restored)
        return Reading("direction", order, alias) if order.kind == "position" else Reading("conversation")
    # A spelling variant is scoped to this one local role. Never promote
    # another member's name, a group order, a lock or a policy change.
    order = _short(phrase)
    if order == CHAT:
        order = _classify(phrase)
    if (not order.everyone and len(order.slots) <= 1
            and order.kind in ("follow", "position", "recall", "cancel", "heal", "review")):
        return Reading("name", order, alias)
    return Reading("conversation")
