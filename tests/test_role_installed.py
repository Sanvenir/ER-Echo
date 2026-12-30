"""Exercise the Setup file list without installing, loading a game or using its port."""
import ast
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time
import unittest

from agent.stdio import DEFS, ROOT
from test_role_reliability import full_party


def runtime_only(destination):
    # Read the actual file list without importing Setup or running its UI.
    tree = ast.parse((ROOT / "tools/er_echo_setup.py").read_text("utf-8-sig"))
    files = next(ast.literal_eval(node.value) for node in tree.body
                 if isinstance(node, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == "AGENT_FILES" for t in node.targets))
    for name in files:
        path = destination / name
        if not path.resolve().is_relative_to(destination.resolve()):
            raise ValueError("invalid runtime path")
        path.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / name, path)
    return destination


def snapshot(session, *, seq=10, control="ready", world="W1"):
    f = full_party()
    f["context"].update(session_id=session, snapshot_seq=seq, world_id=world,
                        sample_ms=1000 + seq * 120, control_seq=3 if control == "ready" else 4)
    f.pop("contacts")
    f.update(candidates=[], events=[], control=control)
    return dict(v=2, type="snapshot", frame=f)


def installed_env(folder):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PYTHON", "ER_ECHO"))}
    env.update(ER_ECHO_AGENT_DIR=str(folder.resolve()), PYTHONNOUSERSITE="1")
    return env


@unittest.skipUnless("castCall" in DEFS, "needs integrated 1.2 Bridge and Setup manifest")
class InstalledRole(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="ER Echo 角色 ")
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.plugin = runtime_only(self.temp / "临时插件")
        self.assertFalse((self.plugin / "agent/replay.py").exists())
        self.assertFalse((self.plugin / "tests").exists())

    async def cli(self, *args, folder=None):
        return await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-S", "-m", "agent", *args, cwd=self.plugin,
            env=installed_env(folder or self.temp), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

    async def test_help_and_disabled_entry_in_runtime_only_directory(self):
        for args, expected in [(("--help",), "history"), (("run", "--help"), "--timing")]:
            child = await self.cli(*args)
            out, err = await asyncio.wait_for(child.communicate(), 6)
            self.assertEqual(child.returncode, 0, err)
            self.assertIn(expected, out.decode())
            self.assertNotIn(b"replay", out)
        child = await self.cli("run", "--mode", "A", "--slots", "10", "--order", "recall")
        out, err = await asyncio.wait_for(child.communicate(), 6)
        self.assertNotEqual(child.returncode, 0)
        self.assertIn(b"disconnected", err)
        self.assertNotIn(b"Traceback", err)
        self.assertFalse(out)
        self.assertFalse((self.temp / "endpoint.json").exists())

    @asynccontextmanager
    async def connected(self, model):
        # B's real CLI protocol, real Session and resident Bridge. Only the game
        # peer is synthetic. Both listeners use OS-assigned loopback ports.
        from test_bridge_traces import DLL, running
        async with running(slots=tuple(range(1, 11))) as (server, folder):
            state = server.bridge
            state.clock = time.monotonic
            dll = DLL()
            await dll.connect(server.game_port, contract="1.2")
            child = None
            try:
                await state.send(dll, snapshot(dll.session, seq=9))
                child = await self.cli("run", "--slots", "all", "--mode", "C", "--timing",
                                       "--model", sys.executable, "-B", "-S", *model, folder=folder)
                await dll.expect_lease(True)
                await state.send(dll, snapshot(dll.session))
                yield child, state, dll
            finally:
                await dll.close()
                if child:
                    try:
                        await asyncio.wait_for(child.communicate(), 4)
                    except TimeoutError:
                        child.kill()
                        await child.communicate()
                        raise

    async def test_real_b_scoring_cli_ten_members_and_disconnect(self):
        async with self.connected(("-m", "agent.utility_role", "--tactics")) as (child, state, dll):
            msg = await asyncio.wait_for(dll.business.get(), 5)
            self.assertEqual(msg["type"], "command")
            call = msg["call"]
            self.assertEqual(call["tool"], "cast")
            args = call["arguments"]
            self.assertEqual(args["targets"], [dict(slot=10, actor_id="A10")])
            self.assertEqual(args["spell"], dict(spell_id=101, aim="player", enemy_id=None))
            self.assertEqual(args["context"]["snapshot_seq"], 10)
            key = args["request_id"]

            async def send(revision, status, code):
                outcome = dict(target=args["targets"][0], state=status, code=code)
                receipt = dict(outcomes=[outcome], revision=revision, request_id=key)
                await state.send(dll, dict(v=2, type="result", session_id=dll.session, receipt=receipt))

            await send(1, "running", "casting")
            query = await asyncio.wait_for(dll.business.get(), 3)
            self.assertEqual(query, dict(v=2, type="query", request_id=key, session_id=dll.session))
            await send(2, "completed", "effect_unknown")
            lines = []
            async with asyncio.timeout(4):
                while raw := await child.stderr.readline():
                    lines.append(raw)
                    if raw.startswith(b"timing "):
                        entry = json.loads(raw[7:])
                        if entry["stage"] == "receipt" and entry["revision"] == 2:
                            break
            await dll.close()
            out, err = await asyncio.wait_for(child.communicate(), 5)
            self.assertNotEqual(child.returncode, 0)
            self.assertIn(b"disconnected", err)
            self.assertFalse(out)
            self.assertFalse(dll.business.qsize())
            metrics = [json.loads(raw[7:]) for raw in lines if raw.startswith(b"timing ")]
            self.assertTrue({"model", "snapshot", "poll", "receipt", "write"} <= {m["stage"] for m in metrics})
            self.assertEqual([m["revision"] for m in metrics if m["stage"] == "receipt"], [1, 2])
            self.assertNotIn(key, json.dumps(metrics))

    async def test_world_change_cancels_real_slow_adapter_and_releases_lease(self):
        marker = self.temp / "adapter.started"
        script = """
import json, sys, time
from pathlib import Path
obs = json.load(sys.stdin.buffer)
assert len(obs["actors"]) == 10 and "er-echo-role" in obs["skill"]
assert all("task_id" not in a for a in obs["party"])
Path(sys.argv[1]).touch()
time.sleep(6)
print('{"action":"recall"}')
"""
        async with self.connected(("-c", script, str(marker))) as (child, state, dll):
            async with asyncio.timeout(4):
                while not marker.exists():
                    await asyncio.sleep(.01)
            await state.send(dll, snapshot(dll.session, seq=11, world="W2"))
            async with asyncio.timeout(3):
                while raw := await child.stderr.readline():
                    if raw.startswith(b"timing ") and json.loads(raw[7:]).get("status") == "cancelled":
                        break
                else:
                    self.fail("lost adapter without a cancellation measurement")
            await state.send(dll, snapshot(dll.session, seq=12, world="W2", control="paused"))
            out, err = await asyncio.wait_for(child.communicate(), 4)
            self.assertEqual(child.returncode, 0, err)
            self.assertIn(b"paused", err)
            self.assertFalse(out)
            await dll.expect_lease(False)
            self.assertTrue(dll.business.empty())
