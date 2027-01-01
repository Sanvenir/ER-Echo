"""Exercise game-mcp with a temporary ME2 installation and a simulated game.

Set ECHO_AGENT_SCRIPT to an extracted ER-Echo-Agent.py to test the ZIP entry.
"""
import asyncio
from copy import deepcopy
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import unittest

from bridge.agent_contract import line, TOOLS
from test_bridge_traces import CASES, DLL, FIELD, Host, KEY, LEASE, MOVE, ROOT
from test_role_installed import installed_env, snapshot


class SetupGameMCP(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        external = os.environ.get("ECHO_AGENT_SCRIPT")
        self.script = Path(external).resolve(strict=True) if external else ROOT / "tools/setup_agent.py"
        payload = self.script.parent / "_internal/payload" if external else ROOT / "build/payload"
        if not (payload / "shared/er_echo.dll").is_file():
            self.skipTest("requires an installable Setup payload")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ER Echo MCP 测试 "))).resolve()
        self.game = self.root / "临时 Game"
        self.plugin = self.game / "mods/ER-Echo"
        # Copy trusted files directly. Never search the user's saves, run the
        # test executables, load a DLL, or look for a client configuration.
        shutil.copytree(payload / "me2/plugin", self.plugin)
        shutil.copyfile(payload / "me2/config-er-echo.toml", self.game / "config-er-echo.toml")
        shutil.copyfile(payload / "shared/er_echo.dll", self.plugin / "er_echo.dll")
        for name in ("eldenring.exe", "modengine2_launcher.exe"):
            (self.game / name).touch()
        self.private = self.root / "独立授权"
        self.private.mkdir()
        (self.private / "game.key").write_text(KEY.hex(), encoding="ascii")
        (self.private / "endpoint.json").write_bytes(b"existing endpoint")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.ini = self.plugin / "er_echo.ini"

    def configure(self, *, enabled="true", slots="2", perception="shared"):
        self.settings = (f"[agent]\nenabled={enabled}\nslots={slots}\nperception={perception}\n"
                         f"port={self.port}\ndirectory={self.private}\n").encode()
        self.ini.write_bytes(self.settings)

    def assert_untouched(self):
        self.assertEqual(self.ini.read_bytes(), self.settings)
        self.assertEqual((self.private / "game.key").read_bytes(), KEY.hex().encode())
        self.assertEqual((self.private / "endpoint.json").read_bytes(), b"existing endpoint")
        self.assertEqual({p.name for p in self.private.iterdir()}, {"endpoint.json", "game.key"})

    def assert_port_free(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", self.port))

    async def start(self):
        env = installed_env(self.private)
        env.update({k: str(self.root) for k in ("APPDATA", "LOCALAPPDATA", "HOME", "USERPROFILE")})
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", self.script, "game-mcp", "--game", self.game,
            cwd=self.root, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=256 * 1024)

        async def cleanup():
            if proc.returncode is None:
                proc.kill()
                await proc.communicate()
        self.addAsyncCleanup(cleanup)
        return proc

    async def test_mcp_owns_bridge_restricts_writes_and_exits_on_eof(self):
        # Updated DLLs use open perception even with an older INI. Game MCP
        # must accept those frames without writing a configuration change.
        await self.check_gameplay("open", ini="shared")

    async def test_mcp_reuses_open_perception_without_granting_another_slot(self):
        await self.check_gameplay("open")

    async def test_default_slot_one_is_the_only_writer(self):
        await self.check_gameplay("open", slots=(1,))

    async def test_multislot_mcp_forwards_only_configured_slots_in_one_command(self):
        await self.check_gameplay("open", slots=(1, 3, 10))

    async def check_gameplay(self, perception, *, ini=None, slots=(2,)):
        self.configure(perception=ini or perception, slots=",".join(map(str, slots)))
        proc = await self.start()
        client = Host(proc, "mcp")
        init = await client.rpc("initialize", protocolVersion="2025-06-18",
                                clientInfo={"name": "setup-test", "version": "1"}, capabilities={})
        self.assertEqual(init["protocolVersion"], "2025-06-18")
        await client.write(line(dict(jsonrpc="2.0", method="notifications/initialized")))
        tools = (await client.rpc("tools/list"))["tools"]
        self.assertEqual(len(tools), 12)
        self.assertEqual({t["name"] for t in tools}, set(TOOLS))
        self.assertEqual(await client.call(FIELD), {"ok": False, "code": "disconnected"})
        self.assert_untouched()

        dll = DLL()
        self.assertEqual(await dll.connect(self.port, contract="1.2", scoped=True),
                         dict(LEASE, slots=list(slots)))
        self.addAsyncCleanup(dll.close)
        # Advertise every slot. The real Bridge must still expose only the selected ones.
        frame = snapshot(dll.session)
        frame["frame"]["perception"] = perception
        frame["frame"]["candidates"].append(dict(
            ref="T32", source="unconfirmed", distance_m=8, hp=600, max_hp=700,
            pos=dict(x=8, y=0, z=0), bearing_deg=None, height_m=None, boss=None,
            engaged_by=[], attacking=None))
        dll.writer.write(line(frame))
        await dll.writer.drain()
        async with asyncio.timeout(3):
            while not (field := await client.call(FIELD))["ok"]:
                self.assertEqual(field["code"], "unavailable")
                await asyncio.sleep(.01)
        self.assertEqual(field["data"]["perception"], perception)
        self.assertEqual([c["source"] for c in field["data"]["contacts"]], ["unconfirmed"])
        targets = [{"slot": n, "actor_id": f"A{n}"} for n in slots]
        self.assertCountEqual(field["data"]["grants"], targets)
        move = deepcopy(MOVE)
        move["arguments"]["context"] = field["data"]["context"]
        move["arguments"]["targets"] = targets
        denied = deepcopy(move)
        denied["arguments"]["request_id"] = "denied_1"
        denied["arguments"]["targets"].append({"slot": 6, "actor_id": "A6"})
        self.assertEqual(await client.call(denied), {"ok": False, "code": "not_granted"})
        self.assertTrue(dll.business.empty())

        # Only one command reaches the synthetic DLL. Its first receipt means queued.
        step = deepcopy(next(s for s in CASES["recall"] if s.get("send")))
        receipt = step["receive"][0]["receipt"]
        receipt["outcomes"] = [dict(receipt["outcomes"][0], target=t) for t in targets]
        async with asyncio.TaskGroup() as group:
            pending = group.create_task(client.call(move))
            message = await asyncio.wait_for(dll.business.get(), 3)
            self.assertEqual(message, {"v": 2, "type": "command", "call": move})
            dll.writer.write(line(step["receive"][0]))
            await dll.writer.drain()
        self.assertEqual(pending.result(), dict(ok=True, data=receipt))
        self.assert_untouched()

        proc.stdin.close()
        await asyncio.wait_for(proc.wait(), 6)
        self.assertEqual(proc.returncode, 0, await proc.stderr.read())
        self.assertFalse(await proc.stdout.read())
        await asyncio.wait_for(dll.pump, 3)
        self.assertTrue(dll.business.empty())
        self.assert_untouched()
        self.assert_port_free()

    async def test_refuses_disabled_or_custom_grant_without_rewriting_it(self):
        for options, expected in (({"enabled": "false"}, b"not_authorized"),
                                  ({"slots": "1,1"}, b"access_conflict"),
                                  ({"slots": "1,11"}, b"access_conflict")):
            with self.subTest(options=options):
                self.configure(**options)
                proc = await self.start()
                out, err = await asyncio.wait_for(proc.communicate(b""), 8)
                self.assertNotEqual(proc.returncode, 0)
                self.assertFalse(out)
                self.assertIn(expected, err)
                self.assertNotIn(KEY.hex().encode(), err)
                self.assertNotIn(b"Traceback", err)
                self.assert_untouched()
                self.assert_port_free()
