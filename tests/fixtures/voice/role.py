"""Test-only isolated stdio provider. Reads one public decision, never expected outcomes."""
import json
import sys
import time


def choose(request):
    view = request["view"]
    text = request["text"]
    if request["source"] == "event" and view["player"]["hp"] * 10 <= view["player"]["max_hp"] * 4:
        return next((a for a in view["actions"] if a["action"] == "recall"), {})
    if text == "说两句" and view["can_speak"]:
        return {"say": "小心前面。等你准备好再走！"}
    if "跟" in text:
        if "绕" in text:
            time.sleep(3)
        for option in view["actions"]:
            if option.get("plan", {}).get("mode") == "follow":
                option["plan"].update(forward_m=-2, right_m=2)
                return option
    if "刚才" in text and view["can_speak"]:
        last = next((e for e in reversed(view["history"]) if e["kind"] == "move" and e["slot"]==2), None)
        return {"say": "我到过你身边。" if last and last["code"]=="arrived"
                else "我没有看到到达的记录。"}
    return {}


for raw in sys.stdin.buffer:
    request = json.loads(raw)
    assert request["kind"] == "decide"
    assert not any(s in raw for s in (b'"task_id"', b'"context"', b'"request_id"', b'"actor_id"'))
    reply = {k:request[k] for k in ("sid","turn","epoch","v")}
    reply.update(kind="reply", intent=choose(request), at_ms=int(time.perf_counter()*1000))
    print(json.dumps(reply), flush=True)
