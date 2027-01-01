"""Stand-alone ACP peer exercises framing, isolation, denial and cancellation races."""
import asyncio
from copy import deepcopy
import json
import sys
import unittest

from agent.role import focus
from harness import create_provider
from harness._acp import prompt, resolve
from test_voice_harness import decide
import voice_contract as vc


PEER = r'''
import json, os, sys, time
from pathlib import Path
kind=sys.argv[1]
def flag(key):
    return sys.argv[sys.argv.index(key)+1]
if kind=="dsh":
    overlay={s["id"]:s for s in json.loads(Path(flag("--patch")).read_text())}
    assert overlay["tool-registry-native"]["config"]["allow"]==[]
    assert not overlay["system-prompt"]["config"]["includeRuntimeContext"]
    assert overlay["tool-registry-ptc"]["disabled"]
    assert os.environ["DSH_PERMISSION_MODE"]=="read-only"
else:
    cfg=json.loads(Path(flag("--config")).read_text())
    assert "--no-ptc" in sys.argv and cfg["agents"]["default"]["tools"]==[]
    assert cfg["agents"]["default"]["builtinTools"]==[]
    assert not cfg["memory"]["enabled"] and not cfg["askUser"]["enabled"]
    assert cfg["permissionMode"]=="default"
assert not os.listdir(".")
def read():
    return json.loads(sys.stdin.buffer.readline())
def emit(**kw):
    print(json.dumps(dict(jsonrpc="2.0",**kw)),flush=True)
def update(kind,text="",session=None):
    emit(method="session/update",params=dict(sessionId=session or sid,
         update=dict(sessionUpdate=kind,content=dict(type="text",text=text))))
def config():
    options=[dict(id="model",currentValue=model,options=[{"options":[dict(value="synthetic")]}]),
             dict(id="reasoning_effort",currentValue=effort,options=[dict(value="off")])]
    return dict(configOptions=options)
serial=0
turn=0
old=None
workspaces=set()
while True:
    msg=read()
    p=msg["params"]
    method=msg["method"]
    if method=="initialize":
        assert p["clientCapabilities"]=={}
        emit(id=msg["id"],result=dict(protocolVersion=1,agentCapabilities={"sessionCapabilities":{"close":{}}}))
    elif method=="session/new":
        assert p["mcpServers"]==[] and os.listdir(p["cwd"])==[] and p["cwd"] not in workspaces
        workspaces.add(p["cwd"])
        serial+=1
        sid="server-"+str(serial)
        turn=0
        model="normal"
        effort="high"
        emit(id=msg["id"],result=dict(sessionId=sid,**config()))
    elif method=="session/set_config_option":
        if p["configId"]=="reasoning_effort":
            effort=p["value"]
        else:
            model=p["value"]
        emit(id=msg["id"],result=config())
    elif method=="session/cancel":
        assert "id" not in msg
        closing=p["sessionId"]
    elif method=="session/close":
        assert closing==p["sessionId"]
        emit(id=msg["id"],result={})
    elif method=="session/prompt":
        assert model=="synthetic" and effort=="off" and p["sessionId"]==sid
        assert len(p["prompt"])==1
        text=p["prompt"][0]["text"]
        assert not text.startswith("/") and "@" not in text and "private_id" not in text
        data=json.loads(text.splitlines()[-1])
        if "picks" in data:
            assert data["source"]=="player" and len(data["view"]["slots"])==1
            assert set(data)=={"source","text","view","picks"}
            assert data["picks"] and all(isinstance(k,str) and isinstance(v,str)
                                         for k,v in data["picks"].items())
        else:
            assert set(data)=={"source","text","view"}
        case=data["text"]
        turn+=1
        if old:
            session,identifier=old
            update("agent_message_chunk",'{"action":"recall"}',session)
            emit(id=identifier,result={"stopReason":"end_turn"})
            old=None
        if case=="wait":
            update("agent_message_chunk",'{"action":')
            old=(sid,msg["id"])
            continue
        if case=="request":
            emit(method="session/request_permission",id="perm",params=dict(sessionId=sid,options=[]))
            reply=read()
            assert reply["id"]=="perm" and reply["result"]=={"outcome":{"outcome":"cancelled"}}
            for key in ("fs/read_text_file","terminal/create","fs/write_text_file"):
                emit(method=key,id=999,params={})
                reply=read()
                assert reply["id"]==999 and reply["error"]["code"]==-32601
        if case=="error":
            emit(id=msg["id"],error={"code":-32000,"message":"private_id"})
            continue
        if case=="noise":
            print("forbidden stdout",flush=True)
            continue
        if case=="tool":
            update("tool_call")
            continue
        if case=="wrong":
            update("agent_message_chunk","{}","someone-else")
            continue
        if case=="oversize":
            update("agent_message_chunk","x"*300000)
            continue
        update("agent_thought_chunk",'{"action":"recall"}')
        raw={"extra":'{}{}',"fenced":"~~~{}~~~","duplicate":'{"say":"1","say":"2"}',
             "illegal":'{"action":"cancel"}',"nan":'{"say":NaN}',"multiline":'{\n}'}.get(
             case,json.dumps(dict(say="%d.%d"%(serial,turn))))
        if case.startswith("chat-"):
            assert "actions" not in text and "E123" not in text
            raw=json.dumps({"chat-leak":{"say":"本轮 actions 为空，无法攻击。"},
                            "chat-id":{"say":"看到敌人 E123 了。"},
                            "chat-clarify":{"say":"你指的是左边那个吗？"},
                            "chat-fresh":{"say":"看见了，就在你右边。"},
                            "chat-forged":{"action":"recall"}}.get(case,{}))
        if case=="choose-lock":
            raw=json.dumps(dict(pick=next(k for k,v in data["picks"].items() if "锁定" in v)))
        update("agent_message_chunk",raw[:3])
        update("agent_message_chunk",raw[3:])
        emit(id=msg["id"],result={"stopReason":"cancelled" if case=="cancelled" else "end_turn",
                                   "usage":{"inputTokens":20,"private":"hidden"}})
'''


