"""Two fictional, offline game roles. A standalone stdio peer, no project imports."""
import json
import re
import sys
from time import perf_counter


VERSION = "echo-console/1"
LINES = {
    "scout": dict(hello="队长，我是小岚。今天也一起探路吧！",
                  first="队长，这一趟咱们是头一回说话呀。", again="当然记得呀，队长！",
                  low="队长，小心！先缓口气。", chat="队长，我听着呢。"),
    "guard": dict(hello="指挥官，岩舟在此。请指明方向。",
                  first="指挥官，这是我们本次首次交谈。", again="记得，指挥官。",
                  low="指挥官，血量偏低。注意防守。", chat="指挥官，请讲。"),
}


def decide(request, role, talk, met, experience=None):
    view = request["view"]
    lines = LINES[role]
    actions = view["actions"]

    def say(key):
        if not view["can_speak"] or talk == "A":
            return {}
        line = lines[key]
        if key == "hello" and (name := re.match(r"你的名字是「([\u3400-\u9fffA-Za-z]{2,16})」。", view.get("persona", ""))):
            line = line.replace("小岚" if role == "scout" else "岩舟", name[1])
        return {"say": line}

    if request["source"] == "event":
        hp, maximum = view["player"]["hp"], view["player"]["max_hp"]
        if not (hp and maximum and 0 < hp * 10 <= maximum * 4):
            return {}
        if view["mode"] == "C" or view["goal"] == "protect":
            for action in actions:
                if action["action"] == "cast" and action["spell"]["aim"] == "player":
                    return action
            if {"action": "recall"} in actions:
                return {"action": "recall"}
        return say("low")

    text = re.sub(r"[\s，,。！!？?]", "", request["text"])
    if request["source"] != "player" or re.search("不用回答|别回答|自言自语|不用回我", text):
        return {}
    for action in actions:
        if (action.get("expression", {}).get("name") == "beckon"
                and re.fullmatch(r"(?:第?(?:10|[1-9一二三四五六七八九十])号)?你?(?:做个招手动作|招手)", text)):
            return action
        if (action.get("plan", {}).get("mode") == "follow"
                and re.fullmatch(r"(?:我要引怪)?你?在我右后方隔[三3]米跟着我?", text)):
            return action | dict(plan=action["plan"] | dict(forward_m=-2, right_m=2))
        if action.get("plan", {}).get("mode") in ("follow", "once", "hold") and len(actions) == 1:
            return action
    if actions:
        return {}
    if experience and view["can_speak"] and talk != "A":
        note = experience["note"]
        return {"say": experience["fact"] + (f"你补充过「{note}」。" if note else "")}
    if "记得我吗" in text:
        return say("again" if met else "first")
    return say("hello" if text in ("你是谁", "打个招呼", "你好", "介绍一下自己") else "chat")


def run():
    rx = tx = turn = 0
    binding = None
    experience = None
    met = False
    for line in sys.stdin.buffer:
        msg = json.loads(line)
        if msg["v"] != VERSION or msg["seq"] != rx + 1:
            return
        rx += 1
        kind, data = msg["kind"], msg["data"]
        if not binding:
            if kind != "open" or data["role"] not in LINES:
                return
            binding, link = data, msg["link"]
            reply, body = "ready", dict(role=data["role"], panel=data["panel"])
            if not data["panel"]:
                body["experiences"] = True
        elif link != msg["link"] or kind == "close":
            return
        elif kind in ("cancel", "event"):
            if kind == "cancel" or data["name"] == "memory_reset":
                experience = None
            elif data["name"] == "experience" and not binding["panel"]:
                experience = data["detail"]
            continue
        elif kind == "decide" and not binding["panel"]:
            if (data["sid"] != binding["sid"] or data["epoch"] != binding["epoch"]
                    or data["turn"] <= turn):
                return
            turn = data["turn"]
            if experience and experience["turn"] != turn:
                return
            intent = decide(data, binding["role"], binding["talk"], met, experience)
            experience = None
            met = met or "say" in intent and data["source"] == "player"
            reply = "reply"
            body = dict(v=data["v"], kind=reply, sid=data["sid"], epoch=data["epoch"], turn=turn,
                        at_ms=int(perf_counter() * 1000), intent=intent)
        else:
            return
        tx += 1
        print(json.dumps(dict(v=VERSION, link=link, seq=tx, kind=reply, data=body)), flush=True)


if __name__ == "__main__":
    run()
