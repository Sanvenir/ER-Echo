"""Voice 0.1 external decisions. A provider belongs to one asyncio event loop."""
import asyncio
from contextlib import suppress

import voice_contract as vc
from ._acp import ACP
from ._launch import Child, command
from .speech import speakable


def create_provider(kind, *, argv=None, model=None):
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
            self._detach()
        if not self.child:
            self.child = Child()
            self.launch = asyncio.create_task(self.child.start(self.kind, self.argv, vc.LIMIT))
            await asyncio.shield(self.launch)
            if self.kind != "stdio":
                self.acp = ACP(self.child)
                await self.acp.open(self.model)
        elif self.acp and self.acp.session is None:
            await self.acp.new_session(self.model)
        if scope:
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
                    intent = vc.accept(request, reply)
                    if "say" in intent:
                        line = speakable(intent["say"])
                        if line is None:
                            stats["speech_filtered"] = 1
                        reply = reply | dict(intent={} if line is None else dict(say=line))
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
