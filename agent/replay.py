"""Local demonstration. Only the fake tool process reads the public replay pairs."""
import asyncio
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from .host import Host
from .role import Role
from .stdio import ROOT, Session


def exchanges(name):
    fixture = json.loads((ROOT / "tests/fixtures/agent/v1.json").read_text("utf-8"))
    case = next(c for c in fixture["cases"] if c["name"] == name)
    return [(s["call"], s["reply"]) for s in case["steps"] if "call" in s]


class Script:
    """A tape of synthetic decisions. No fallback policy in a live session."""

    def __init__(self, *intents):
        self.intents = list(intents)

    async def __call__(self, _):
        return self.intents.pop(0)


async def replay(emit, model=None):
    recall = {"action": "recall"}
    speak = {"say": "我到你身边了。"}
    cases = [
        ("A", Role((2,), "A"), Script()),
        ("B", Role((2,), "B"), Script()),
        ("B/protect", Role((2,), "B", "protect"), Script(recall, {})),
        ("C/recall", Role((2,)), Script(recall, speak)),
        ("C/quiet", Role((2,)), Script({})),
        ("C/warn", Role((2,)), Script({"say": "留神，先喘口气。"})),
    ]
    if model is not None:
        cases = [("C/external", Role((2,)), model)]
    def record(kind, value):
        emit(kind, value)
        if kind in ("discard", "error") or (kind == "decision" and value == "invalid"):
            raise ValueError("simulation did not finish cleanly")

    with TemporaryDirectory(prefix="echo_role_") as tmp:
        path = Path(tmp) / "public.json"
        path.write_text(json.dumps(exchanges("recall")), encoding="utf-8")
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("fake_session.py"))]
        for label, role, decide in cases:
            emit("simulation", label)
            async with Session(cmd, cwd=tmp) as call:
                host = Host(role, call, decide, record)
                try:
                    await host.start()
                    deadline = monotonic() + 6
                    while True:
                        await host.step()
                        if not (host.turn or host.pending or host.result or host.events):
                            break
                        if monotonic() > deadline:
                            raise TimeoutError("replay deadline")
                        await asyncio.sleep(0.01)
                    if isinstance(decide, Script) and decide.intents:
                        raise AssertionError("unconsumed replay decision")
                finally:
                    await host.close()
