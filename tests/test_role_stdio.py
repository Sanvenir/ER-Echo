"""Real child pipes, synthetic tools and fake adapters only. No sockets or credentials."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from agent.replay import exchanges
from agent.stdio import DEFAULT_SESSION, ROOT, LocalAgent, Session, decode, validate


def launch(*args):
    return subprocess.run([sys.executable, "-B", "-m", "agent", *args], cwd=ROOT,
                          capture_output=True, stdin=subprocess.DEVNULL, timeout=12, encoding="utf-8")


class ProcessTests(unittest.TestCase):
    def test_demo(self):
        proc = launch("replay")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr.count("simulation "), 6)
        self.assertEqual(proc.stderr.count("submit "), 2)
        receipts = [json.loads(line.removeprefix("receipt ")) for line in proc.stderr.splitlines()
                    if line.startswith("receipt ")]
        self.assertEqual([r["outcomes"][0]["code"] for r in receipts], ["queued", "arrived"] * 2)
        self.assertEqual(proc.stdout.splitlines(), ["我到你身边了。", "留神，先喘口气。"])

    def test_external_fake_adapter_recall_then_speech(self):
        fake = """
import sys, json
turn = json.load(sys.stdin.buffer)
if turn["result"]:
    assert turn["result"]["outcomes"][0]["code"] == "arrived"
    assert turn["actions"] == []
    assert [a["distance_m"] for a in turn["party"]] == [2, 2.8]
    print('{"say":"arrived"}')
else:
    assert turn["events"][0]["kind"] == "player_low_hp"
    assert turn["goal"] is None
    print('{"action":"recall"}')
"""
        proc = launch("replay", "--model", sys.executable, "-B", "-c", fake)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "arrived")
        self.assertEqual(proc.stderr.count("submit "), 1)
        invalid = launch("replay", "--model", sys.executable, "-B", "-c", "input();print('null')")
        self.assertNotEqual(invalid.returncode, 0)
        self.assertFalse(invalid.stdout)

    def test_live_entry_with_both_local_stubs(self):
        # The session sees no test metadata. The model sees only a projected turn + Skill.
        with TemporaryDirectory(prefix="role pipes ") as tmp:
            path = Path(tmp)
            data = exchanges("recall")
            paused = deepcopy(data[2][1])
            paused["data"]["control"] = "paused"
            paused["data"]["context"].update(snapshot_seq=11, sample_ms=10100, control_seq=4)
            (path / "pairs.json").write_text(json.dumps([data, paused]), "utf-8")
            cli = path / "client.py"
            cli.write_text("""
import json, sys, time
from pathlib import Path
root = Path(__file__).parent
pairs, paused = json.loads((root / 'pairs.json').read_text('utf8'))
seen = False
count = 0
for line in sys.stdin.buffer:
    cmd = json.loads(line)
    with (root / 'calls').open('a') as out:
        print(cmd['tool'], file=out)
    if cmd['tool'] == 'get_battlefield':
        reply = paused if count > 10 else pairs[2 if seen else 0][1]
    elif cmd['tool'] == 'wait_events':
        time.sleep(0.05)
        count += 1
        reply = pairs[1][1]
        if seen:
            reply['data']['events'] = []
        seen = True
    else:
        raise RuntimeError('unexpected write')
    print(json.dumps(reply), flush=True)
(root / 'closed').touch()
""", "utf-8")
            model = path / "local model.py"
            model.write_text("""
