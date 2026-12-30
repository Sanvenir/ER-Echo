"""Only offline peers, never a model, audio device or game."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest

from harness import create_provider
from harness.speech import speakable
from test_voice_harness import decide
import voice_contract as vc


class Speech(unittest.TestCase):
    def test_dialogue_and_local_feedback(self):
        for line in ("一号观察到施法效果。二号蓝量不足。", "二号施法结束，效果尚未确认。",
                     "一号、二号还在执行。", "请问要找几号队友？", "我还没有可核实的执行记录。",
                     "二号 HP 175/820，FP 2 点。先退后 3.5 米！", "我在思考怎么绕到他身后。",
                     "「回来」是说我吗？", "（小声）跟着我呀～", "I think we're safe.", "1.2",
                     "警告：注意锁定目标。", "喵" * 160):
            with self.subTest(line=line):
                self.assertEqual(speakable(line), line)
                self.assertEqual(speakable(speakable(line)), line)
        self.assertEqual(speakable("  快躲！  "), "快躲！")

    def test_drop_entire_mixed_line(self):
        for line in (None, {}, "", "   ", "a" * 161, "我到了。\n秘密", "\x1b[31m日志",
                     "隐\u202e藏", "隐\u200b藏", "\x00", "没问题。<think>秘密</think>",
                     "＜ｔｏｏｌ＞", "&lt;speak&gt;回来", "&#60;break", "【思考】分析目标",
                     "思考过程如下", "工具调用完成", "很好！诊断：超时", "工具：读取", "思考中…",
                     "工具返回：slot 2", "诊断信息：失败", "Thinking...", "tool.result: ok",
                     "role=assistant", '"action":"recall"',
                     "assistant to=functions.fetch", "Analysis: private", "THINKING: private",
                     "reasoning_content=private", "我到了。tool_call", "functionCall", "session/update",
                     "Traceback (most recent call last)", "ValueError: private", "[DEBUG] done",
                     "JSONRPC 2.0", "~~~json", "\x60reply\x60", "我到了。request_id=12",
                     '{"action":"recall"}', "｛\"say\":\"喵\"｝", r"C:\Users\private", "/tmp/log",
                     "https://example.org/", "/run", "api-key = abc", "Bearer abc"):
            with self.subTest(line=line):
                self.assertIsNone(speakable(line))


PEER = r'''
import json, sys, time
from pathlib import Path

kind, directory = sys.argv[1:3] if len(sys.argv) > 1 else ("stdio", Path(__file__).parent)
root = Path(directory)
old = None

def send(**body):
    print(json.dumps(dict(jsonrpc="2.0", **body)), flush=True)

def update(name, text, session=None):
    send(method="session/update", params=dict(sessionId=session or sid,
         update=dict(sessionUpdate=name, content=dict(type="text", text=text))))

def finish(serial, reason="end_turn"):
    send(id=serial, result=dict(stopReason=reason, diagnostic="private"))

for line in sys.stdin.buffer:
    m = json.loads(line)
    if kind == "stdio":
        if m["kind"] == "cancel":
            (root / "cancel").write_text(json.dumps(m))
            print(json.dumps(old), flush=True)
            (root / "late").touch()
            time.sleep(5)  # deliberately ignore the EOF and the cancellation
            continue
        data = m
        sid = m["sid"]
    else:
        method, p, serial = m["method"], m["params"], m.get("id")
        if method == "initialize":
            send(id=serial, result=dict(protocolVersion=1, agentCapabilities={"sessionCapabilities":{"close":{}}}))
            continue
        if method == "session/new":
            sid = str(serial)
            send(id=serial, result=dict(sessionId=sid))
            continue
        if method == "session/cancel":
            if old:
                assert p["sessionId"] == old[0] and serial is None
                (root / "cancel").touch()
            continue
        if method == "session/close":
            assert (root / "cancel").exists()
            send(id=serial, result={})
            continue
        assert method == "session/prompt"
        if old:
            assert old[0] != sid
            update("agent_message_chunk", '{"say":"private"}', old[0])
            finish(old[1])
            (root / "late").touch()
            old = None
        data = json.loads(p["prompt"][0]["text"].splitlines()[-1])
    case = data["text"]
    if case == "newworld":
        assert not data["view"]["result"]
        assert not any(row["kind"] == "move" for row in data["view"]["history"])
    # Only synthetic test cases, temporary process alias and session alias.
    with (root / "trace").open("a", encoding="utf8") as trace:
        print(json.dumps([case, Path.cwd().parent.name, sid]), file=trace)
    intent = {"unsafe":{"say":"先别动。<think>private</think>"}, "control":{"say":"a\nprivate"},
              "action":{"action":"recall"}, "mixed":{"action":"recall", "say":"<think>private"},
              "welcome":{"say":"二号回来。小心脚下！"}, "tool":{"say":"tool_call:private"},
              "long":{"say":"让我把这段漫长的冒险故事从头到尾仔细讲给你听。不要播放这一句。"},
              "recover":{"say":"信号恢复了。"}, "drop":{"say":"private"},
              "wait":{"say":"private"}}.get(case, {"say":"我在这儿。"})
    print("private", file=sys.stderr, flush=True)
    if kind == "stdio":
        reply = {k:m[k] for k in ("v","sid","turn","epoch","at_ms")}
        reply.update(kind="reply", intent=intent)
        if case == "wait":
            old = reply
            (root / "waiting").touch()
            continue
        if case == "drop":
            print(json.dumps(reply), end="", flush=True)  # never terminate this frame
            sys.exit()
        print(json.dumps(reply), flush=True)
        continue
    update("agent_thought_chunk", '{"say":"private"}')
    update("usage_update", "private")
    if case != "thought-only":
        text = json.dumps(intent)
        update("agent_message_chunk", text[:7])
        update("agent_message_chunk", text[7:])
    if case == "wait":
        old = sid, serial
        (root / "waiting").touch()
        continue
    if case == "drop":
        sys.exit()  # complete JSON, missing end_turn
    if case == "tool":
        update("tool_call_update", "private")
    finish(serial, "cancelled" if case == "abort" else "end_turn")
'''


class FinalOnly(unittest.IsolatedAsyncioTestCase):
    def peer(self, kind):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = create_provider(kind, argv=[sys.executable, "-I", "-B", "-S", "-u", "-c", PEER,
                                        kind, tmp.name])
        self.addAsyncCleanup(p.aclose)
        return p, Path(tmp.name)

    async def test_shared_gate_only_after_contract(self):
        for kind in ("dsh", "mcode", "stdio"):
            p, _ = self.peer(kind)
            for i, (case, expected) in enumerate((("normal", {"say": "我在这儿。"}),
                                                  ("unsafe", {}), ("action", {"action": "recall"})), 1):
                with self.subTest(kind=kind, case=case):
                    request = decide(i, case)
                    reply = await p(request)
                    self.assertEqual(vc.accept(request, reply), expected)
                    self.assertEqual(p.last_stats.get("speech_filtered", 0), int(case == "unsafe"))
                    self.assertNotIn("private", json.dumps([reply, p.last_stats]))
                    if p.acp:
                        self.assertEqual(p.acp.messages, [])
            for i, case in enumerate(("mixed", "control", "unsafe"), 4):
                with self.subTest(kind=kind, case=case):
                    request = decide(i, case)
                    if case == "unsafe":
                        request["view"]["can_speak"] = False
                    with self.assertRaises(ValueError):
                        await p(request)
                    self.assertNotIn("speech_filtered", p.last_stats)

    async def test_no_output_without_clean_end_turn(self):
        for kind in ("dsh", "mcode"):
            p, _ = self.peer(kind)
            for i, case in enumerate(("abort", "tool", "thought-only"), 1):
                with self.subTest(kind=kind, case=case):
                    with self.assertRaises(ValueError):
                        await p(decide(i, case))
                    self.assertIsNone(p.child)
                    self.assertNotIn("private", json.dumps(p.last_stats))

    async def test_notify_cancel_and_discard_late_speech(self):
        for kind in ("dsh", "mcode", "stdio"):
            with self.subTest(kind=kind):
                p, root = self.peer(kind)
                await p.warmup()
                old = p.child
                request = decide(11, "wait", epoch=4)
                pending = asyncio.create_task(p(request))
                async with asyncio.timeout(2):
                    while not (root / "waiting").exists() or (p.acp and len(p.acp.messages) < 2):
                        await asyncio.sleep(.01)
                # Even an already valid say is provisional until end_turn.
                self.assertFalse(pending.done())
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(pending, .3)
                if p.acp:
                    self.assertEqual(p.acp.messages, [])
                self.assertEqual((await p(decide(12, epoch=4)))["intent"], {"say": "我在这儿。"})
                self.assertEqual(p.child is old, kind != "stdio")
                await asyncio.wait_for(p.aclose(), 2)
                self.assertTrue((root / "cancel").exists())
                if kind == "stdio":
                    message = vc.validate(json.loads((root / "cancel").read_text()))
                    self.assertEqual(message["kind"], "cancel")
                    self.assertEqual(vc.identity(message), vc.identity(request))
                    self.assertIsNotNone(old.proc.returncode)

    async def test_only_the_dispatched_stdio_request_gets_a_timeout_notice(self):
        p, root = self.peer("stdio")
        await p.warmup()
        await p(decide(1))  # child is running and reading
        active = decide(2, "wait", budget=600)
        pending = asyncio.create_task(p(active))
        async with asyncio.timeout(2):
            while not (root / "waiting").exists():
                await asyncio.sleep(.01)
        with self.assertRaises(TimeoutError):
            await p(decide(3, budget=30))
        self.assertFalse(pending.done())
        self.assertFalse((root / "cancel").exists())
        with self.assertRaises(TimeoutError):
            await pending
        await asyncio.wait_for(p.aclose(), 2)
        message = vc.validate(json.loads((root / "cancel").read_text()))
        self.assertEqual(message["kind"], "cancel")
        self.assertEqual(vc.identity(message), vc.identity(active))
