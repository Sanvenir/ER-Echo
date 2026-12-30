"""Local-only Voice 0.1 tests. The fake processes have no imports from the project."""
import asyncio
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from harness import create_provider
import voice_contract as vc


def decide(turn=1, text="hello", *, sid="sample", epoch=0, budget=3500):
    sample = Path(__file__).parent / "fixtures/voice/messages.json"
    msg = next(m for m in json.loads(sample.read_text("utf8")) if m["kind"] == "decide")
    return vc.event("decide", sid, turn, epoch, source="player", text=text,
                    view=msg["view"], budget_ms=budget)


ROLE = r'''
import json, os, sys, time
assert os.listdir(".") == []
assert "ER_ECHO_TOKEN" not in os.environ and "OPENAI_API_KEY" not in os.environ
for i,line in enumerate(sys.stdin.buffer,1):
    r=json.loads(line)
    assert r["kind"]=="decide"
    assert "ER_ECHO_TOKEN" not in line.decode()
    key=r["text"]
    if key=="die":
        sys.exit(1)
    if key=="slow":
        time.sleep(0.6)
    if key=="stderr":
        sys.stderr.write("private" * 100000)
    if key=="spam":
        sys.stdout.buffer.write(b"z"*900000+b"\n")
        sys.stdout.flush()
        continue
    if key=="invalid":
        print("private non-JSON",flush=True)
        continue
    a={k:r[k] for k in ("v","sid","epoch","turn","at_ms")}
    a.update(kind="reply",intent={"say":str(i)})
    if key=="bad_turn": a["turn"]+=1
    if key=="bad_sid": a["sid"]="notmine"
    if key=="bad_epoch": a["epoch"]+=1
    if key=="early": a["at_ms"]-=1
    if key=="extra": a["diagnostics"]="private"
    if key=="illegal": a["intent"]={"action":"cancel"}
    raw=json.dumps(a)
    if key=="duplicate": raw=raw[:-1]+',"turn":1}'
    if key=="two": raw+="\n"+raw
    print(raw,flush=True)
'''


class Harness(unittest.IsolatedAsyncioTestCase):
    def role(self):
        p = create_provider("stdio", argv=[sys.executable, "-B", "-u", "-c", ROLE])
        self.addAsyncCleanup(p.aclose)
        return p

    def test_factory(self):
        for kind, argv in (("other", []), ("stdio", None), ("stdio", []), ("stdio", "echo"),
                           ("stdio", [""]), ("dsh", ["x", 1]), ("mcode", ["\0"])):
            with self.subTest(kind=kind, argv=argv), self.assertRaises(ValueError):
                create_provider(kind, argv=argv)
        with self.assertRaises(ValueError):
            create_provider("stdio", argv=["echo"], model="fake")
        with self.assertRaises(ValueError):
            create_provider("mcode", model="")

    async def test_reuse_and_context_reset(self):
        p = self.role()
        with patch.dict(os.environ, ER_ECHO_TOKEN="private", OPENAI_API_KEY="private"):
            await p.warmup()
        cwd = p.child.cwd
        await p.warmup()
        for i, (sid, epoch, count) in enumerate((("a", 0, 1), ("a", 0, 2),
                                                  ("a", 1, 1), ("b", 1, 1)), 1):
            req = decide(i, "stderr", sid=sid, epoch=epoch)
            self.assertEqual(vc.accept(req, await p(req)), {"say": str(count)})
        await p.aclose()
        await p.aclose()
        self.assertFalse(cwd.exists())
        with self.assertRaises(OSError):
            await p(decide(5))

    async def test_invalid_stdout_is_not_reused(self):
        p = self.role()
        for key in ("bad_turn", "bad_sid", "bad_epoch", "early", "extra", "illegal",
                    "duplicate", "invalid", "spam", "die"):
            with self.subTest(key=key):
                with self.assertRaises((ValueError, OSError)) as failed:
                    await p(decide(text=key))
                self.assertNotIn("private", str(failed.exception))
                self.assertIsNone(p.child)
        self.assertEqual((await p(decide(2)))["intent"], {"say": "1"})

    async def test_surplus_reply_cannot_answer_next_turn(self):
        p = self.role()
        await p(decide(text="two"))
        with self.assertRaises(ValueError):
            await p(decide(2))
        self.assertEqual((await p(decide(3)))["intent"], {"say": "1"})

    async def test_cancel_detaches_without_waiting_for_reply(self):
        p = self.role()
        await p.warmup()
        old = p.child.proc
        task = asyncio.create_task(p(decide(text="slow")))
        await asyncio.sleep(0.03)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, 0.3)
        self.assertIsNone(p.child)
        self.assertEqual((await p(decide(2)))["intent"], {"say": "1"})
        await p.aclose()
        self.assertIsNotNone(old.returncode)

    async def test_close_while_pending(self):
        p = self.role()
        await p.warmup()
        task = asyncio.create_task(p(decide(text="slow")))
        await asyncio.sleep(0.02)
        await asyncio.gather(p.aclose(), p.aclose())
        self.assertTrue(task.cancelled())
        self.assertIsNone(p.child)

    async def test_budget_includes_queue_and_request_age(self):
        p = self.role()
        with self.assertRaises(TimeoutError):
            await p(decide() | dict(at_ms=1))
        with self.assertRaises(ValueError):
            await p(decide() | dict(at_ms=vc.now_ms()+5000))
        with self.assertRaises(ValueError):
            await p(vc.event("cancel", "x", 1, 0))
        self.assertIsNone(p.child)
        await p.warmup()
        slow = asyncio.create_task(p(decide(text="slow", budget=200)))
        await asyncio.sleep(0.02)
        with self.assertRaises(TimeoutError):
            await p(decide(2, budget=20))
        self.assertIsNotNone(p.child)
        with self.assertRaises(TimeoutError):
            await slow
        self.assertEqual((await p(decide(3)))["intent"], {"say": "1"})

    async def test_missing_program_does_not_leak_path(self):
        p = create_provider("stdio", argv=["no_such_private_role_82770"])
        with self.assertRaises(OSError) as failure:
            await p.warmup()
        self.assertNotIn("private_role", str(failure.exception))
        await p.aclose()
