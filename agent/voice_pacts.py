"""Player-approved local shortcuts. Persist semantics only, never a game binding."""
from dataclasses import dataclass
import re

from harness.experience import PREFERENCES, candidate
from voice_store import Table
from .host import scope
from .role import equipped_spells
from .voice_feedback import NUMBERS


_SLOT = rf"(?:第)?(10|[1-9{NUMBERS}])号"
_DRAFT = re.compile(
    rf"(?:{_SLOT}，?)?(?:以后|今后|从现在起)，?我(?:喊|说|叫)"
    rf"(?:「([^」]+)」|“([^”]+)”|([\u3400-\u9fff]{{2,8}}?))(?:的时候|时)?，?"
    rf"(?:{_SLOT}|(你们?|全体|大家))?就(?:让)?(?:{_SLOT}|(你们?|全体|大家))?(?:都)?"
    r"(回来|归队|保护我|掩护我|奶我|治疗我|打这个|集火我锁定的目标)")
_VERB = {"回来": "recall", "归队": "recall", "保护我": "protect", "掩护我": "protect",
         "奶我": "heal", "治疗我": "heal", "打这个": "lock", "集火我锁定的目标": "lock"}
_TOOLS = {"recall": ("recall",), "protect": ("focus", "position"),
          "heal": ("cast",), "lock": ("focus",)}
_RESERVED = re.compile(r"别|不|没|勿|否|如果|假如|要是|万一|可能|刚才|刚刚|上次|说|喊|叫|自言自语|"
                       r"以后|之前|号|确认|同意|撤销|约定|取消|停|暂停|退出|回来|归队|治疗|奶我|"
                       r"保护|掩护|集火|攻击|问|吗|呢|怎么|什么|为何|为什么|能否|是否")


def _plain(text):
    return text.strip().rstrip("。!！").replace(",", "，")


def _valid(row):
    from .voice_host import CHAT, _classify, _short
    if row.keys() != {"phrase", "verb", "slots"}:
        return False
    phrase, slots = row["phrase"], row["slots"]
    return (type(phrase) is str and re.fullmatch(r"[\u3400-\u9fff]{2,8}", phrase)
            and not _RESERVED.search(phrase) and _short(phrase) == _classify(phrase) == CHAT
            and row["verb"] in _TOOLS and type(slots) is list and 1 <= len(slots) <= 10
            and all(type(n) is int and 1 <= n <= 10 for n in slots) and len(set(slots)) == len(slots))


def _parse(match, targets):
    a, word, quoted, bare, b, pronoun, c, after, verb = match.groups()
    named = [int(n) if n.isascii() else NUMBERS.index(n) + 1 for n in (a, b, c) if n]
    if (pronoun and after or named and (pronoun or after) not in (None, "你")
            or not named and (pronoun or after) == "你" and len(targets) != 1):
        return
    row = dict(phrase=word or quoted or bare, verb=_VERB[verb],
               slots=named or [t["slot"] for t in targets])
    if len(named) <= 1 and _valid(row):
        return row


def _pin(row, field, targets):
    """Pin public identities and the usable loadout, never HP, FP or an old enemy."""
    slots, verb = row["slots"], row["verb"]
    tools = tuple(t for t in _TOOLS[verb] if field["abilities"].get(t))
    if not tools or (verb == "lock" and field["perception"] == "party"):
        return None
    party = {a["target"]["slot"]: a for a in field["party"] if a["target"] in targets}
    actors = []
    for n in slots:
        actor = party.get(n)
        if not actor:
            return None
        spells = equipped_spells(actor)
        if verb == "heal" and not any(s["kind"] == "heal" and s["reason"] in ("ready", "no_fp")
                                      for s in spells.values()):
            return None
        equipment = tuple(sorted((s["slot"], sid, s["kind"], s["fp_cost"], s["range_m"])
                                 for sid, s in spells.items()))
        actors.append((n, actor["target"]["actor_id"], equipment))
    return scope(field), tools, tuple(actors)


def _label(row):
    names = "、".join(f"{s}号" for s in row["slots"])
    action = PREFERENCES[row["verb"]]
    if row["verb"] == "protect":
        action += "（有威胁时护卫，否则尝试跟随）"
    return f'完整说「{row["phrase"]}」→ {names}{action}'


@dataclass(frozen=True)
class Binding:
    row: dict
    pin: tuple
    at: int
    key: str = ""


