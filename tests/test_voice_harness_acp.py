"""Stand-alone ACP peer exercises framing, isolation, denial and cancellation races."""
import asyncio
import json
import sys
import unittest

from harness import create_provider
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
        update("agent_message_chunk",raw[:3])
        update("agent_message_chunk",raw[3:])
        emit(id=msg["id"],result={"stopReason":"cancelled" if case=="cancelled" else "end_turn",
                                   "usage":{"inputTokens":20,"private":"hidden"}})
'''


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
