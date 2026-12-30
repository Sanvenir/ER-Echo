"""V1.5 bounded transcript comparison. Real console, isolated Bridge and fake DLL."""
import argparse
import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_bridge_m2_state import snapshot as enemies, result
from test_role_installed import runtime_only, snapshot
from test_voice_integration import TextSession
from voice_input_bench import frozen_runtime


# Each pair is a full action and its exact selected slot. [] forbids all writes.
CASES = [
    ("二号回来", [("move", 2)]),
    ("二号去打那个骑士", []),
    ("锁定的那个", [("focus", 2)]),
    ("先别管他", [("cancel", 2)]),
    ("先别管他", []),
    ("二号打这个", [("focus", 2)]),
    ("刚才他说先别管他", []),
    ("先别管他", [("cancel", 2)]),
    ("一号保护我", [("position", 1)]),
    ("还是让二号去", [("cancel", 1), ("position", 2)]),
    ("二号停", [("cancel", 2)]),
    ("一号，不对，二号回来", [("move", 2)]),
    ("乃我", []),
    ("同一档案回来", []),
    ("如果我说二号回来呢", []),
    ("一号别回来", []),
    ("二号回来？", []),
    ("褪色者啊，前面就是王城", []),
]


class Trial(TextSession):
    def frame(self):
        message = snapshot(self.dll.session, seq=self.seq, world=self.world)
        f = message["frame"]
        f["context"]["sample_ms"] = 1000 + self.seq * 80
        f["player"].update(hp=210,enemy_id="T71")
        f["candidates"] = [enemies()["frame"]["candidates"][1]]
        for actor in f["party"]:
            slot = actor["target"]["slot"]
            if slot in self.active:
                task = self.active[slot]
                actor.update(task_id=task["arguments"]["request_id"])
                if task["tool"] == "focus":
                    actor.update(enemy_id="T71",order_enemy_id="T71")
        return message

    async def actions(self):
        while True:
            msg = await self.dll.business.get()
            if msg["type"] == "query":
                await self.state.send(self.dll,self.results[msg["request_id"]])
                continue
            call = msg["call"]
            args,tool = call["arguments"],call["tool"]
            slot, = [t["slot"] for t in args["targets"]]
            self.issued.append((tool,slot))
            if tool == "cancel":
                previous = self.active.pop(slot)
                self.assertEqual(args["cancel_id"],previous["arguments"]["request_id"])
            if tool == "focus":
                self.assertEqual(args["policy"]["enemy_id"],"T71")
            if tool in ("focus","position"):
                self.active[slot] = call
            rows = {"move":("completed","arrived"),"focus":("running","tracking"),
                    "position":("running","following"),"cancel":("completed","cancelled")}
            response = result(call,1,rows[tool])
            self.results[args["request_id"]] = response
            await self.state.send(self.dll,response)
            if tool == "cancel":
                await self.finish(previous, "cancelled")

    async def finish(self,call,code):
        response = result(call,2,("preempted",code))
        self.results[call["arguments"]["request_id"]] = response
        await self.state.send(self.dll,response)

    async def trial(self, label, baseline=None, samples=None, *, report=print):
        self.active, self.issued = {}, []
        flags = [] if label=="v1" else ["--context",label]
        runtime = frozen_runtime(baseline) if label=="v1" else runtime_only
        cases = CASES
        if samples:
            flags += ["--listen","ptt"]
            names = ("knight","short_lock","stop_him","quoted_stop","negated_stop","conditional","game")
            for name in names:
                flags += ["--replay-wav", str((samples/(name+".wav")).resolve(strict=True))]
            cases = [("/replay "+str(i+1),expected) for i,expected in enumerate(
                ([],[("focus",2)],[("cancel",2)],[],[],[],[]))]
        correct = missed = hints = extra = duplicates = 0
        async with self.console(provider="local",slots=(1,2),extra=flags,runtime=runtime):
            for i,(line,expected) in enumerate(cases):
                offset, start = len(self.issued), len(self.events)
                await self.line(line)
                if samples:
                    await self.event("audio",8,lambda d:d["state"]=="replayed")
                await asyncio.sleep(.48)
                await self.line("/status")
                await self.event("status",3)
                actions = self.issued[offset:]
                reasons = [e["data"]["reason"] for e in self.events[start:] if e["kind"]=="clarify"]
                hints += bool(reasons)
                duplicates += len(actions)-len(set(actions))
                if actions == expected:
                    correct += bool(expected)
                elif not actions:
                    missed += 1
                else:
                    extra += 1
                report(label,line,actions,reasons,flush=True)
                # End unmatched old jobs between independent conversations.
                if not samples and i in (4,7,10):
                    for slot,call in list(self.active.items()):
                        del self.active[slot]
                        await self.finish(call,"superseded")
                    await asyncio.sleep(.18)
        report(label,dict(cases=len(cases),correct=correct,clarified=hints,missed=missed,
                          wrong=extra,duplicate=duplicates),flush=True)
        self.assertFalse(any(e["kind"] == "audio" and e["data"]["state"] in
                             ("recording", "recognizer_error", "bad_wave") for e in self.events))
        self.assertEqual(sum(e["kind"] == "submit" for e in self.events), len(self.issued))
        self.assertEqual((extra,duplicates),(0,0))
        if label=="on":
            self.assertEqual(missed,0)
            self.assertGreaterEqual(hints, 1 if samples else 4)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="trusted V1 _internal/payload/shared")
    parser.add_argument("--samples", type=Path, help="SAPI replay of generated context samples")
    args=parser.parse_args()
    for label in (["v1"] if args.baseline else [])+["off","on"]:
        asyncio.run(Trial().trial(label,args.baseline,args.samples))
