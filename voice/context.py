"""Local, advisory speech vocabulary. No recognizer, model or game writer."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field as attr
import re
import unicodedata

from agent.host import low, scope
from agent.role import Role, alive, visible
from voice_contract import printable


_NUMBERS = "一二三四五六七八九十"
_KINDS = {"heal": "治疗", "buff": "增益", "sorcery": "魔法", "incantation": "祷告"}
_NAME = re.compile(r"[\w·][\w· -]{0,31}")
_SLOT = re.compile(r"(?:第)?(10|[1-9一二三四五六七八九十])号(?:位)?")
_GROUP = re.compile(r"全部|全队|全体|你们|大家|所有人")
_PROTECTED = re.compile(
    r"""[?？"'“”‘’「」『』《》]|不|别|没|莫|勿|否|无须|禁止|算了|改成|改叫|取消|"""
    r"如果|要是|假如|假设|万一|等到|除非|时候|说|喊|听到|叫|转述|命令|"
    r"吗|么|呢|为何|怎么|什么|谁|哪|是否|能否|如何")
_HOMOPHONE = re.compile(r"(?:(?:第)?(?:10|[1-9一二三四五六七八九十])号(?:位)?[,、]?)?(?:乃|耐|奈)我")

Candidate = tuple[str, float | None]


@dataclass(frozen=True, repr=False)
class Lexicon:
    """Local vocabulary only. A slot or term here never grants an action."""
    members: tuple[tuple[str, tuple[int, ...]], ...]
    slots: tuple[int, ...]
    spells: tuple[tuple[int, int, str], ...]  # actor slot, equipped spell ID, kind
    terms: tuple[str, ...]
    low_hp: bool


@dataclass(frozen=True)
class Ranked:
    candidates: tuple[Candidate, ...] = attr(repr=False)
    reason: str | None = None


def _project(field, targets):
    """Freeze only facts used for ranking, on the thread owning the snapshot."""
    if not targets or field["control"] != "ready" or not alive(field["player"]):
        return None
    if field["perception"] not in ("party", "shared", "open"):
        return None
    slots = tuple(t["slot"] for t in targets)
    if Role(slots).bind(field) != list(targets):
        return None
    bound = {t["slot"]: t["actor_id"] for t in targets}
    members, spells = [], []
    for actor in field["party"]:
        slot = actor["target"]["slot"]
        if slot not in bound:
            continue
        members.append((slot, actor["name"]))
        for s in actor.get("spells", ()):
            if s["kind"] in _KINDS and s["reason"] != "unsupported":
                spells.append((slot, s["spell_id"], s["kind"]))

    # 1.2 has no location or enemy names. Do not infer them from positions,
    # hidden candidates, raw game references or the session's world ID.
    enemies = {k: e for k, e in visible(field).items() if e.get("hp") != 0}
    flags = (bool(enemies), any(e.get("boss") is True for e in enemies.values()),
             field["player"].get("enemy_id") in enemies)
    # Invalidate even when another summon has the same name and equipment.
    identity = (scope(field), tuple(sorted(bound.items())))
    return identity, (tuple(members), tuple(spells), flags, low(field["player"]))


def _build(members, spells, flags, low_hp):
    """Runs outside the role loop, on tuples of immutable public facts."""
    names = {}
    terms = set()
    for slot, name in sorted(members):
        terms.update((f"{slot}号", _NUMBERS[slot - 1] + "号"))
        if _NAME.fullmatch(name):
            names.setdefault(name, []).append(slot)
            terms.add(name)
    for _, spell, kind in spells:
        terms.add(_KINDS[kind])
        if spell == 4000 and kind == "sorcery":
            terms.update(("辉石魔砾", "Glintstone Pebble"))
    for available, word in zip(flags, ("敌人", "首领", "锁定目标")):
        if available:
            terms.add(word)
    return Lexicon(tuple((name, tuple(group)) for name, group in names.items()),
                   tuple(sorted(slot for slot, _ in members)), tuple(sorted(set(spells))),
                   tuple(sorted(terms)), low_hp)