import json, sys
data = json.loads(sys.stdin.buffer.read())
assert data['actors'] == [{'slot':2, 'actor_id':'A2'}]
assert 'er-echo-role' in data.pop('skill')
assert data['events'] == [{'kind':'player_low_hp', 'subject':None}]
assert not {'frames', 'call', 'reply', 'context', 'request_id', 'grants', 'case'} & data.keys()
print('{"say":"present"}')
""", "utf-8")
            config = path / "session.json"
            config.write_text(json.dumps([sys.executable, "-B", str(cli)]), "utf-8")
            proc = launch("run", "--mode", "C", "--slots", "2", "--session", str(config),
                          "--model", sys.executable, "-B", str(model))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.splitlines(), ["present"])
            self.assertIn("paused", proc.stderr)
            self.assertTrue((path / "closed").exists())
            calls = (path / "calls").read_text().splitlines()
            self.assertEqual(calls, ["get_battlefield"] + ["wait_events", "get_battlefield"] * 11)

    def test_eof_before_and_during_write_is_explicit_and_never_retried(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            for during_write in (False, True):
                start = json.dumps(exchanges("recall")[0][1])
                raw = path / "calls"
                script = f"""
import json,sys
from pathlib import Path
log = Path({str(raw)!r})
for line in sys.stdin:
    with log.open("a") as f:
        print(json.loads(line)["tool"], file=f)
    if {during_write!r} and json.loads(line)["tool"] == "get_battlefield":
        print({start!r}, flush=True)
    else:
        break
"""
                cmd = path / "argv.json"
                cmd.write_text(json.dumps([sys.executable, "-B", "-c", script]), "utf8")
                raw.write_text("", "utf8")
                proc = launch("run", "--session", str(cmd), "--mode", "A", "--slots", "2", "--order", "recall")
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn("disconnected", proc.stderr)
                self.assertEqual("unknown_result" in proc.stderr, during_write)
                self.assertNotIn("Traceback", proc.stderr)
                self.assertEqual(raw.read_text().splitlines(), ["get_battlefield"] + ["move"] * during_write)

    def test_no_fallback_model(self):
        self.assertEqual(DEFAULT_SESSION[-3:], ("-m", "bridge.agent_cli", "session"))
        proc = launch("run", "--slots", "2", "--mode", "C")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("require --model", proc.stderr)

    def test_contract_examples_and_corrupt_replies(self):
        for name in ("recall", "partial", "cancel", "duplicate", "gap", "open", "party_only",
                     "interrupt", "wall_clear", "wall_hidden", "overflow", "lookup", "lost_final"):
            for call, reply in exchanges(name):
                validate(call["tool"] + "Call", call)
                validate(call["tool"] + "Output", reply)
        for line in (b'{"ok":true,"ok":false}\n', b'NaN\n', b'1e9999\n',
                     b"{}" + b" " * 65535 + b"\n", b"{}", b'"\xff"\n'):
            with self.assertRaises(ValueError):
                decode(line)
        for change in ({"ref": "private"}, {"candidates": []}, {"cursor": True}, {"cursor": 1.0}):
            bad = exchanges("recall")[0][1]
            bad["data"].update(change)
            with self.assertRaises(ValueError):
                validate("get_battlefieldOutput", bad)


class PipeTests(unittest.IsolatedAsyncioTestCase):
    async def test_bad_reply_does_not_reach_consumer(self):
        reply = exchanges("recall")[0][1]
        reply["data"]["contacts"][0]["ref"] = "hidden"
        script = f"input();print({json.dumps(reply)!r})"
        async with Session([sys.executable, "-B", "-c", script]) as call:
            with self.assertRaisesRegex(ValueError, r"^invalid 1\.[012] get_battlefieldOutput$"):
                await call("get_battlefield")

    async def test_model_eof_errors_and_cancellation(self):
        for script in ("print('{}');print('{}')", "print('not-json')", "print('{}');exit(1)"):
            with self.assertRaises(ValueError):
                await LocalAgent([sys.executable, "-B", "-c", "input();" + script])({})
        with TemporaryDirectory() as tmp:
            mark = Path(tmp) / "started"
            script = f"import time;input();open({str(mark)!r},'w').close();time.sleep(20)"
            model = LocalAgent([sys.executable, "-B", "-c", script])
            async with asyncio.timeout(4):
                task = asyncio.create_task(model({}))
                while not mark.exists():
                    await asyncio.sleep(0.02)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
