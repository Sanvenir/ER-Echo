"""Voice 0.1 external decisions. A provider belongs to one asyncio event loop."""
import asyncio
from contextlib import suppress

import voice_contract as vc
from ._acp import ACP
from ._launch import Child, command
from .speech import filter_intent


def create_provider(kind, *, argv=None, model=None, role=None, panel=False,
                    on_control=None, on_status=None):
    if kind == "console":
        from .console import RoleConsole
        if model is not None:
            raise ValueError("the console chooses its own model")
        return RoleConsole(argv, role, panel, on_control, on_status)
    if role is not None or panel or on_control is not None or on_status is not None:
        raise ValueError("expected console provider")
    if model is not None and (kind == "stdio" or not vc.printable(model, 512)):
        raise ValueError("expected an ACP model id")
    return _Provider(kind, command(kind, argv), model)


class _Provider:
    def __init__(self, kind, argv, model):
        self.kind, self.argv, self.model = kind, argv, model
        self.lock = asyncio.Lock()
        self.child = self.acp = self.scope = None
        self.closing = set()
        self.closed = False
        self.active = None
        self.last_stats = {}
        self._binding_reset = False
        # Console-local counter. Never expose the provider's session identifier.
        self._session_no = 0

    def _detach(self, *, cancel=None):
        if self.child is None:
            return
        child, launch, acp = self.child, self.launch, self.acp
        self.child = self.acp = self.scope = None
        if acp:
            acp.stop()

        async def reap():
            try:
                with suppress(Exception):
                    await launch
                if acp:
                    with suppress(asyncio.CancelledError):
                        await acp.read_task
                if acp or cancel:
                    # Only this detached reaper waits for the retiring peer.
                    # Never read a late reply back into a new decision.
                    with suppress(OSError, TimeoutError, RuntimeError):
                        async with asyncio.timeout(0.1):
                            if cancel:
                                child.proc.stdin.write(vc.encode(cancel))
                            await child.proc.stdin.drain()
                            if cancel:
                                child.proc.stdin.close()
                                await child.proc.wait()
            finally:
                await child.close()

        task = asyncio.create_task(reap())
        self.closing.add(task)
        task.add_done_callback(self.closing.discard)

    async def _connect(self, scope):
        if self.closed:
            raise OSError("voice provider closed")
        if self.child and ((scope and self.scope and self.scope != scope)
                           or self.child.proc.returncode is not None
                           or (self.acp and self.acp.read_task.done())):
            self.last_stats["model_reset"] = ("binding" if scope and self.scope and self.scope != scope
                                              else "offline")
            self._detach()
        if not self.child:
            self.child = Child()
            self.launch = asyncio.create_task(self.child.start(self.kind, self.argv, vc.LIMIT))
            await asyncio.shield(self.launch)
            if self.kind != "stdio":
                self.acp = ACP(self.child)
                await self.acp.open(self.model)
                self._session_no += 1
        elif self.acp and self.acp.session is None:
            self.last_stats["model_reset"] = "retired"
            await self.acp.new_session(self.model)
            self._session_no += 1
        if scope:
            if self._binding_reset:
                self.last_stats.setdefault("model_reset", "binding")
                self._binding_reset = False
            self.scope = scope

    async def _run(self, request, deadline):
        async with asyncio.timeout_at(deadline):
            async with self.lock:
                stdio_pending = False
                try:
                    self.active = asyncio.current_task()
                    stats = self.last_stats = {}
                    start = vc.now_ms() if request is None else request["at_ms"]
                    scope = None if request is None else vc.identity(request)[:2]
                    await self._connect(scope)
                    stats["ready_ms"] = vc.now_ms() - start
                    if request is None:
                        return
                    if self.acp:
                        stats["session_no"] = self._session_no
                    if vc.now_ms() - start >= request["budget_ms"]:
                        raise TimeoutError("voice decision expired")
                    if self.acp:
                        reply = await self.acp.decide(request, stats)
                    else:
                        proc = self.child.proc
                        proc.stdin.write(vc.encode(request))
                        stdio_pending = True
                        await proc.stdin.drain()
                        raw = await proc.stdout.readline()
                        if not raw:
                            raise OSError("role disconnected")
                        reply = vc.loads(raw)
                    if vc.now_ms() - start >= request["budget_ms"]:
                        raise TimeoutError("voice decision expired")
                    accepted = vc.accept(request, reply)
                    intent = filter_intent(accepted, review=request["source"] == "review",
                                           ambient=request["source"] in ("free", "wake"))
                    if "say" in reply["intent"] and "say" not in intent:
                        stats["speech_filtered"] = 1
                    reply = reply | dict(intent=intent)
                    stats["elapsed_ms"] = vc.now_ms() - start
                    stats.setdefault("intent_ms", stats["elapsed_ms"])
                    if stats["elapsed_ms"] >= request["budget_ms"]:
                        raise TimeoutError("voice decision expired")
                    return reply
                except asyncio.CancelledError:
                    if stdio_pending:
                        self._detach(cancel=vc.event("cancel", request["sid"], request["turn"],
                                                     request["epoch"]))
                    elif self.closed or not self.acp or not self.acp.retire():
                        self._detach()
                    raise
                except BaseException:
                    self._detach()
                    raise
                finally:
                    self.active = None

    async def warmup(self):
        await self._bounded(None, 30)

    def idle_scope(self, scope):
        """Only completed ACP conversations can survive a short observation gap."""
        return bool(not self.closed and self.active is None and not self.lock.locked()
                    and self.child and self.child.proc.returncode is None and self.acp
                    and self.acp.session and self.acp.pending is None
                    and not self.acp.read_task.done() and self.scope == scope)

    def resume_scope(self, old, new):
        # The console verifies the game, role, actor and lease before calling.
        # No asynchronous work between checking and moving the idle session.
        if old[0] != new[0] or new[1] <= old[1] or not self.idle_scope(old):
            return False
        self.scope = new
        if self.kind == "dsh":
            self.acp.rebound = True
        return True

    async def prepare_reconnect(self, *, rebind=None):
        """Forget the retired game scope; never send a prompt during recovery."""
        async with self.lock:
            if self.closed:
                return
            if rebind is not None and self.scope:
                # A prompt may have won the race for this lock. A delayed
                # preload must never retire a newer (or unrelated) session.
                if self.scope[0] != rebind[0] or self.scope[1] >= rebind[1]:
                    return
                self._binding_reset = True
            if self.scope:
                self._detach()
            elif rebind is not None and self.child and self.acp and self.acp.session:
                # Multiple load / empty roster / arrival frames share one
                # fresh peer. It has not received a game view or user text.
                if self.child.proc.returncode is None and not self.acp.read_task.done():
                    return
        await self.warmup()

    async def __call__(self, request):
        if vc.validate(request)["kind"] != "decide":
            raise ValueError("expected a voice decision")
        request = vc.loads(vc.encode(request))
        left = request["at_ms"] + request["budget_ms"] - vc.now_ms()
        if left > request["budget_ms"]:
            raise ValueError("future voice request")
        if left <= 0:
            raise TimeoutError("voice decision expired")
        return await self._bounded(request, left / 1000)

    async def _bounded(self, request, seconds):
        try:
            return await self._run(request, asyncio.get_running_loop().time() + seconds)
        except TimeoutError:
            raise TimeoutError("voice provider timed out") from None
        except OSError as exc:
            if str(exc).startswith("ACP "):
                raise
            raise OSError("voice provider unavailable") from None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError,
                RuntimeError, OverflowError):
            raise ValueError("invalid voice provider response") from None

    async def aclose(self):
        self.closed = True
        if self.active:
            self.active.cancel()
        async with self.lock:
            self._detach()
        if self.closing:
            await asyncio.shield(asyncio.gather(*self.closing))