class Context:
    """One host, one active build, one replaceable snapshot, no ASR contention."""
    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="echo-vocabulary")
        self._task = self._wanted = self._current = None
        self._closed = False

    @property
    def current(self):
        return self._current

    def clear(self):
        # An in-flight worker may still finish. Its version is no longer live.
        self._wanted = self._current = None

    def update(self, field, targets):
        """Called on the host loop. No I/O, task waits or unbounded queue."""
        if self._closed:
            return
        try:
            projected = _project(field, targets)
        except (KeyError, TypeError, ValueError):
            projected = None
        if projected == self._wanted:
            return
        self._current = None
        self._wanted = projected
        if projected is not None and self._task is None:
            self._task = asyncio.create_task(self._refresh())

    async def _refresh(self):
        loop = asyncio.get_running_loop()
        try:
            while self._wanted is not None:
                version = self._wanted
                try:
                    result = await asyncio.wait_for(
                        loop.run_in_executor(self._pool, _build, *version[1]), timeout=.15)
                except (TimeoutError, ValueError, TypeError, RuntimeError):
                    if version is self._wanted:
                        self.clear()
                    continue
                if version is self._wanted:
                    self._current = result
                    return
        finally:
            self._task = None

    async def close(self):
        self._closed = True
        self.clear()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._pool.shutdown(wait=False, cancel_futures=True)


def _fold(text):
    # Only for comparison. Preserve the original transcript and confidence.
    return "".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip("。!")


def _addresses(text):
    return tuple(int(n) if n.isascii() else _NUMBERS.index(n) + 1 for n in _SLOT.findall(text))


def _ambiguous_name(text, vocabulary):
    return sum(len(slots) for name, slots in vocabulary.members
               if text.startswith((_fold(name), "让" + _fold(name)))) > 1


def rank(alternatives, vocabulary):
    """Order real hypotheses for clarification only, never for command rewriting.

    An unresolved disagreement always has a reason, even if a later candidate
    would rank first. A lone transcript or missing score keeps the ASR order.
    """
    if (type(alternatives) is not tuple or not 1 <= len(alternatives) <= 5
            or any(type(row) is not tuple or len(row) != 2 or not printable(row[0], 512)
                   or row[1] is not None and (type(row[1]) not in (float, int)
                                             or not 0 <= row[1] <= 1)
                   for row in alternatives)):
        return Ranked((), "uncertain")
    texts = tuple(_fold(text) for text, _ in alternatives)
    first = texts[0]
    reason = "uncertain" if len(set(texts)) > 1 else None
    if vocabulary is None or any(t.startswith("/") or _PROTECTED.search(t) for t in texts):
        return Ranked(alternatives, reason)

    if _ambiguous_name(first, vocabulary):
        return Ranked(alternatives, "ambiguous_name")
    groups = {_addresses(t) for t in texts}
    if (any(_GROUP.search(t) for t in texts)
            or any(slot not in vocabulary.slots for group in groups for slot in group)
            or len(groups) > 1 and (_addresses(first) or any(len(g) > 1 for g in groups))):
        return Ranked(alternatives, reason)
    if vocabulary.low_hp and _HOMOPHONE.fullmatch(first):
        reason = "possible_heal"
    if len(set(texts)) == 1 or any(c is None for _, c in alternatives):
        return Ranked(alternatives, reason)

    # Context may break a near tie. Never add bonuses to the ASR scores or
    # manufacture new alternatives, even in the presence of a low-HP alert.
    best = max(c for _, c in alternatives)
    terms = tuple(_fold(term) for term in vocabulary.terms)

    def priority(i):
        text, score = texts[i], alternatives[i][1]
        near = best - score <= .080001
        matches = sum(term in text for term in terms) if near else 0
        if near and reason == "possible_heal" and text.endswith("奶我"):
            matches += 1
        return near, matches, score

    order = sorted(range(len(alternatives)), key=priority, reverse=True)
    # A stronger contextual match may refine the question, never the order.
    if _ambiguous_name(texts[order[0]], vocabulary):
        reason = "ambiguous_name"
    return Ranked(tuple(alternatives[i] for i in order), reason)
