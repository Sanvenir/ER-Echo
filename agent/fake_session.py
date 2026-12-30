"""Isolated stdin/stdout tool for the recall demo. No game access or model logic."""
import json
from pathlib import Path
import sys


def serve():
    pairs = json.loads(Path("public.json").read_text("utf-8"))
    high, low = [reply for call, reply in pairs if call["tool"] == "get_battlefield"]
    low_page, result_page = [reply for call, reply in pairs if call["tool"] == "wait_events"]
    move, ack = next(item for item in pairs if item[0]["tool"] == "move")
    arrived = next(reply for call, reply in pairs
                   if call["tool"] == "get_actor" and "request_id" in call["arguments"])
    field = high
    request_id = None
    for line in sys.stdin.buffer:
        call = json.loads(line)
        tool, args = call["tool"], call["arguments"]
        if tool == "get_battlefield":
            reply = field
        elif tool == "wait_events":
            if args["after"] == 0:
                field, reply = low, low_page
            elif args["after"] == 1 and request_id:
                reply = result_page
                reply["data"]["events"][0]["request_id"] = request_id
                # This post-action view is R-authored synthetic data. The shared
                # public tape contains an arrival receipt but no final snapshot.
                after = json.loads(json.dumps(low["data"]))
                after["context"].update(snapshot_seq=11, sample_ms=11000)
                after["cursor"] = 2
                actor = next(a for a in after["party"] if a["target"]["slot"] == 2)
                actor.update(distance_m=2.8, pos={"x": 2.8, "y": 0, "z": 0})
                field = {"ok": True, "data": after}
            else:
                reply = {"ok": True, "data": dict(session_id=args["session_id"],
                         world_id=args["world_id"], cursor=args["after"], gap=False, events=[])}
        elif tool == "move" and not request_id and field == low:
            if args != dict(move["arguments"], request_id=args["request_id"]):
                raise ValueError("expected the public recall call")
            request_id = args["request_id"]
            ack["data"]["request_id"] = request_id
            reply = ack
        elif tool == "get_actor" and request_id and args == {"request_id": request_id}:
            arrived["data"]["request_id"] = request_id
            reply = arrived
        else:
            reply = {"ok": False, "code": "unsupported"}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    serve()
