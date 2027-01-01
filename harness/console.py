"""Dedicated, replaceable game console. No Bridge, network or private-chat client."""
import asyncio
from collections import deque
from contextlib import suppress
from pathlib import Path
import re
import secrets
import sys

import voice_contract as vc
from ._acp import decode
from ._launch import Child, command
from .speech import filter_intent


VERSION = "echo-console/1"
_ACTION = ("recall", "cancel", "focus", "gesture", "cast", "set_rule", "position",
           "orders", "say", "silent")
_MIC = ("opening", "recording", "muted", "offline", "closed", "replay_ready", "load_failed")
_OUTPUT = ("synthesizing", "playing", "idle", "stopped", "released", "failed")
_SECRET = re.compile(r"^(?:--?|/)?(?:api[-_]?key|access[-_]?token|token|secret|password|"
                     r"authorization|bearer)(?:$|[:=\s])", re.I)


def _project(kind, data, binding):
    """Accept host diagnostics, export only fresh, enumerated public facts.

    The key stays local. Never forward request/actor IDs, free text or traces.
    """
    if kind == "interrupt":
        return None, {}
    vc.require(type(data) is dict)
    if kind == "audio":
        vc.require(data["state"] in _MIC)
        return None, dict(state=data["state"])
    if kind == "session":
        vc.require(data.keys() == {"paused", "muted", "quiet", "replay"}
                   and all(type(flag) is bool for flag in data.values()))
        return None, data.copy()
    if kind == "submit":
        vc.game_validate("id", data["request_id"])
        vc.require(data["tool"] in ("move", "cancel", "position", "focus", "cast", "set_rule", "gesture")
                   and type(data["targets"]) is list and 1 <= len(data["targets"]) <= 10)
        slots = [target["slot"] for target in data["targets"]]
        vc.require(all(vc.integer(s, 1, 10) and s in binding["slots"] for s in slots)
                   and len(set(slots)) == len(slots))
        return None, dict(tool=data["tool"], slots=slots)
    if kind == "receipt":
        vc.game_validate("receipt", data)
        rows = [dict(slot=r["target"]["slot"], state=r["state"], code=r["code"])
                for r in data["outcomes"]]
        return None, dict(outcomes=rows)
    vc.require(vc.integer(data["epoch"]) and data["epoch"] == binding["epoch"]
               and vc.integer(data["turn"], 1))
    turn = data["turn"]
    if kind == "voice_decision":
        vc.require(data["source"] in ("local", "provider") and data["action"] in _ACTION)
        return (kind, data["source"], turn), dict(source=data["source"], turn=turn,
                                                  action=data["action"])
    vc.require(kind in ("playback", "played") and vc.integer(data["part"], 1, 16))
    part = data["part"]
    if kind == "played":
        vc.require(data["status"] in ("done", "failed", "interrupted"))
        return (kind, turn, part), dict(turn=turn, part=part, status=data["status"])
    vc.require(data["state"] in _OUTPUT)
    return (kind, turn, part, data["state"]), dict(turn=turn, part=part, state=data["state"])


class _Link:
    """One child, one binding and one sequence per direction. No replay spool."""
    def __init__(self, binding):
        self.binding = binding
        self.child = Child()
        self.token = secrets.token_hex(16)
        self.tx = self.rx = 0
        self.pending = None
        self.done = asyncio.Event()
        self.ready = False
        self.turn_info = False
        self.experiences = self.recalling = False

    def send(self, kind, data):
        raw = vc.encode(dict(v=VERSION, link=self.token, seq=self.tx + 1, kind=kind, data=data))
        vc.require(len(raw) <= vc.LIMIT)
        stream = self.child.proc.stdin
        # A panel that stops reading must never take the game loop with it.
        if stream.is_closing() or stream.transport.get_write_buffer_size() > vc.LIMIT:
            raise OSError("console pipe unavailable")
        stream.write(raw)
        self.tx += 1

    async def read(self):
        raw = await self.child.proc.stdout.readline()
        vc.require(len(raw) <= vc.LIMIT and raw.endswith(b"\n"))
        msg = decode(raw)
        vc.require(type(msg) is dict and msg.keys() == {"v", "link", "seq", "kind", "data"}
                   and msg["v"] == VERSION and msg["link"] == self.token
                   and vc.integer(msg["seq"], 1, self.rx + 1)
                   and type(msg["data"]) is dict and type(msg["kind"]) is str)
        if msg["seq"] <= self.rx:
            return None, None
        self.rx += 1
        return msg["kind"], msg["data"]

    def cancel(self):
        if self.pending:
            request, future = self.pending
            self.pending = None
            if not future.done():
                future.set_result(None)
            try:
                self.send("cancel", vc.event("cancel", request["sid"], request["turn"], request["epoch"]))
            except (OSError, RuntimeError, ValueError):
                self.done.set()

    def stop(self):
        self.done.set()
        self.cancel()

    async def cleanup(self, reason):
        try:
            if self.ready:
                with suppress(OSError, RuntimeError, ValueError, TimeoutError):
                    self.send("close", dict(reason=reason))
                    self.child.proc.stdin.close()
                    await asyncio.wait_for(self.child.proc.wait(), .12)
        finally:
            await self.child.close()


