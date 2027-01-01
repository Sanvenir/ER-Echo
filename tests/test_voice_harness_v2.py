"""Only offline peers, never a model, audio device or game."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest

from agent.role import focus
from harness import create_provider
from harness.speech import filter_intent, speakable
from test_voice_harness import decide
import voice_contract as vc


def group():
    return [decide()["view"]["actions"][-1] | dict(slots=[1]), focus("weights") | dict(slots=[2])]


class Speech(unittest.TestCase):
    def test_scheduler_chatter_is_never_an_ack_or_a_command(self):
        for line in ("我暂时无法打断这个动作。", "当前不能打断。", "我现在正忙，等等。",
                     "这一招现在打断不了。", "上一条指令还在处理中。", "动作尚未结束。",
                     "指令已过期。", "状态是 busy。", "战况已经过期，请重说。"):
            self.assertFalse(filter_intent({"say": line}, ambient=True), line)
            self.assertEqual(filter_intent({"say": line, "action": "recall"}), {"action": "recall"})
        for line in ("我无法打断敌人的施法。", "小心，他要打断你了！", "我现在没蓝了。"):
            self.assertEqual(filter_intent({"say": line}), {"say": line})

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

    def test_internal_explanations_and_enemy_handles_are_not_dialogue(self):
        for line in ("本轮 actions 为空，无法攻击。", "能看见。ＡＣＴＩＯＮＳ 里没有攻击。",
                     "请提供动作列表。", "没有可执行的动作。", "可选行动为空。", "候选动作缺失。",
                     "这次 grants 是空的。", "slots 只有二号。", "根据 view.contacts 字段来看……",
                     "本轮 can_speak 为 true。", "player_lock 还在。", "缺少 enemyId。",
                     "目标编号未知。", "看到你锁的E1。", "敌人Ｅ１２３正盯着你。", "E 12 在前面。",
                     "view 里没有目标。", "请提供可选动作。", "ACTIONS", "intent 的值为 null。",
                     "actions is empty", "No available actions provided.", "The action list is empty."):
            with self.subTest(line=line):
                self.assertIsNone(speakable(line))

    def test_keep_ordinary_battle_dialogue(self):
        for line in ("看见了，右边那个。", "你想让我打哪一个？", "我没看清，能先锁定他吗？",
                     "二号不支持这个动作。", "二号的动作被打断了。", "一号没有授权。", "我还在等你的指令。",
                     "我能做个招手的动作吗？", "这次行动听你的。", "这个敌人离我一米。", "E 键和 F3。",
                     "I can speak now.", "I'm in position.", "Actions speak louder than words.",
                     "Your actions saved me.", "Your reactions are quick.", "phase1"):
            with self.subTest(line=line):
                self.assertEqual(speakable(line), line)

    def test_only_real_orders_can_acknowledge_or_commit(self):
        for line in ("好。", "好的，收到！", "交给我吧。", "没问题！", "我先靠过去。", "我这就来。",
                     "收到，我马上就过去！", "我会跟着你。", "我来保护你。", "我先绕到他身后。",
                     "我这就去打他。", "马上归队。", "我给你加血。", "我先上！", "我正在过去。",
                     "好我马上靠近你。", "在哪儿？我现在就去。", "我给你补一口。", "我会照做。",
                     "我血量掉到一半以下了 先退一点缓缓", "我先后退两步。", "血量低了，先退回去。"):
            with self.subTest(line=line):
                self.assertEqual(filter_intent({"say": line}), {})
                self.assertEqual(filter_intent({"say": line}, review=True), {})
                self.assertEqual(speakable(line), line)
        for intent in ({"action": "recall", "say": "我这就来。"},
                       {"orders": group(), "say": "收到。"}):
            self.assertEqual(filter_intent(intent), intent)

    def test_ack_does_not_commit_to_extra_moves(self):
        order = {"action": "recall"}
        for line in ("我去盯你锁着的那个，打完再跟上你。", "我接着盯着你锁着的那个，打完马上跟你汇合。",
                     "我先回去然后帮你加血。", "我先过去再治疗。"):
            self.assertEqual(filter_intent(order | {"say": line}), order | {"say": "收到。"})
        short = order | {"say": "好，我这就往你那边靠。"}
        self.assertEqual(filter_intent(short), short)

    def test_result_claims_are_reserved_for_receipts_and_review(self):
        for line in ("我已归队。", "我已经回到你身边。", "我已经靠过去了。", "我到了！", "我已经在路上了。",
                     "已经跟上了。", "我已经在你右边了。", "没问题，我就位了。", "治疗成功了。", "施法完成。",
                     "任务已完成。", "已下达指令。", "我站好了。", "敌人已被我击杀。", "我已经开始治疗。",
                     "我已打倒他了。", "我已经成功施法了。", "我回来了。", "目标已倒下。", "我搞定了。"):
            with self.subTest(line=line):
                self.assertEqual(filter_intent({"say": line}), {})
                self.assertEqual(filter_intent({"action": "recall", "say": line}), {"action": "recall"})
                self.assertEqual(filter_intent({"say": line}, review=True), {"say": line})
                self.assertEqual(speakable(line), line)

    def test_normal_replies_are_not_orders(self):
        for line in ("好，我听见了。", "没问题吗？", "我懂了。", "我在这儿。", "我来讲个故事。", "我会唱歌。",
                     "收到，你能听到我吗？", "我会注意的。", "看见你锁定的目标了。", "我已经看到他了。",
                     "我去过那里。", "我过去也迷过路。", "我跟你说，小心脚下！", "我先不打。", "我不会冲上去的。", "我还没到。",
                     "我刚才没能赶上。", "我先靠过去吗？", "要我去你右边吗？", "你想让我打哪一个？", "跟着我！",
                     "我血量掉到一半以下了。", "你先退一点，前面有危险。", "我先退一步吗？"):
            with self.subTest(line=line):
                self.assertEqual(filter_intent({"say": line}), {"say": line})

    def test_strip_only_the_unsafe_line_without_mutating_the_reply(self):
        orders = {"orders": group()}
        for line in ("目标是 E1。", "本轮 actions 有两个。", "<think>private", "我已经归队了。"):
            with self.subTest(line=line):
                raw = orders | {"say": line}
                result = filter_intent(raw)
                self.assertEqual(result, orders)
                self.assertEqual(raw["say"], line)
                self.assertEqual(filter_intent(result), result)
        self.assertEqual(filter_intent({"say": "E1"}, review=True), {})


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
              "both":{"action":"recall","say":"  我这就来。 "}, "bluff":{"say":"我先靠过去。"},
              "ack":{"say":"没问题。"}, "claimed":{"action":"recall","say":"我已经归队了。"},
              "leak":{"action":"recall","say":"目标是 E1。"}, "denied":{"action":"cancel","say":"收到。"},
              "arrived":{"say":"二号已归队。"},
              "welcome":{"say":"二号回来。小心脚下！"}, "tool":{"say":"tool_call:private"},
              "long":{"say":"让我把这段漫长的冒险故事从头到尾仔细讲给你听。不要播放这一句。"},
              "recover":{"say":"信号恢复了。"}, "drop":{"say":"private"},
              "wait":{"say":"private"}}.get(case, {"say":"我在这儿。"})
    if case == "group":
        intent = {"orders":data["view"]["actions"],"say":"收到。"}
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
            for i, case in enumerate(("denied", "control", "unsafe"), 4):
                with self.subTest(kind=kind, case=case):
                    request = decide(i, case)
                    if case == "unsafe":
                        request["view"]["can_speak"] = False
                    with self.assertRaises(ValueError):
                        await p(request)
                    self.assertNotIn("speech_filtered", p.last_stats)

    async def test_simultaneous_command_and_speech_on_consecutive_turns(self):
        recall = {"action": "recall"}
        orders = group()
        cases = (("both", recall | {"say": "我这就来。"}), ("mixed", recall), ("bluff", {}),
                 ("leak", recall), ("ack", {}), ("claimed", recall), ("group", {"orders": orders, "say": "收到。"}),
                 ("muted", recall), ("arrived", {}), ("review", {"say": "二号已归队。"}),
                 ("both", recall | {"say": "我这就来。"}))
        for kind in ("dsh", "mcode", "stdio"):
            provider, _ = self.peer(kind)
            await provider.warmup()
            child = provider.child
            for i, (case, expected) in enumerate(cases, 1):
                with self.subTest(kind=kind, case=case):
                    request = decide(i, {"muted": "both", "review": "arrived"}.get(case, case))
                    if case == "muted":
                        request["view"]["can_speak"] = False
                    elif case == "group":
                        request["view"].update(slots=[1, 2], actions=orders)
                    elif case == "review":
                        request["source"] = "review"
                        request["view"].update(actions=[], result=[dict(slot=2, kind="move", code="arrived")])
                    reply = await provider(request)
                    self.assertEqual(reply["intent"], expected)
                    self.assertEqual(vc.accept(request, reply), expected)
                    self.assertEqual(provider.last_stats.get("speech_filtered", 0), int("say" not in expected))
                    self.assertNotIn("private", json.dumps([reply, provider.last_stats]))
                    self.assertIs(provider.child, child)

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
