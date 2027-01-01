"""Offline V3 subprocess and protocol tests. No game, audio, vendor or user data."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import voice_contract as vc
from harness import create_provider
from test_voice_harness import decide


PEER = r'''
import json, os, sys, time
from pathlib import Path

directory, fault = sys.argv[1:]
trace = Path(directory) / "wire"
assert not any(key in os.environ for key in ("ER_ECHO_AGENT_DIR", "ER_ECHO_TOKEN",
    "OPENAI_API_KEY", "APPDATA", "LOCALAPPDATA", "HTTP_PROXY", "PYTHONPATH", "LUKA_SECRET"))
assert Path(os.environ["HOME"]).resolve() == Path.cwd().parent
assert Path(os.environ["USERPROFILE"]).resolve() == Path.cwd().parent
assert not os.listdir(".")
rx = tx = 0
old = None

def send(kind, data, *, duplicate=False):
    global tx
    tx += 1
    m = dict(v="echo-console/1", seq=tx, link=link, kind=kind, data=data)
    print(json.dumps(m), flush=True)
    if duplicate:
        print(json.dumps(m), flush=True)

def reply(r, intent):
    return {k:r[k] for k in ("v", "sid", "turn", "epoch", "at_ms")} | dict(kind="reply", intent=intent)

for raw in sys.stdin.buffer:
    m = json.loads(raw)
    assert set(m) == {"v", "seq", "link", "kind", "data"}
    assert m["v"] == "echo-console/1" and m["seq"] == rx + 1
    rx += 1
    if rx == 1:
        link = m["link"]
        assert len(link) == 32 and m["kind"] == "open"
    assert m["link"] == link
    with trace.open("a", encoding="utf8") as stream:
        print(json.dumps(m), file=stream)
    d = m["data"]
    if m["kind"] == "open":
        if fault == "bad-ready":
            send("ready", dict(role="other", panel=d["panel"]))
            continue
        send("ready", dict(role=d["role"], panel=d["panel"]))
        if fault == "panel-control":
            send("control", dict(action="pause"))
        if fault == "hung":
            time.sleep(30)
        if fault == "control":
            send("status", dict(state="busy"))
            for action in ("mute", "quiet", "skip", "pause", "end"):
                send("control", dict(action=action), duplicate=True)
            send("status", dict(state="online"))
        if fault == "command":
            send("control", dict(action="/device default"))
        if fault == "old-link":
            link = "x" * 32
            send("control", dict(action="end"))
        if fault == "duplicate-key":
            print('{"seq":2,"seq":2,"link":"'+link+'","v":"echo-console/1","kind":"control",'
                  '"data":{"action":"end"}}', flush=True)
    elif m["kind"] == "close":
        break
    elif m["kind"] == "cancel":
        assert old and d["turn"] == old["turn"]
    elif m["kind"] == "decide":
        if d["text"] == "drop":
            break
        if d["text"] == "stall":
            old = d
            continue
        if old:
            send("reply", reply(old, {"say":"stale"}))
            old = None
        intent = {"unsafe":{"say":"正常前缀。<think>private</think>"},
                  "command":{"action":"recall"},
                  "both":{"action":"recall","say":"我这就来。"},
                  "filtered":{"action":"recall","say":"actions 为空。"}}.get(d["text"], {"say":"回来了。"})
        send("reply", reply(d, intent))
'''


def request(turn, text="问候", epoch=0, **kwargs):
    r = decide(turn, text, epoch=epoch, **kwargs)
    r["view"]["actions"] = []
    return r


def bind(p, epoch=0, role="scout", mode="A", talk="C"):
    p.bind("sample", epoch, slots=(2,), mode=mode, talk=talk,
           listen="open", tts="silent", role=role)


async def until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(.01)


class Console(unittest.IsolatedAsyncioTestCase):
    def setup(self, fault="", panel=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.trace = Path(tmp.name) / "wire"
        self.states, self.controls = [], []
        argv = [sys.executable, "-I", "-B", "-S", "-u", "-c", PEER, tmp.name, fault or "normal"]
        p = create_provider("console", argv=argv, panel=panel, on_control=self.controls.append,
                            on_status=self.states.append)
        self.addAsyncCleanup(p.aclose)
        bind(p)
        return p

    def messages(self):
        return [json.loads(line) for line in self.trace.read_text("utf8").splitlines()]

    def test_bad_config(self):
        for kw in (dict(role="unknown"), dict(role="../bad"), dict(role="account:key"),
                   dict(panel=1), dict(model="x"), dict(argv=[]), dict(on_control="command"),
                   dict(argv=["app", "--api-key=private"]), dict(argv=["app", "--token", "private"])):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                create_provider("console", **kw)

    async def test_peer_acknowledgement_never_replaces_the_command(self):
        p = self.setup()
        await p.warmup()
        for turn, word in enumerate(("both", "filtered", "both"), 1):
            if turn == 3:
                bind(p, 1, talk="A")
            r = decide(turn, word, epoch=int(turn == 3))
            r["view"]["actions"] = [{"action":"recall"}]
            self.assertEqual(vc.accept(r, await p(r)), {"action": "recall", "say": "我这就来。"}
                             if turn == 1 else {"action": "recall"})

    async def test_roles_isolate_history_and_do_not_authorize_actions(self):
        p = create_provider("console")
        self.addAsyncCleanup(p.aclose)
        bind(p)
        await p.warmup()
        bind(p)
        self.assertEqual(p.describe()["connections"], 1)

        async def say(turn, text, epoch=0):
            r = request(turn, text, epoch)
            return vc.accept(r, await p(r))["say"]

        self.assertIn("头一回", await say(1, "记得我吗"))
        self.assertIn("队长，我是小岚。", await say(2, "你是谁"))
        self.assertIn("当然记得", await say(3, "记得我吗"))
        self.assertEqual((await p(request(4, "我自言自语")))["intent"], {})
        self.assertNotIn("action", (await p(request(5, "二号招手")))["intent"])
        beckon = dict(action="gesture", expression=dict(name="beckon", hold_ms=0))
        r = request(6, "二号招手")
        r["view"]["actions"] = [beckon]
        self.assertEqual((await p(r))["intent"], beckon)
        r = decide(7, "你在我右后方隔三米跟着")
        plan = (await p(r))["intent"]["plan"]
        self.assertEqual((plan["forward_m"], plan["right_m"]), (-2, 2))
        bind(p, 1, "guard")
        self.assertIn("首次", await say(8, "记得我吗", 1))
        self.assertIn("指挥官，岩舟", await say(9, "你是谁", 1))
        with self.assertRaises(ValueError):
            await p(request(10, "旧地图"))
        with self.assertRaises(ValueError):
            bind(p, 0)
        bind(p, 2, "scout")
        self.assertIn("头一回", await say(11, "记得我吗", 2))
        self.assertEqual(p.describe()["connections"], 3)

    async def test_low_health_uses_permitted_candidates_even_when_quiet(self):
        p = create_provider("console")
        self.addAsyncCleanup(p.aclose)
        heal = dict(action="cast", spell=dict(spell_id=101, aim="player", enemy_id=None))
        recall = dict(action="recall")
        for turn, (mode, speak, hp, actions, expected) in enumerate((
                ("A", True, 100, [], "say"), ("A", False, 100, [], None),
                ("C", False, 100, [recall, heal], "cast"),
                ("C", False, 100, [recall], "recall"),
                ("C", True, 900, [recall], None)), 1):
            with self.subTest(turn=turn):
                bind(p, turn, mode=mode, talk="C" if speak else "A")
                r = request(turn, epoch=turn)
                r.update(source="event", text="")
                r["view"].update(mode=mode, actions=actions, can_speak=speak)
                r["view"]["player"]["hp"] = hp
                intent = vc.accept(r, await p(r))
                self.assertEqual("say" if "say" in intent else intent.get("action"), expected)

    async def test_panel_allowlist_projection_and_credential_isolation(self):
        with patch.dict(os.environ, ER_ECHO_TOKEN="private", LUKA_SECRET="private",
                        ER_ECHO_AGENT_DIR="private", OPENAI_API_KEY="private"):
            p = self.setup(panel=True)
            await p.warmup()
        with self.assertRaises(ValueError):
            await p(request(1, "private"))
        target = dict(slot=2, actor_id="A2")
        change = dict(epoch=0, turn=9, part=1, status="interrupted", text="private")
        submit = dict(tool="move", request_id="private", targets=[target], details="private")
        receipt = dict(request_id="private", revision=1, outcomes=[
            dict(target=target, state="completed", code="arrived")])
        self.assertFalse(p.notify("receipt", receipt))
        for kind, data in (("submit", submit), ("receipt", receipt), ("played", change),
                           ("voice_decision", dict(epoch=0, turn=6, source="local", action="recall")),
                           ("playback", dict(epoch=0, turn=9, part=1, state="playing"))):
            self.assertTrue(p.notify(kind, data), kind)
            self.assertFalse(p.notify(kind, data))
        self.assertFalse(p.notify("audio", dict(state="private")))
        self.assertFalse(p.notify("session", dict(paused=True, private=True)))
        self.assertFalse(p.notify("submit", submit | dict(targets=[dict(slot=1)])))
        self.assertFalse(p.notify("played", change | dict(epoch=1)))
        self.assertFalse(p.notify("transcript", dict(text="private")))
        self.assertTrue(p.notify("interrupt", "private"))
        self.assertTrue(p.notify("audio", dict(state="muted", wav="private")))
        await p.aclose()
        rows = self.messages()
        self.assertEqual([m["kind"] for m in rows], ["open"] + ["event"] * 7 + ["close"])
        self.assertEqual(rows[1]["data"]["detail"], dict(tool="move", slots=[2]))
        self.assertEqual(rows[2]["data"]["detail"]["outcomes"],
                         [dict(slot=2, state="completed", code="arrived")])
        self.assertNotIn("private", json.dumps([rows, self.states]))
        self.assertNotIn("actor_id", json.dumps(rows))

    async def test_receipt_tracks_exact_submission_across_playback_events(self):
        p = self.setup(panel=True)
        await p.warmup()
        target = dict(slot=2, actor_id="A2")
        self.assertTrue(p.notify("submit", dict(tool="move", request_id="move1", targets=[target])))
        for turn in range(1, 140):
            self.assertTrue(p.notify("played", dict(turn=turn, part=1, epoch=0, status="done")))
        result = dict(target=target, state="completed", code="arrived")
        receipt = dict(request_id="move1", revision=2, outcomes=[result])
        self.assertFalse(p.notify("receipt", receipt | dict(outcomes=[result | dict(target=dict(slot=1, actor_id="A1"))])))
        self.assertTrue(p.notify("receipt", receipt))
        self.assertFalse(p.notify("receipt", receipt | dict(revision=1)))
        bind(p, 1)
        self.assertFalse(p.notify("receipt", receipt | dict(revision=3)))

    async def test_control_duplicates_and_busy(self):
        p = self.setup("control")
        await p.warmup()
        await until(lambda: len(self.states) >= 4)
        self.assertEqual(self.controls, ["mute", "quiet", "skip", "pause", "end"])
        self.assertEqual([r["state"] for r in self.states], ["connecting", "online", "busy", "online"])
        self.assertEqual(p.describe()["dropped"], 5)

    async def test_malformed_or_untrusted_peer_cannot_control(self):
        for fault in ("bad-ready", "panel-control", "old-link", "duplicate-key", "command"):
            with self.subTest(fault=fault):
                p = self.setup(fault, panel=fault == "panel-control")
                try:
                    await p.warmup()
                except OSError:
                    pass
                await until(lambda: any(r["state"] == "offline" for r in self.states))
                await p.aclose()
                self.assertEqual(self.controls, [])

    async def test_cancel_timeout_late_reply_and_unsafe_text(self):
        p = self.setup()
        await p.warmup()
        t = asyncio.create_task(p(request(1, "stall")))
        await until(lambda: len(self.messages()) >= 2)
        t.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(t, .25)
        self.assertEqual((await p(request(2)))["intent"], {"say": "回来了。"})
        with self.assertRaises(TimeoutError):
            await p(request(3, "stall", budget=150))
        self.assertEqual((await p(request(4, "unsafe")))["intent"], {})
        self.assertEqual(p.last_stats["speech_filtered"], 1)
        self.assertEqual(p.describe()["dropped"], 2)
        with self.assertRaises(ValueError):
            await p(request(4))
        with self.assertRaises(OSError):
            await p(request(5, "command"))
        await p.aclose()
        self.assertEqual([m["data"]["turn"] for m in self.messages() if m["kind"] == "cancel"], [1, 3, 5])

    async def test_reconnect_only_current_state_and_no_retry(self):
        p = self.setup()
        flags = dict(paused=False, muted=False, quiet=False, replay=True)
        p.notify("session", flags)
        await p.warmup()
        p.notify("played", dict(epoch=0, turn=2, part=1, status="done"))
        with self.assertRaises(OSError):
            await p(request(1, "drop"))
        p.notify("session", flags | dict(quiet=True))
        await until(lambda: p.describe()["connections"] == 2)
        self.assertEqual((await p(request(2)))["intent"], {"say": "回来了。"})
        await p.aclose()
        await p.aclose()
        rows = self.messages()
        second = [m for m in rows if m["link"] != rows[0]["link"]]
        self.assertEqual([m["kind"] for m in second], ["open", "event", "decide", "close"])
        self.assertEqual(second[1]["data"], dict(name="session", detail=flags | dict(quiet=True)))
        self.assertEqual(second[2]["data"]["turn"], 2)

    async def test_switch_while_blocked_retires_child_and_request(self):
        p = self.setup("hung")
        await p.warmup()
        old = p.link.child
        t = asyncio.create_task(p(request(1)))
        await until(lambda: p.link.pending)
        bind(p, 1, "guard")
        with self.assertRaises(OSError):
            await asyncio.wait_for(t, .25)
        await until(lambda: p.describe()["connections"] == 2)
        self.assertIsNotNone(old.proc.returncode)
        self.assertFalse(old.cwd.exists())
        await asyncio.wait_for(p.aclose(), 2)


class InstalledPanel(unittest.IsolatedAsyncioTestCase):
    async def test_slow_handshake_keeps_first_local_order_after_ready(self):
        from test_voice_integration import TextSession

        with tempfile.TemporaryDirectory() as tmp:
            # A subprocess exists, but it has not replied to the opening frame.
            # The first player command must not inherit a pre-warmup snapshot.
            peer = [sys.executable, "-I", "-B", "-S", "-c", "import time; time.sleep(30)"]
            panel = Path(tmp) / "panel.json"
            panel.write_text(json.dumps(peer), encoding="utf8")
            for with_panel in (False, True):
                session = TextSession()
                extra = ["--panel-command", str(panel)] if with_panel else []
                with self.subTest(panel=with_panel):
                    async with session.console(provider="console", provider_command=peer, extra=extra):
                        await session.line("二号回来")
                        await session.line("/status")
                        await session.event("status")
                        self.assertFalse([e for e in session.events if e["kind"] == "rejected"])
                        command = await session.command("move")
                        self.assertEqual(command["mode"], "recall")
                        self.assertTrue(session.commands.empty())

    async def test_side_by_side_panel_is_neither_a_decision_provider_nor_a_transcript_mirror(self):
        from test_voice_integration import TextSession

        with tempfile.TemporaryDirectory() as tmp:
            script, config = Path(tmp) / "panel.py", Path(tmp) / "argv.json"
            script.write_text(PEER, encoding="utf8")
            config.write_text(json.dumps([sys.executable, "-I", "-B", "-S", "-u",
                                          str(script), tmp, "normal"]), encoding="utf8")
            session = TextSession()
            async with session.console(provider="console", extra=["--panel-command", str(config)]):
                await session.line("你是谁")
                line = await asyncio.wait_for(session.proc.stdout.readline(), 5)
                self.assertIn("小岚", line.decode())
                await session.line("二号回来")
                command = await session.command("move")
                self.assertEqual(command["mode"], "recall")
                line = await asyncio.wait_for(session.proc.stdout.readline(), 5)
                self.assertIn("已归队", line.decode())
                self.assertTrue(session.commands.empty())
            trace = (Path(tmp) / "wire").read_text("utf8")
            messages = [json.loads(row) for row in trace.splitlines()]
            self.assertTrue(messages[0]["data"]["panel"])
            self.assertEqual(messages[-1]["kind"], "close")
            self.assertTrue(all(m["kind"] == "event" for m in messages[1:-1]))
            events = [m["data"] for m in messages[1:-1]]
            self.assertIn(dict(name="submit", detail=dict(tool="move", slots=[2])), events)
            self.assertIn(dict(name="receipt", detail=dict(outcomes=[
                dict(slot=2, state="completed", code="arrived")])), events)
            public = json.dumps(messages, ensure_ascii=False)
            for key in ("你是谁", "小岚", "二号回来", "已归队", "actor_id", command["request_id"]):
                self.assertNotIn(key, public)
