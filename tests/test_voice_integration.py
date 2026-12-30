"""G: installed console -> VoiceHost -> isolated provider -> real Bridge -> test DLL."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

from test_bridge_traces import DLL, running
from test_role_installed import installed_env, runtime_only, snapshot
from echo_voice import lines

ROLE = Path(__file__).resolve().parent / "fixtures/voice/role.py"


class ContextIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_target_followup_and_transfer_through_installed_console(self):
        from voice_context_trial import Trial
        await Trial().trial("on", report=lambda *args, **kwargs: None)

    async def test_pending_address_cannot_expand_to_the_whole_party(self):
        from voice_context_trial import Trial
        actor = Trial()
        actor.issued, actor.active = [], {}
        async with actor.console(provider="local", slots=(1, 2)):
            await actor.line("三号")
            await actor.event("clarify", match=lambda d: d["reason"] == "not_granted")
            await actor.line("回来")
            await asyncio.sleep(.4)
            self.assertFalse(actor.issued)
            await actor.line("二号")
            await actor.event("clarify", match=lambda d: d["reason"] == "ask_action")
            await actor.line("回来")
            await actor.event("receipt")
            self.assertEqual(actor.issued, [("move", 2)])


class TextSession(unittest.IsolatedAsyncioTestCase):
    def test_no_truncated_order(self):
        chunks = ["回来".encode() + b"\r"*4090, "别执行\n二号".encode(), "回来\r\n".encode()]
        self.assertEqual(list(lines(chunks)), ["","二号回来"])

    async def test_blocked_diagnostics_still_release(self):
        async with self.console(provider="local"):
            # Fill the stderr pipe without reading. Closing must release ownership.
            for _ in range(500):
                await self.line("/status")
            await self.line("/pause")
            await self.dll.expect_lease(False)
            self.paused = True

    async def line(self, text):
        self.proc.stdin.write((text + "\n").encode())
        await self.proc.stdin.drain()

    async def event(self, kind, timeout=5, match=lambda d: True):
        async with asyncio.timeout(timeout):
            while line := await self.proc.stderr.readline():
                evt = json.loads(line)
                self.events.append(evt)
                if evt["kind"] == kind and match(evt["data"]):
                    return evt["data"]
                if evt["kind"] == "stop":
                    break
                if evt["kind"] == "discard" and evt["data"] in ("model_error", "timeout"):
                    self.fail(f"provider failure: {self.events[-6:]}")
        self.fail(f"missing {kind}: {self.events[-6:]}")

    async def pump(self):
        while True:
            await asyncio.sleep(.08)
            self.seq += 1
            await self.state.send(self.dll, self.frame())

    async def actions(self):
        while True:
            message = await self.dll.business.get()
            if message["type"] == "query":
                await self.state.send(self.dll, self.results[message["request_id"]])
            else:
                await self.commands.put(message)

    def frame(self):
        m = snapshot(self.dll.session, seq=self.seq, world=self.world)
        f = m["frame"]
        f["grants"] = [t for t in f["grants"] if t["slot"] == 2]
        f["player"]["hp"] = self.hp
        if self.hp == 210:
            f["cursor"] = 1
            f["events"] = [dict(seq=1, sample_ms=f["context"]["sample_ms"], kind="player_low_hp",
                                subject=None,request_id=None)]
        return m

    @asynccontextmanager
    async def console(self, mode="A", provider="stdio", provider_command=None, extra=(), runtime=runtime_only,
                      slots=(2,)):
        with tempfile.TemporaryDirectory(prefix="Voice 游戏 ") as tmp:
            root = Path(tmp)
            plugin = runtime(root/"plugin")
            argv = root/"argv.json"
            if provider == "stdio":
                provider_command = [sys.executable,"-B","-S",str(ROLE)]
            argv.write_text(json.dumps(provider_command), encoding="utf8")
            async with running(slots=slots) as (server, folder):
                self.state = server.bridge
                self.state.clock = time.monotonic
                self.hp = 750
                self.seq = 9
                self.world = "W1"
                self.events = []
                self.results, self.commands = {}, asyncio.Queue()
                self.dll = DLL()
                await self.dll.connect(server.game_port, contract="1.2")
                await self.state.send(self.dll,self.frame())
                self.proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-B", "-S", "-m", "echo_voice", "--slots", ",".join(map(str,slots)), "--mode", mode,
                    "--provider", provider, "--json", *(["--command", str(argv)] if provider_command else []), *extra,
                    cwd=plugin, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, env=installed_env(folder))
                pump = asyncio.create_task(self.pump())
                actions = asyncio.create_task(self.actions())
                try:
                    await self.event("ready", 30 if provider in ("dsh","mcode") or extra else 6)
                    yield
                    if not getattr(self, "paused", False):
                        await self.line("/pause")
                        await self.event("stop")
                        await self.dll.expect_lease(False)
                    await asyncio.wait_for(self.proc.communicate(),4)
                    self.assertEqual(self.proc.returncode,0)
                finally:
                    pump.cancel()
                    actions.cancel()
                    await asyncio.gather(pump, actions, return_exceptions=True)
                    await self.dll.close()
                    if self.proc.returncode is None:
                        self.proc.stdin.close()
                        try:
                            await asyncio.wait_for(self.proc.wait(),4)
                        except TimeoutError:
                            self.proc.kill()
                            await self.proc.wait()
                    if not pump.cancelled():
                        pump.result()
                    if not actions.cancelled():
                        actions.result()

    async def command(self, tool, state="completed", code="arrived"):
        message = await asyncio.wait_for(self.commands.get(),5)
        self.assertEqual(message["type"],"command")
        self.assertEqual(message["call"]["tool"],tool)
        args = message["call"]["arguments"]
        self.assertEqual(args["targets"],[dict(slot=2,actor_id="A2")])
        receipt = dict(outcomes=[dict(target=args["targets"][0],state=state,code=code)],
                       request_id=args["request_id"],revision=1)
        if tool=="move":
            for result in self.results.values():
                old=result["receipt"]
                if old["outcomes"][0]["state"]=="running":
                    old["outcomes"][0].update(state="preempted",code="superseded")
                    old["revision"]+=1
                    await self.state.send(self.dll,result)
        result=dict(v=2,type="result",session_id=self.dll.session,receipt=receipt)
        self.results[args["request_id"]] = result
        await self.state.send(self.dll,result)
        await self.event("receipt", match=lambda r:r["request_id"]==args["request_id"])
        return args

    async def test_provider_plan_then_local_recall_and_review(self):
        async with self.console():
            await self.line("我要引怪，你在我右后方隔三米跟着")
            await self.event("voice_decision",match=lambda d:d["source"]=="provider")
            pos = await self.command("position","running","following")
            self.assertEqual(pos["plan"]["mode"], "follow")
            self.assertLess(pos["plan"]["forward_m"],0)
            self.assertGreater(pos["plan"]["right_m"],0)
            await self.line("二号回来")
            await self.command("move")
            await self.line("刚才你做了什么")
            text = await asyncio.wait_for(self.proc.stdout.readline(),5)
            self.assertIn("我到过你身边",text.decode())
            await self.event("simulated_audio")
            self.assertTrue(self.commands.empty())
            await self.line("回来")
            await self.command("move","failed","unreachable")
            await self.line("刚才你做了什么")
            text = await asyncio.wait_for(self.proc.stdout.readline(),5)
            self.assertNotIn("我到过你身边",text.decode())

    async def test_change_mind_inflight(self):
        async with self.console():
            await self.line("我引怪，你绕到我右后方跟着")
            await self.event("thinking")
            await asyncio.sleep(.25)
            start = time.perf_counter()
            await self.line("算了，回来")
            await self.command("move")
            self.assertLess(time.perf_counter()-start,2)
            await asyncio.sleep(3.1)
            self.assertTrue(self.commands.empty())
            self.assertTrue(any(e["kind"]=="voice_decision" and e["data"]["source"]=="local"
                                for e in self.events))

    async def test_isolated_world_and_invalid_input(self):
        async with self.console():
            await self.line("/permission untrusted")
            await self.event("rejected")
            await self.line("回来" + " " * 8192)
            await self.event("rejected")
            await self.line("我引怪，你绕到我右后方跟着")
            await self.event("thinking")
            self.world = "W2"
            await self.event("discard")
            await asyncio.sleep(3.2)
            self.assertTrue(self.commands.empty())
            await self.line("回来")
            args = await self.command("move")
            self.assertEqual(args["context"]["world_id"],"W2")

    async def test_proactive_only_with_permission(self):
        for mode in ("A", "C"):
            async with self.console(mode):
                self.hp = 210
                if mode == "A":
                    await asyncio.sleep(.6)
                    self.assertTrue(self.commands.empty())
                    await self.line("回来")
                await self.command("move")
                self.assertTrue(any(e["kind"]=="voice_decision" and e["data"]["source"]==
                                    ("provider" if mode=="C" else "local") for e in self.events))

    async def test_degraded_local_only(self):
        async with self.console(provider="local"):
            for s in ("别回来","刚才我喊救命","如果我说救命呢"):
                await self.line(s)
                await asyncio.sleep(.24)
            self.assertTrue(self.commands.empty())
            await self.line("回来")
            await self.command("move")
