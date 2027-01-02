"""Provider-owned, opt-in shared history. No access to the game or to private chats."""
from datetime import datetime
import re

from voice_store import Table
from .speech import speakable


VERBS = {"move": "归队", "gesture": "动作", "focus": "选敌", "position": "站位",
         "cast": "施法", "heal": "对玩家施放治疗", "set_rule": "救援规则", "cancel": "取消任务"}
PREFERENCES = {"recall": "归队", "protect": "保护玩家", "heal": "治疗玩家",
               "lock": "集火玩家当前锁定的目标"}
OUTCOMES = {"arrived": "已到达", "animation_finished": "动作已结束",
            "cancelled": "任务已取消", "target_down": "目标已倒下，击倒者未知",
            "resumed": "已恢复自主战斗", "rule_enabled": "已开启自动救援",
            "rule_disabled": "已关闭自动救援",
            "formation_set": "已设定阵位", "formation_cleared": "已解除阵型",
            "effect_observed": "观察到施法效果", "effect_unknown": "施法已结束，效果未知",
            "failed": "未执行成功", "preempted": "任务已中断", "expired": "指令已过期",
            "unknown": "最终效果未知"}
_ASK = re.compile(r"上(?:一)?次|上回|那次|还记得|记不记得|共同经历|复盘|以前我们|配合偏好|我们怎么配合")
_GENERAL = re.compile(r"共同经历|复盘|发生|做过什么|做了什么|干了什么|一起经历|^(?:上次|上回|那次)呢")
_TOPICS = {"move": "归队|回来", "position": "站位|跟随", "cast": "施法", "heal": "治疗|加血|奶我",
           "focus": "锁定|集火|选敌", "gesture": "招手|动作", "set_rule": "救援规则",
           "cancel": "取消任务", "low_hp": "血量|低血|残血|没血"}
_PAST = {"recall": "move", "lock": "focus", "protect": "protect", "heal": "heal"}


def valid_note(note):
    return (type(note) is str and len(note) <= 60 and
            (not note or (speakable(note) == note and not note.startswith(("/", "／")))))


def _valid(row, practice):
    if (row.keys() != {"source", "slots", "verb", "result", "note", "time"}
            or not valid_note(row["note"]) or type(row["time"]) is not str
            or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", row["time"])):
        return False
    slots = row["slots"]
    if row["source"] == "observation":
        return not practice and slots == [] and row["verb"] == "low_hp" and row["result"] == ""
    if (type(slots) is not list or not 1 <= len(slots) <= 10
            or not all(type(s) is int and 1 <= s <= 10 for s in slots)
            or len(slots) != len(set(slots))):
        return False
    verb, result = row["verb"], row["result"]
    if row["source"] == "preference":
        return verb in PREFERENCES and result == ""
    if practice:
        return row["source"] == "preview" and verb in VERBS and result == ""
    return row["source"] == "receipt" and verb in VERBS and result in OUTCOMES and len(slots) == 1


def summary(row):
    if row["source"] == "observation":
        return "当时观察到玩家血量偏低，后续是否脱险未知。"
    slots = "、".join(f"{n}号" for n in row["slots"])
    verb = row["verb"]
    if row["source"] == "preference":
        return f'玩家曾约定让{slots}{PREFERENCES[verb]}，仅记录当时偏好。'
    if row["source"] == "preview":
        return f'试聊时预演了{slots}{VERBS[verb]}，没有进入游戏。'
    return f'当时的游戏回执显示，{slots}{VERBS[verb]}，{OUTCOMES[row["result"]]}。'


def describe(row):
    extra = " 玩家补充「" + row["note"] + "」" if row.get("note") else ""
    return row["time"].replace("T", " ") + " · " + summary(row) + extra


def candidate(source, slots, verb, result=""):
    return dict(source=source, slots=list(slots), verb=verb, result=result, note="",
                time=datetime.now().isoformat(timespec="seconds"))


class Journal:
    """A separate local collection for each console provider, role and rehearsal mode."""
    def __init__(self, folder, practice):
        self.table = Table(folder / "experiences.db", lambda r: _valid(r, practice), 128)

    def save(self, item, note):
        return self.table.add(item | dict(note=note), lambda r: (r["source"], r["slots"], r["verb"],
                                                                r["result"], r["time"]))

    def recall(self, text):
        """Return one relevant historical observation, never an order or an actor ID."""
        if not _ASK.search(text) or re.search(r"别提|别说|不要回忆|不想听|不用回|忘掉|忘记|自言自语", text):
            return None
        topics = {k for k, pattern in _TOPICS.items() if re.search(pattern, text)}
        if "cast" in topics:
            topics.add("heal")
        preference = bool(re.search(r"偏好|配合|约定", text))
        if not topics and not preference and not _GENERAL.search(text):
            return None
        slots = set()
        for n in re.findall(r"(10|[1-9一二三四五六七八九十])号", text):
            slots.add(int(n) if n.isascii() else "一二三四五六七八九十".index(n) + 1)
        for row in reversed(self.table.rows().values()):
            if preference != (row["source"] == "preference"):
                continue
            if slots and not slots.issubset(row["slots"]):
                continue
            verb = _PAST[row["verb"]] if preference else row["verb"]
            if topics and verb not in topics:
                continue
            return dict(source=row["source"], time=row["time"], fact=summary(row), note=row["note"])
