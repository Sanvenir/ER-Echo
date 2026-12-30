"""B's actual CLI plus R's host against a synthetic two-companion world."""
import asyncio
import os
import unittest
from unittest.mock import patch

from agent.host import Host
from agent.role import Role
from agent.stdio import Session
from test_bridge_recall import simulate
from test_bridge_traces import running, until


class AgentIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_c_recall_without_another_player_message(self):
        log = []
        async def choose(obs):
            if obs["result"]:
                return {"say": "I'm here."}
            self.assertIn("player_low_hp", [e["kind"] for e in obs["events"]])
            return {"action": "recall"}

        async with running(slots=(2,)) as (server, folder):
            game = asyncio.create_task(simulate(server, delay=0.65))
            await until(lambda: server.bridge.view)
            with patch.dict(os.environ, ER_ECHO_AGENT_DIR=str(folder)):
                async with Session() as call:
                    host = Host(Role((2,)), call, choose, lambda k, v: log.append((k, v)))
                    try:
                        async with asyncio.timeout(8):
                            await host.start()
                            while not any(k == "say" for k, _ in log):
                                await host.step()
                        self.assertEqual([v["tool"] for k,v in log if k == "submit"], ["move"])
                        final = [v for k,v in log if k == "receipt"][-1]
                        self.assertEqual(final["outcomes"][0]["code"], "arrived")
                        self.assertEqual(final["outcomes"][0]["target"]["slot"], 2)
                        self.assertEqual([m["distance_m"] for m in host.field["party"]], [2, 2.8])
                    finally:
                        await host.close()
            await asyncio.wait_for(game, 3)