class Pacts:
    def __init__(self, folder, show):
        self.show = show
        self.counter = self.revision = self.serial = 0
        self.recent = {}
        self.active = {}
        self.draft = None
        self.switch(folder)

    def switch(self, folder):
        self.reset()
        self.saved = Table(folder / "pacts.db", _valid, 24)

    def reset(self):
        if self.active or self.draft:
            self.show("unbound", "战况或会话已变化。约定已停用，跨局条目请用 /pacts 查看后重新绑定。")
        self.revision += 1
        self.recent.clear()
        self.active.clear()
        self.draft = None

    def offer(self, source, slots, verb, result=""):
        self.serial += 1
        self.recent[self.serial] = candidate(source, slots, verb, result)
        if len(self.recent) > 16:
            del self.recent[next(iter(self.recent))]

    def record(self, request, row):
        tool = request.tool
        if tool == "cast" and (request.tactic or {}).get("spell", {}).get("aim") == "player":
            tool = "heal"
        state, code = row["state"], row["code"]
        if state in ("running", "accepted"):
            return
        result = (code if state == "completed" else "expired" if code == "deadline"
                  else state if state in ("failed", "preempted") else "unknown")
        self.offer("receipt", [row["target"]["slot"]], tool, result)

    def observe(self, host):
        if self.draft and (host._now() - self.draft.at >= 60000
                           or not self._bound(self.draft, host)):
            self.draft = None
            self.show("expired", "约定草案已过期或队友能力有变化，请重新提出。")
        for phrase, entry in list(self.active.items()):
            if not self._bound(entry, host):
                del self.active[phrase]
                self.revision += 1
                self.show("unbound", f"对象或能力有变化，约定 {entry.key} 已停用。", key=entry.key)

    @staticmethod
    def _bound(entry, host):
        return (host.ready and not host.paused and entry.pin is not None
                and entry.pin == _pin(entry.row, host.field, host.targets))

    @staticmethod
    def _ready(host):
        return (host.ready and not host.paused and host.cursor == host.field["cursor"]
                and host._fresh(host.field["context"], host.observed))

    def classify(self, text):
        phrase = _plain(text)
        draft = _DRAFT.fullmatch(phrase)
        if draft:
            # A quick /agree before the new draft is rendered must never
            # confirm the previous one.
            self.draft = None
        return draft or self.active.get(phrase)

    def authorized(self, host, current):
        entry = current.pact
        return (current.pact_revision == self.revision and current.start_ms >= entry.at
                and self.active.get(entry.row["phrase"]) is entry and self._bound(entry, host))

    def resolve(self, host, current):
        """Run on the writer after event catch-up. Return a bound short order or nothing."""
        entry = current.pact
        if (current.pact_revision != self.revision or not self._ready(host)
                or host._now() - current.final["at_ms"] >= 1900):
            self.show("stale", "约定或战况已变化，这句话未执行。")
            return
        if isinstance(entry, Binding):
            if (not self.authorized(host, current)
                    or entry.pin != _pin(entry.row, current.field, host.targets)):
                self.show("stale", "绑定已变化，这句话未执行。")
                return
            self.show("matched", f"匹配约定 {entry.key}，正在核验当前执行条件。", key=entry.key)
            return entry.row
        self.draft = None
        row = _parse(entry, host.targets)
        if not row:
            self.show("invalid", "请用 2 至 8 个汉字作口令，避开指令、疑问、否定和多个点名。")
            return
        pin = _pin(row, host.field, host.targets)
        if not pin or pin != _pin(row, current.field, host.targets):
            self.show("unavailable", "目标未授权或能力不匹配，无法建立这项约定。")
            return
        if row["phrase"] in self.active:
            self.show("conflict", "这个口令已有约定，请先用 /pacts 查看并撤销。")
            return
        self.draft = Binding(row, pin, host._now())
        self.show("draft", "约定草案 · " + _label(row) +
                  "。只认文字和按键语音，直接指令优先。60 秒内输入 /agree 仅本场生效，"
                  "/agree keep 保存供跨局重绑，/revoke 放弃草案。生效后用 /revoke 编号 撤销。",
                  slots=row["slots"], verb=row["verb"])

    def manage(self, host, action, arg):
        self.observe(host)
        if action == "/pacts" and not arg:
            items = {e.key: e.row for e in self.active.values()}
            active = set(items)
            items.update({str(k): row for k, row in self.saved.rows().items()})
            lines = []
            if self.draft:
                lines.append("待确认 · " + _label(self.draft.row) + " · /agree 或 /agree keep")
            for key, row in items.items():
                state = ("本场有效" if key.startswith("t") else "已保存，本场有效") if key in active else "待重绑"
                lines.append(f"{key} · {state} · {_label(row)} · " +
                             ("" if key in active else f"/bind {key} · ") + f"/revoke {key}")
            self.show("pacts", "\n".join(lines) or "当前没有约定。", count=len(items), active=len(active))
            return
        if action == "/revoke" and not arg:
            self.draft = None
            self.revision += 1
            self.show("discarded", "已放弃草案。撤销已生效的约定请指定编号。")
            return
        if action == "/revoke" and re.fullmatch(r"t?[1-9]\d{0,8}", arg):
            present = next((p for p, e in self.active.items() if e.key == arg), None)
            if present:
                del self.active[present]
                self.revision += 1
            if (not arg.startswith("t") and self.saved.change(int(arg))) or present:
                self.show("revoked", f"已撤销约定 {arg}。已发出的任务如需停止，请另说「停」。", key=arg)
            else:
                self.show("missing", "找不到该约定。")
            return
        if not self._ready(host):
            self.show("stale", "请等到当前队友已授权且战况更新，再确认或绑定。")
            return
        if action == "/agree" and arg in ("", "keep"):
            if not self.draft:
                self.show("missing", "没有可确认的草案。")
                return
            row = self.draft.row
            key = None
        elif action == "/bind" and re.fullmatch(r"[1-9]\d{0,8}", arg):
            row, key = self.saved.rows().get(int(arg)), arg
            if not row:
                self.show("missing", "找不到该跨局约定。")
                return
        else:
            raise ValueError("invalid pact command")
        pin = _pin(row, host.field, host.targets)
        if not pin:
            self.show("unavailable", "当前目标或能力不符合约定，未绑定。")
            return
        if row["phrase"] in self.active or len(self.active) >= 24:
            self.show("conflict", "口令已占用或已达 24 条上限。")
            return
        if key is None:
            if arg == "keep":
                saved = self.saved.add(row, lambda r: r["phrase"])
                if not saved:
                    self.show("conflict", "已保存同名口令或已达上限，请先用 /pacts 检查。")
                    return
                key = str(saved)
            else:
                self.counter += 1
                key = f"t{self.counter}"
        self.draft = None
        self.active[row["phrase"]] = Binding(row, pin, host._now(), key)
        self.revision += 1
        self.offer("preference", row["slots"], row["verb"])
        duration = "仅本场有效" if key.startswith("t") else "已保存，换场后须 /bind " + key
        self.show("bound", f"约定 {key} · {_label(row)} · {duration} · /revoke {key}", key=key)
