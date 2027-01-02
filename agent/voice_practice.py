"""Disconnected role rehearsal. This module has no client or game transport."""
import asyncio
from time import perf_counter

from .voice_host import VoiceHost


class Practice:
    """An idle scene, intentionally without a game writer or any receipts."""
    def __init__(self, slot=1):
        self.frame = 0
        self.slot = slot

    async def __call__(self, tool, **args):
        if tool == "wait_events":
            await asyncio.sleep(min(50, args["timeout_ms"])/1000)
            return dict(ok=True, data=dict(session_id="rehearsal", world_id="W1",
                                           cursor=0, gap=False, events=[]))
        if tool != "get_battlefield":
            raise ValueError("no game tools in rehearsal")
        self.frame += 1
        actor = dict(slot=self.slot, actor_id=f"A{self.slot}")
        player = dict(hp=100, max_hp=100, fp=60, max_fp=60, action="idle", enemy_id=None)
        return dict(ok=True, data=dict(
            context=dict(session_id="rehearsal", world_id="W1", controller_id="preview", control_seq=1,
                         snapshot_seq=self.frame, sample_ms=int(perf_counter()*1000)),
            cursor=0, perception="shared", control="ready", grants=[actor], contacts=[],
            player=player, party=[dict(player, target=actor, name="队友", task_id=None,
                                       distance_m=2, spells=[], exclusive=True, combat_order="free")],
            abilities=dict(cancel=True, recall=True, position=True, formation=True, gesture_ids=[23],
                           focus=False, cast=False, set_rule=False)))


class PracticeHost(VoiceHost):
    async def _send(self, intent, context, observed=None):
        # Called *after* the ordinary scope, origin, direction and freshness
        # checks. Never insert a pending request or fabricate a success.
        slots = intent.get("slots", [t["slot"] for t in self.targets])
        self.emit("preview", dict(action=intent["action"], slots=slots, plan=intent.get("plan")))
        if self.pacts:
            verb = "move" if intent["action"] == "recall" else intent["action"]
            self.pacts.offer("preview", slots, verb)
        return True

    async def _autonomous(self):
        # A static example is never evidence of a new encounter.
        self.events.clear()


def describe(data):
    slots = "、".join(f"{n}号" for n in data["slots"])
    plan = data["plan"]
    if not plan:
        return slots + " " + {"recall": "归队", "gesture": "招手"}.get(data["action"], "动作")
    mode = {"once": "移动", "follow": "跟随", "hold": "驻守", "formation": "保持阵位", "scout": "向前探路",
            "disband": "解除阵位", "cease": "停手", "retreat": "撤退", "resume": "恢复战斗"}[plan["mode"]]
    parts = [slots, mode]
    for axis, pos, neg in (("forward_m", "前", "后"), ("right_m", "右", "左")):
        n = plan[axis]
        if n:
            parts.append(f"{pos if n > 0 else neg}方{abs(n)}米")
    return " ".join(parts)