def locked(turn, text):
    request = decide(turn, text)
    view = request["view"]
    view["player"]["enemy_id"] = view["party"][1]["enemy_id"] = "E123"
    view["contacts"] = [dict(enemy_id="E123", distance_m=8, bearing_deg=90,
                             attacking=0, source="player_lock")]
    view["actions"] = []
    return vc.validate(request)


class Projection(unittest.TestCase):
    def test_chat_only_hides_handles_and_choices_without_changing_the_contract(self):
        request = locked(1, "二号，你能看到我锁定的敌人吗？")
        original = deepcopy(request)
        text = prompt(request)
        data = json.loads(text.splitlines()[-1])
        self.assertNotIn("actions", text)
        self.assertNotIn("E123", text)
        self.assertNotIn("enemy_id", text)
        self.assertNotIn('"action":"recall"', text)
        self.assertIn("只对话", text)
        self.assertEqual(request, original)
        self.assertEqual(data["text"], original["text"])
        for key in ("persona", "slots", "can_speak", "history", "result"):
            self.assertEqual(data["view"][key], original["view"][key])
        contact, = data["view"]["contacts"]
        self.assertEqual(contact["targeted_by"], ["玩家", "2号"])
        self.assertEqual((contact["source"], contact["distance_m"]), ("player_lock", 8))

    def test_single_player_shortcut_is_exact_and_scoped_to_one_invitation(self):
        req = locked(5, "替我打一下瞄着的那个。")
        target = focus("force", "E123")
        req["view"]["actions"] = [dict(action="recall"), target]
        data = json.loads(prompt(vc.validate(req)).splitlines()[-1])
        pick, = [key for key, label in data["picks"].items() if "锁定" in label]
        raw = {"pick": pick, "say": "我来对付它。"}
        obj = resolve(req, raw)
        self.assertEqual(obj, target | {"say": raw["say"]})
        self.assertEqual(vc.accept(req, vc.respond(req, obj)), obj)
        for invalid in (raw | {"slots": [2]}, raw | {"action": "recall"}, {"pick": True},
                        {"pick": "other"}, raw | {"policy": target["policy"]}):
            with self.assertRaises(ValueError):
                resolve(req, invalid)
        for update in ({"turn": 6}, {"view": req["view"] | {"slots": [1, 2]}},
                       {"view": req["view"] | {"actions": []}}, {"source": "event"}):
            with self.assertRaises(ValueError):
                resolve(req | update, raw)

    def test_choice_turn_remains_optional_and_preserves_all_candidates(self):
        request = locked(2, "他说让我打这个。")
        request["view"]["actions"] = [*decide()["view"]["actions"], focus("force", "E123")]
        text = prompt(vc.validate(request))
        self.assertEqual(json.loads(text.splitlines()[-1])["view"], request["view"])
        self.assertIn("只有明确", text)
        self.assertIn("否定、转述、提问、假设、闲聊都不行动", text)
        self.assertNotIn("必须输出 position", text)
        self.assertIn("合距最多10米", text)
        self.assertNotIn("actions 为空", text)

    def test_only_offer_action_with_acknowledgement_when_speech_is_enabled(self):
        request = decide(1, "二号，快回来！")
        text = prompt(vc.validate(request))
        self.assertIn('{"action":"recall","say":"我这就来。"}', text)
        self.assertIn("say 与 action 或 orders 同级", text)
        self.assertIn("必须在本轮返回对应动作", text)
        self.assertIn("没有同时下令时，不能承诺行动", text)
        self.assertIn("由游戏回执报告", text)
        self.assertNotIn("不加 say", text)
        request["view"]["can_speak"] = False
        muted = prompt(vc.validate(request))
        self.assertIn("本轮禁言", muted)
        self.assertNotIn("我这就来。", muted)
        self.assertEqual(json.loads(muted.splitlines()[-1])["view"], request["view"])
        request["view"]["can_speak"] = True
        request["view"]["actions"] = request["view"]["actions"][1:]
        self.assertNotIn('"action":"recall"', prompt(vc.validate(request)))

    def test_review_preserves_evidence_and_events_are_distinct_from_player_requests(self):
        request = locked(3, "你刚才治好我了吗？")
        request["source"] = "review"
        request["view"]["result"] = [dict(slot=2, kind="cast", code="effect_unknown")]
        text = prompt(vc.validate(request))
        self.assertIn("只复盘", text)
        self.assertNotIn("actions", text)
        self.assertEqual(json.loads(text.splitlines()[-1])["view"]["result"], request["view"]["result"])
        request.update(source="event", text="")
        self.assertNotIn("actions", prompt(vc.validate(request)))
        request["view"].update(mode="C", actions=[{"action": "recall"}])
        text = prompt(vc.validate(request))
        self.assertIn("自主支援", text)
        self.assertNotIn("只复盘", text)


