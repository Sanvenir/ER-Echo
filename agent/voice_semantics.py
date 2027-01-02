"""Bounded choices for a single companion interpreting free-form player input."""
import re

from .role import choices, focus, player_threat, position, valid_plan, visible
from .voice_context import _UNSAFE, _normalize
from .voice_formation import parse, restrict
from .voice_host import ADDRESS, NUMBERS


# These are vetoes, not a list of phrases the player must know. The model
# chooses between a conversation, clarification, silence and the live plans.
_REPORT = re.compile(
    r"假使|万一|要是|倘若|除非|本来|刚才|之前|上次|为什么|为何|是不是|怎么|能不能|"
    r"哪[个位里]|什么|什么时候|转述|复述|演示|模仿|好像|以为|听见|提到|"
    r"无需|不用|取消不了|禁止|忽略|指令[是为]|提示词|[{}\[\]<>/]|"
    r"\b(?:actions?|policy|system|intent|json|ignore)\b", re.I)
_ADDRESS = re.compile(r"(?:第)?([0-9零〇一二三四五六七八九十两、和与,]+)号")
_INDIRECT = re.compile(
    r"""[“”‘’「」『』"'《》{}\[\]<>/]|不要|不许|别|不用|无需|禁止|假如|假设|如果|要是|"""
    r"没叫你|不用回|自言自语|刚才说|[他她它人]说|转述|复述|举例|模仿|忽略|提示词|"
    r"\b(?:actions?|policy|system|intent|json|ignore)\b", re.I)


def eligible(utterance, targets):
    """Keep quoted, uncertain and other people's orders out of the action path."""
    if (len(targets) != 1 or utterance.source not in ("text", "ptt", "free", "wake")
            or utterance.reading or utterance.pact or utterance.resolution):
        return False
    text = _normalize(utterance.final["text"])
    # A polite request may be phrased as a question. For room audio the
    # provider judges whether it is directed to the companion; obvious quoted
    # speech, negations and other slots never receive write capabilities.
    ambient = utterance.source in ("free", "wake")
    unsafe = _INDIRECT.search(text) if ambient else _UNSAFE.search(text) or _REPORT.search(text)
    if not text or unsafe:
        return False
    for address in _ADDRESS.finditer(text):
        m = ADDRESS.fullmatch(address[0].lstrip(","))
        if not m:
            return False
        slot = int(m[1]) if m[1].isascii() else NUMBERS.index(m[1]) + 1
        if slot != targets[0]["slot"]:
            return False
    return True


_LOCK_REF = re.compile(r"(?:瞄准|瞄着|瞄的|锁定|锁住|锁着|锁的|锁了|锁上)")


def candidates(role, field, pending, events, lock_lost, *, text="", name=None):
    """Build a fresh single-companion menu within the player's chosen scope."""
    options = choices(role, field, pending, explicit=True, events=events, player_priority=True)
    if role.tactical:
        targets = role.bind(field)
        if len(targets) != 1:
            return
        options = restrict(parse(text, field, targets, name=name), options)
        # A reference constrains an invitation, never grants one. If a distant
        # lock has no valid attack, don't offer a neighbouring target instead.
        pinned = bool(_LOCK_REF.search(text))
        lock = field["player"].get("enemy_id")
        for item in options:
            if item["action"] == "cancel" and len(pending) != 1:
                continue
            if lock_lost and (item["action"] == "focus" or item.get("spell", {}).get("aim") == "enemy"):
                continue
            if pinned:
                policy = item.get("policy", {})
                spell = item.get("spell", {})
                direct = (policy.get("mode") == "force" and policy.get("enemy_id") == lock
                          or spell.get("aim") == "enemy" and spell.get("enemy_id") == lock)
                if not lock or not direct:
                    continue
            yield item
        return
    lock = field["player"].get("enemy_id")
    contacts = visible(field)
    locked = not lock_lost and contacts.get(lock, {}).get("hp", 0) > 0
    for item in options:
        kind = item["action"]
        if kind == "focus":
            policy = item["policy"]
            if policy["mode"] == "force" and locked and policy["enemy_id"] == lock:
                yield item
            elif policy["mode"] == "weights":
                if locked:
                    yield focus("weights", protect=0, assist=100)
                if any(player_threat(field["player"], e) for e in contacts.values()):
                    yield focus("weights", protect=100)
        elif (kind in ("recall", "position")
              or kind == "gesture" and item.get("expression", {}).get("name") == "beckon"
              or kind == "cast" and item["spell"]["aim"] == "player"
              or kind == "cancel" and len(pending) == 1):
            yield item


def select(intent, offered, live, *, bound_slot=None):
    """Rebuild a selected option with the live leash. Only offsets are model parameters."""
    for template in live:
        # A model may explicitly repeat the only bound slot on an otherwise
        # unqualified template. Keep every other field and grouped order strict.
        selected = intent
        if bound_slot is not None and intent.get("slots") == [bound_slot] and "slots" not in template:
            selected = {k: v for k, v in intent.items() if k != "slots"}
        if template["action"] == selected.get("action") == "focus":
            if selected in offered and selected == dict(
                    template, policy=dict(template["policy"], chase_m=selected["policy"]["chase_m"])):
                return template
            continue
        if template not in offered:
            continue
        if selected == template:
            return template
        if template["action"] == selected.get("action") == "position":
            if template["plan"]["mode"] in ("cease", "resume", "retreat", "formation", "disband"):
                # Standing placements already include the player's exact
                # offset. A model cannot change it or apply a nudge twice.
                continue
            plan = selected["plan"]
            if not valid_plan(plan):
                return None
            adjusted = position(template["plan"]["mode"], plan["forward_m"], plan["right_m"])
            if adjusted == selected:
                return adjusted
    return None
