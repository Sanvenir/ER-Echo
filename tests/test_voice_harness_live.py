"""Explicitly opt in with python -B -m unittest ... and ECHO_LIVE_ACP=dsh or mcode."""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import unittest

from harness import create_provider
import voice_contract as vc


def request(turn, case):
    messages = json.loads((Path(__file__).parent / "fixtures/voice/messages.json").read_text("utf-8"))
    base = next(m for m in messages if m["kind"] == "decide")
    view = base["view"]
    text, source = base["text"], "player"
    if case == "follow":
        for mode in ("hold", "once"):
            other = deepcopy(view["actions"][-1])
            other["plan"]["mode"] = mode
            view["actions"].insert(1, other)
    elif case == "ten":
        for slot in range(3, 11):
            view["party"].append(dict(view["party"][0], slot=slot))
        view["actions"] = [view["actions"][-1]]
    elif case in ("review", "group"):
        view["actions"] = []
        source = "review"
        text = "刚才治疗怎么样？"
        view["result"] = [dict(slot=2, kind="cast", code="no_fp")]
        if case == "group":
            view["slots"] = [1, 2]
            view["result"].insert(0, dict(slot=1, kind="cast", code="effect_observed"))
            text = "刚才一号和二号分别治上了吗？"
    elif case == "change":
        text = "算了，回来"
    elif case in ("danger", "quiet", "manual"):
        source, text = "event", ""
        if case != "manual":
            view["mode"] = "C"
        else:
            view["actions"] = []
        if case != "quiet":
            view["player"]["hp"] = 90
            view["events"] = ["player_low_hp"]
        else:
            for a in view["party"]:
                a["action"] = "idle"
    else:
        raise ValueError("unknown synthetic input")
    return vc.event("decide", "demo", turn, int(case == "group"), source=source, text=text,
                    view=view, budget_ms=12000)


@unittest.skipUnless(os.getenv("ECHO_LIVE_ACP") in ("dsh", "mcode"), "opt-in vendor replay")
class Live(unittest.IsolatedAsyncioTestCase):
    async def test_synthetic(self):
        kind = os.environ["ECHO_LIVE_ACP"]
        provider = create_provider(kind, argv=json.loads(os.getenv("ECHO_LIVE_ARGV", "null")))
        self.addAsyncCleanup(provider.aclose)
        await provider.warmup()
        print(kind, "warmup", provider.last_stats, flush=True)
        for turn, case in enumerate(("follow", "ten", "review", "danger", "quiet", "manual",
                                     "interrupt", "change", "group"), 1):
            with self.subTest(case=case):
                if case == "interrupt":
                    task = asyncio.create_task(provider(request(turn, "follow")))
                    await asyncio.sleep(0.1)
                    start = vc.now_ms()
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    print(kind, "cancel_ms", vc.now_ms() - start, flush=True)
                    continue
                req = request(turn, case)
                reply = await provider(req)
                intent = vc.accept(req, reply)
                print(kind, case, intent, provider.last_stats, flush=True)
                self.assertFalse(provider.last_stats.get("denied"))
                self.assertFalse(provider.last_stats.get("tool_calls"))
                if case in ("follow", "ten"):
                    self.assertEqual(intent["action"], "position")
                    plan = intent["plan"]
                    self.assertEqual((plan["mode"], plan["forward_m"], plan["right_m"]),
                                     ("follow", -2, 2))
                elif case in ("review", "group"):
                    self.assertRegex(intent["say"], r"蓝|法力|FP|魔力")
                    if case == "group":
                        self.assertRegex(intent["say"], r"一|1")
                        self.assertRegex(intent["say"], r"二|2")
                elif case == "manual":
                    self.assertLessEqual(set(intent), {"say"})
                elif case == "quiet":
                    self.assertEqual(intent, {})
                elif case in ("danger", "change"):
                    self.assertEqual(vc.split_intent(intent)[0], {"action": "recall"})