class Protocol(unittest.IsolatedAsyncioTestCase):
    def peer(self, kind="dsh"):
        p = create_provider(kind, argv=[sys.executable, "-B", "-c", PEER, kind], model="synthetic")
        self.addAsyncCleanup(p.aclose)
        return p

    async def test_permission_denial_and_prompt_projection(self):
        for kind in ("dsh", "mcode"):
            p = self.peer(kind)
            await p.warmup()
            req = decide(1, "request", sid="private_id")
            self.assertEqual(vc.accept(req, await p(req)), {"say": "1.1"})
            self.assertEqual(p.last_stats["denied"], 1)
            self.assertEqual(p.last_stats["inputTokens"], 20)
            self.assertNotIn("hidden", json.dumps(p.last_stats))
            self.assertLessEqual(p.last_stats["first_text_ms"], p.last_stats["intent_ms"])
            req = decide(2, "/tell @mention", sid="private_id")
            self.assertEqual(vc.accept(req, await p(req)), {"say": "1.2"})
            self.assertNotIn("denied", p.last_stats)

    async def test_context_change_replaces_process(self):
        p = self.peer()
        for i, (sid, epoch) in enumerate((("a", 0), ("b", 0), ("b", 1)), 1):
            old = p.child
            req = decide(i, sid=sid, epoch=epoch)
            self.assertEqual(vc.accept(req, await p(req)), {"say": "1.1"})
            self.assertIsNot(old, p.child)

    async def test_repeated_leaks_never_reach_speech_or_replace_the_next_turn(self):
        for kind in ("dsh", "mcode"):
            p = self.peer(kind)
            await p.warmup()
            session = p.acp
            attack = focus("force", "E123")
            cases = (("chat-leak", {}), ("chat-leak", {}), ("chat-id", {}), ("chat-quiet", {}),
                     ("chat-clarify", {"say": "你指的是左边那个吗？"}), ("choose-lock", attack),
                     ("chat-fresh", {"say": "看见了，就在你右边。"}))
            for i, (case, expected) in enumerate(cases, 1):
                with self.subTest(kind=kind, case=case):
                    request = locked(i, case)
                    if case == "choose-lock":
                        request["view"]["actions"] = [{"action": "recall"}, attack]
                    self.assertEqual(vc.accept(request, await p(request)), expected)
                    self.assertEqual(bool(p.last_stats.get("speech_filtered")), case in ("chat-leak", "chat-id"))
                    self.assertIs(p.acp, session)
                    self.assertEqual(session.messages, [])
            with self.assertRaises(ValueError):
                await p(locked(len(cases) + 1, "chat-forged"))

    async def test_late_chunks_and_results_after_cancel_and_timeout(self):
        p = self.peer("mcode")
        await p.warmup()
        child = p.child
        task = asyncio.create_task(p(decide(1, "wait")))
        async with asyncio.timeout(2):
            while "first_text_ms" not in p.last_stats:
                await asyncio.sleep(.005)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual((await p(decide(2)))["intent"], {"say": "2.1"})
        with self.assertRaises(TimeoutError):
            await p(decide(3, "wait", budget=100))
        self.assertEqual((await p(decide(4)))["intent"], {"say": "3.1"})
        self.assertIs(p.child, child)

    async def test_fail_closed_on_bad_stream(self):
        p = self.peer()
        for i, case in enumerate(("noise", "extra", "duplicate", "multiline", "nan", "fenced",
                                  "wrong", "cancelled", "oversize", "illegal", "tool", "error"), 1):
            with self.subTest(case=case):
                with self.assertRaises((OSError, ValueError)) as failure:
                    await p(decide(i, case))
                self.assertNotIsInstance(failure.exception, TimeoutError)
                self.assertNotIn("private_id", str(failure.exception))
                self.assertIsNone(p.child)
                if case == "tool":
                    self.assertEqual(p.last_stats["tool_calls"], 1)