class RoleConsole:
    """Lifecycle methods and callbacks all run on the host's event loop."""
    def __init__(self, argv, role, panel, on_control, on_status):
        vc.require(type(panel) is bool and all(f is None or callable(f) for f in (on_status, on_control)))
        self.demo = argv is None
        if self.demo:
            argv = [sys.executable, "-I", "-B", "-S", "-u", str(Path(__file__).with_name("demo_console.py"))]
        self.argv = command("stdio", argv)
        vc.require(not any(_SECRET.match(arg.strip()) for arg in self.argv))
        self.role = self._role("scout" if role is None else role)
        self.panel, self.control, self.status = panel, on_control, on_status
        self.binding = self.link = self.runner = None
        self.state = "idle"
        self.closed = False
        self.dropped = self.connections = self.last_turn = 0
        self.last_stats = {}
        self.origin = None
        self.journal = None
        self.verified_recall = None
        self.seen = deque(maxlen=128)
        self.submissions = {}
        self.snapshot = {}
        self.wake = asyncio.Event()
        self.settled = asyncio.Event()

    def _role(self, role):
        vc.require(type(role) is str and re.fullmatch("[A-Za-z0-9_-]{1,64}", role))
        vc.require(not self.demo or role in ("scout", "guard"))
        return role

    def describe(self):
        return dict(state=self.state, role=self.role, panel=self.panel,
                    epoch=self.binding["epoch"] if self.binding else 0,
                    connections=self.connections, dropped=self.dropped)

    def note_input(self, sid, epoch, turn, origin, *, practice=False):
        """Metadata for just the matching request, never a session/panel event."""
        vc.require(not self.panel and origin in ("text", "ptt", "open", "wake", "free")
                   and type(practice) is bool and vc.integer(turn, 1))
        self.origin = (sid, epoch, turn), dict(turn=turn, origin=origin, practice=practice)

    @property
    def memory_available(self):
        link = self.link
        return bool(self.journal and not self.panel and not self.closed and link and link.ready
                    and link.experiences and link.binding is self.binding and not link.done.is_set())

    @property
    def recalling(self):
        return self.memory_available and self.link.recalling

    def set_recall(self, enabled):
        """One link only. Invalidate pending replies and the peer's conversational context."""
        if not self.memory_available:
            return not enabled
        link = self.link
        if link.recalling:
            link.recalling = False
            link.cancel()
            try:
                link.send("event", dict(name="memory_reset", detail={}))
            except (OSError, RuntimeError, ValueError):
                link.stop()
        link.recalling = enabled and not link.done.is_set()
        return link.recalling == enabled

    def _state(self, state):
        if self.state != state:
            self.state = state
            if self.status:
                self.status(self.describe())

    def bind(self, sid, epoch, *, slots, mode, talk, listen, tts, role=None):
        vc.event("cancel", sid, 1, epoch)
        vc.require(not self.closed and mode in ("A", "B", "C") and talk in ("A", "B", "C")
                   and listen in ("text", "ptt", "wake", "open", "free") and tts in ("off", "silent", "sapi")
                   and type(slots) in (tuple, list) and len(slots) <= 10
                   and all(vc.integer(s, 1, 10) for s in slots) and len(slots) == len(set(slots)))
        role = self.role if role is None else self._role(role)
        binding = dict(role=role, panel=self.panel, sid=sid, epoch=epoch, slots=sorted(slots),
                       mode=mode, talk=talk, listen=listen, tts=tts)
        if self.binding == binding:
            return
        if self.binding and self.binding["sid"] == sid:
            vc.require(epoch >= self.binding["epoch"])
            if self.binding["listen"] != listen:
                self.snapshot.pop("audio", None)
        else:
            self.last_turn = 0
            self.snapshot.clear()
        if self.link:
            self.link.stop()
        self.role, self.binding = role, binding
        self.origin = None
        self.seen.clear()
        self.submissions.clear()
        self.settled.set()
        self.settled = asyncio.Event()
        self.wake.set()
        if self.runner:
            self._state("connecting")

    async def warmup(self):
        vc.require(self.binding and not self.closed)
        if self.runner is None:
            self.runner = asyncio.create_task(self._run())
        await asyncio.wait_for(self.settled.wait(), 2)
        if self.state not in ("online", "busy"):
            raise OSError("console unavailable")

    def notify(self, kind, data):
        """Sync, best effort. Only session and microphone state survive a disconnect."""
        if self.closed or not self.binding:
            return False
        try:
            key, detail = _project(kind, data, self.binding)
        except (KeyError, ValueError, TypeError, AttributeError):
            return False
        if kind in ("audio", "session"):
            if self.snapshot.get(kind) == detail:
                return False
            self.snapshot[kind] = detail
        if kind == "submit":
            key = data["request_id"]
            if key in self.submissions:
                return False
            if len(self.submissions) == 128:
                del self.submissions[next(iter(self.submissions))]
            self.submissions[key] = detail["slots"], 0
        elif kind == "receipt":
            key = data["request_id"]
            slots, revision = self.submissions.get(key, (None, 0))
            if data["revision"] <= revision or [r["slot"] for r in detail["outcomes"]] != slots:
                return False
            self.submissions[key] = slots, data["revision"]
        elif key:
            if key in self.seen:
                return False
            self.seen.append(key)
        link = self.link
        if link and link.ready and not link.done.is_set():
            try:
                link.send("event", dict(name=kind, detail=detail))
                return True
            except (OSError, RuntimeError, ValueError):
                link.stop()
        if kind in ("audio", "session"):
            return True
        self.dropped += 1
        return False

    def _incoming(self, link, kind, data):
        if kind is None:  # Duplicate sequence.
            self.dropped += 1
        elif kind == "status":
            vc.require(data.keys() == {"state"} and data["state"] in ("online", "busy", "offline"))
            if data["state"] == "offline":
                link.stop()
            else:
                self._state(data["state"])
        elif kind == "control" and not self.panel:
            vc.require(data.keys() == {"action"} and data["action"] in ("mute", "quiet", "skip", "pause", "end"))
            if self.control:
                self.control(data["action"])
        elif kind == "dialogue" and link.turn_info and not self.panel:
            vc.require(data.keys() == {"turn", "state"} and vc.integer(data["turn"], 1)
                       and data["state"] in ("answered", "skipped", "unavailable", "timeout", "invalid"))
            if link.pending and data["turn"] == link.pending[0]["turn"]:
                self.last_stats["dialogue"] = data["state"]
        elif kind == "reply" and not self.panel:
            vc.require(vc.validate(data)["kind"] == "reply")
            if not link.pending or vc.identity(link.pending[0]) != vc.identity(data):
                self.dropped += 1
                return
            request, future = link.pending
            vc.accept(request, data)
            link.pending = None
            if not future.done():
                future.set_result(data)
        else:
            raise ValueError("unsupported console message")

    async def _read(self, link):
        try:
            link.send("open", link.binding)
            kind, data = await asyncio.wait_for(link.read(), 5)
            if not self.panel and data.get("turn_info") is True:
                link.turn_info = data.pop("turn_info")
            if not self.panel and data.get("experiences") is True:
                link.experiences = data.pop("experiences")
            vc.require(kind == "ready" and data == dict(role=self.role, panel=self.panel)
                       and type(data["panel"]) is bool)
            if link.done.is_set():
                return
            link.ready = True
            for name, detail in self.snapshot.items():
                link.send("event", dict(name=name, detail=detail))
            self.connections += 1
            self.settled.set()
            self._state("online")
            count, start = 0, vc.now_ms()
            while not link.done.is_set():
                kind, data = await link.read()
                if link.done.is_set():
                    return
                now = vc.now_ms()
                if now - start >= 1000:
                    count, start = 0, now
                count += 1
                vc.require(count <= 64)
                self._incoming(link, kind, data)
                await asyncio.sleep(0)
        finally:
            link.stop()

    async def _run(self):
        delay = .25
        while not self.closed:
            self.wake.clear()
            binding = self.binding
            link = reader = None
            try:
                self._state("connecting")
                self.link = link = _Link(binding)
                await link.child.start("stdio", self.argv, vc.LIMIT)
                if not link.done.is_set():
                    reader = asyncio.create_task(self._read(link))
                    await link.done.wait()
            except (OSError, RuntimeError, ValueError):
                pass
            finally:
                self.link = None
                if not self.closed and self.binding is binding:
                    self.settled.set()
                    self._state("offline")
                if reader:
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)
                if link:
                    reason = "closed" if self.closed else "rebind" if self.wake.is_set() else "offline"
                    with suppress(OSError, RuntimeError):
                        await link.cleanup(reason)
            if self.closed:
                break
            if self.wake.is_set():
                delay = .25
                continue
            with suppress(TimeoutError):
                await asyncio.wait_for(self.wake.wait(), delay)
            delay = min(5, delay * 2) if not link or not link.ready else .25

    async def __call__(self, request):
        vc.require(vc.validate(request)["kind"] == "decide" and self.binding and not self.panel)
        request = vc.loads(vc.encode(request))
        binding = self.binding
        vc.require((request["sid"], request["epoch"]) == (binding["sid"], binding["epoch"])
                   and request["view"]["mode"] == binding["mode"]
                   and set(request["view"]["slots"]) == set(binding["slots"])
                   and request["turn"] > self.last_turn and request["at_ms"] <= vc.now_ms())
        self.last_turn = request["turn"]
        self.verified_recall = None
        recalled = None
        origin, self.origin = self.origin, None
        stats = self.last_stats = {}
        deadline = request["at_ms"] + request["budget_ms"]
        if deadline <= vc.now_ms():
            raise TimeoutError("console decision expired")
        async with asyncio.timeout((deadline - vc.now_ms()) / 1000):
            if not self.settled.is_set() and not self.closed:
                await self.warmup()
            link = self.link
            if (self.closed or not link or link.binding is not binding or link.done.is_set()
                    or self.state != "online" or link.pending):
                raise OSError("console unavailable")
            stats["ready_ms"] = vc.now_ms() - request["at_ms"]
            if deadline <= vc.now_ms():
                raise TimeoutError("console decision expired")
            future = asyncio.get_running_loop().create_future()
            try:
                if link.turn_info and request["source"] != "event":
                    vc.require(origin and origin[0] == vc.identity(request)
                               and (origin[1]["origin"] in ("text", binding["listen"])
                                    or origin[1]["origin"] == "ptt" and binding["listen"] in ("free", "wake")))
                    link.send("event", dict(name="input", detail=origin[1]))
                if (self.recalling and binding["talk"] in ("B", "C") and request["source"] == "player"
                        and request["view"]["can_speak"] and not request["view"]["actions"]):
                    from voice_store import StoreError
                    try:
                        item = self.journal.recall(request["text"])
                    except StoreError:
                        item = None
                        stats["memory_unavailable"] = 1
                    if item:
                        if item["source"] == "receipt":
                            recalled = item
                        link.send("event", dict(name="experience",
                                                detail=dict(turn=request["turn"], **item)))
                link.send("decide", request)
                link.pending = request, future
                reply = await future
            except asyncio.CancelledError:
                link.cancel()
                raise
            except (OSError, RuntimeError):
                link.stop()
                raise OSError("console unavailable") from None
            if reply is None or link.done.is_set():
                raise OSError("console disconnected")
            intent = vc.accept(request, reply)
            if recalled and intent.keys() == {"say"}:
                # Only the exact journal fact (and optional saved note) is
                # grounded. Never treat a model's claim to remember as proof.
                fact, note = recalled["fact"], recalled["note"]
                if intent["say"] == fact or (note and intent["say"] == fact + f"你补充过「{note}」。"):
                    self.verified_recall = vc.identity(request)
            intent = filter_intent(intent, review=request["source"] == "review"
                                   or self.verified_recall == vc.identity(request))
            if binding["talk"] == "A":
                intent.pop("say", None)
            if "say" in reply["intent"] and "say" not in intent:
                stats["speech_filtered"] = 1
            reply["intent"] = intent
            stats["elapsed_ms"] = stats["intent_ms"] = vc.now_ms() - request["at_ms"]
            return reply

    async def aclose(self):
        self.closed = True
        self.settled.set()
        self.wake.set()
        if self.link:
            self.link.stop()
        self._state("closed")
        if self.runner:
            await asyncio.shield(self.runner)
