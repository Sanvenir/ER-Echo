"""Windows cross-language test. Optionally point --plugin at a staged Setup install."""
import asyncio
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT
if __name__ == "__main__" and sys.argv[1:2] == ["--plugin"]:
    PLUGIN = Path(sys.argv[2]).resolve(strict=True)
    assert (PLUGIN / "er_echo.dll").is_file()
sys.path.insert(0, str(PLUGIN))
from agent.host import Host
from agent.role import Role
from agent.stdio import LocalAgent, Session
from test_bridge_traces import KEY, running


async def exercise():
    async with running(slots=(2,)) as (server, folder):
        server.bridge.clock = time.monotonic
        (folder / "game.key").write_text(KEY.hex(), encoding="ascii")
        game = await asyncio.create_subprocess_exec(
            "cargo", "test", "--locked", "--offline", "--lib", "agent::native_test::recall",
            "--", "--ignored", "--exact", cwd=ROOT / "mod",
            env=dict(os.environ, ECHO_TEST_PORT=str(server.game_port), ECHO_TEST_DIR=str(folder)))
        try:
            while not server.bridge.view:
                if game.returncode is not None:
                    raise RuntimeError("Rust client exited before first frame")
                await asyncio.sleep(.05)
            log = []

            def record(kind, data):
                print(kind, ascii(data), flush=True)
                log.append((kind, data))

            assert Path(sys.modules["agent.host"].__file__).resolve().is_relative_to(PLUGIN)
            assert Path(sys.modules["bridge.agent_server"].__file__).resolve().is_relative_to(PLUGIN)
            model = LocalAgent([sys.executable, "-B", str(Path(__file__).resolve()), "--decide"])
            with patch.dict(os.environ, ER_ECHO_AGENT_DIR=str(folder)):
                async with Session(cwd=PLUGIN) as call:
                    role = Host(Role((2,)), call, model, record)
                    try:
                        async with asyncio.timeout(10):
                            await role.start()
                            while not any(k == "say" for k, _ in log):
                                await role.step()
                        assert [v["tool"] for k, v in log if k == "submit"] == ["move"]
                        result = [v for k, v in log if k == "receipt"][-1]
                        assert result["revision"] == 3
                        assert result["outcomes"] == [dict(target={"slot": 2, "actor_id": "A2"},
                                                            state="completed", code="arrived")]
                        assert [a["distance_m"] for a in role.field["party"]] == [2, 2.8]
                    finally:
                        await role.close()
        finally:
            status = await asyncio.wait_for(game.wait(), 20)
        assert status == 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--decide"]:
        # Controlled decision fixture. No real game or language model in this test.
        from agent.stdio import decode, encode
        obs = decode(sys.stdin.buffer.readline())
        if obs["result"]:
            assert obs["result"]["outcomes"][0]["code"] == "arrived"
            answer = {"say": "I'm here."}
        else:
            assert any(e["kind"] == "player_low_hp" for e in obs["events"])
            answer = {"action": "recall"}
        sys.stdout.buffer.write(encode(answer))
    else:
        asyncio.run(exercise())
