"""Resident loopback Bridge for ER Echo Agent 1.0 through 1.2, game NDJSON v2."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import suppress
import hmac
import os
import queue
import secrets
import socket
import sys
import threading

from .agent_contract import LIMIT, VERSION, WIRE, decode, error, line, valid
from .agent_local import HOST, authenticate, directory, initialize
from .agent_state import Bridge

HANDSHAKE_TIMEOUT = 5
LEASE_INTERVAL = 0.5
# The M1 DLL accepts this controller only, including on read-only leases.
CONTROLLER = "local_role"


class _SendTiming:
    """Best-effort diagnostics. Never wait for a stderr reader on the game path."""

    def __init__(self, write=os.write):
        self.pending = queue.Queue(maxsize=1024)
        self.closed = False
        self.worker = threading.Thread(target=self._run, args=(write,), daemon=True,
                                       name="bridge-timing")
        self.worker.start()

    def __call__(self, request_id, sent_ns):
        with suppress(queue.Full):
            self.pending.put_nowait((request_id, sent_ns))

    def close(self):
        self.closed = True
        with suppress(queue.Full):
            self.pending.put_nowait(None)

    def _run(self, write):
        while not self.closed or not self.pending.empty():
            item = self.pending.get()
            if item is None:
                return
            request_id, sent_ns = item
            raw = f"agent_send request_id={request_id} qpc_ns={sent_ns}\n".encode("ascii")
            try:
                write(2, raw)
            except OSError:
                return


def _proof(key, side, session, nonce, contract):
    text = f"ER-Echo/{contract}|{side}|{session}|{nonce}"
    return hmac.digest(key, text.encode("ascii"), "sha256").hex()


async def _listen(port, handler):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((HOST, port))
        sock.setblocking(False)
        return await asyncio.start_server(handler, sock=sock, limit=LIMIT)
    except BaseException:
        sock.close()
        raise


async def _message(reader, name):
    msg = decode(await reader.readuntil(b"\n"))
    if msg.get("v") == 1:
        print("Unsupported v1 DLL. Stop Agent Bridge for legacy Director or Setup IPC.",
              file=sys.stderr, flush=True)
    if not valid(name, msg):
        raise ValueError("invalid game message")
    return msg


class Server:
    def __init__(self, bridge, key, control=None):
        if len(key) != 32:
            raise ValueError("expected a 32-byte installation key")
        self.bridge = bridge
        self.key = key
        self.keys = {"read": secrets.token_bytes(32)}
        if control and bridge.slots:
            self.keys[control] = secrets.token_bytes(32)
        self.sessions = set()
        self.connections = set()
        self.listeners = []
        self.on_fault = None
        self._closing = False

    async def start(self, port):
        self._closing = False
        try:
            game = await _listen(port, self._game)
            self.listeners.append(game)
            self.game_port = game.sockets[0].getsockname()[1]
            tools = await _listen(0, self._tools)
            self.listeners.append(tools)
            self.endpoint = dict(port=tools.sockets[0].getsockname()[1],
                                 keys={role: key.hex() for role, key in self.keys.items()})
        except BaseException:
            await self.close()
            raise

    async def close(self):
        self._closing = True
        for listener in self.listeners:
            listener.close()
        tasks = list(self.connections)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for listener in self.listeners:
            await listener.wait_closed()
        self.listeners.clear()

    async def _handshake(self, reader, writer):
        hello = await _message(reader, "helloMessage")
        session = hello["session_id"]
        contract = hello["contract"]
        if session in self.sessions:
            raise ValueError("reused session")
        nonce = secrets.token_hex(16)
        writer.write(line(dict(v=WIRE, type="welcome", contract=contract, session_id=session,
                               nonce=nonce, proof=_proof(self.key, "bridge", session, nonce, contract))))
        ready = await _message(reader, "readyMessage")
        if (ready["session_id"] != session or self.bridge.writer or session in self.sessions
                or not hmac.compare_digest(ready["proof"], _proof(self.key, "game", session, nonce, contract))):
            raise ValueError("invalid handshake")
        self.sessions.add(session)
        # One stalled socket must not accumulate a backlog of leases/commands.
        # Make the heartbeat's drain timeout apply to any queued bytes.
        writer.transport.set_write_buffer_limits(high=0)
        self.bridge.connect(session, writer, contract, scoped=hello.get("scoped") is True)

    async def _renew(self, writer):
        while self.bridge.writer is writer:
            await asyncio.sleep(LEASE_INTERVAL)
            if self.bridge.writer is writer:
                try:
                    self.bridge.lease()
                    await asyncio.wait_for(writer.drain(), LEASE_INTERVAL)
                except (asyncio.TimeoutError, OSError):
                    writer.transport.abort()
                    # The reader will now see EOF. Report only this first
                    # cause, from the task which owns the connection.
                    return "game_heartbeat"

    async def _game(self, reader, writer):
        self.connections.add(asyncio.current_task())
        heartbeat = None
        stage = None
        try:
            if self.bridge.writer:
                return
            await asyncio.wait_for(self._handshake(reader, writer), HANDSHAKE_TIMEOUT)
            heartbeat = asyncio.create_task(self._renew(writer))
            while True:
                self.bridge.receive(await _message(reader, "fromGame"))
                # A continuous burst of already-buffered frames must not starve leases.
                await asyncio.sleep(0)
        except asyncio.IncompleteReadError:
            stage = "game_eof"
        except OSError:
            stage = "game_io"
        except (ValueError, asyncio.LimitOverrunError):
            stage = "game_invalid"
            print(f"Agent {VERSION}: rejected DLL handshake or game frame.", file=sys.stderr, flush=True)
        finally:
            if self.bridge.writer is writer:
                self.bridge.disconnect()
                if stage and not self._closing and self.on_fault is not None:
                    if heartbeat and heartbeat.done() and not heartbeat.cancelled() and not heartbeat.exception():
                        stage = heartbeat.result() or stage
                    # A failed diagnostic sink must never block cleanup.
                    with suppress(Exception):
                        self.on_fault(stage)
            writer.transport.abort()
            self.connections.discard(asyncio.current_task())
            if heartbeat:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)

    async def _tools(self, reader, writer):
        self.connections.add(asyncio.current_task())
        client = object()
        incoming = reply = None
        try:
            role = await asyncio.wait_for(authenticate(reader, writer, self.keys), 3)
            if role != "read":
                self.bridge.attach(client, dialogue=role == "session")
            incoming = asyncio.create_task(reader.readuntil(b"\n"))
            while True:
                raw = await incoming
                # All clients issue one call at a time. Observe EOF even during a 30s wait.
                incoming = asyncio.create_task(reader.readuntil(b"\n"))
                try:
                    call = decode(raw)
                except ValueError:
                    output = error("invalid")
                else:
                    reply = asyncio.create_task(self.bridge.call(client, call))
                    await asyncio.wait((incoming, reply), return_when=asyncio.FIRST_COMPLETED)
                    if incoming.done():
                        return
                    output = reply.result()
                writer.write(line(output))
                await asyncio.wait_for(writer.drain(), 3)
        except (ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                OSError, asyncio.TimeoutError):
            pass
        finally:
            self.bridge.detach(client)
            writer.transport.abort()
            self.connections.discard(asyncio.current_task())
            tasks = [t for t in (incoming, reply) if t]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def run(folder, args):
    key = bytes.fromhex((folder / "game.key").read_text(encoding="ascii").strip())
    bridge = Bridge(args.slots, args.perception, args.controller)
    server = Server(bridge, key, args.control)
    try:
        await server.start(args.port)
    except OSError as exc:
        raise SystemExit(f"Cannot own {HOST}:{args.port}. Stop Setup IPC, Director, "
                         f"ipc_send or other listeners first ({exc}).") from None
    endpoint = folder / "endpoint.json"
    temporary = folder / f"{secrets.token_hex(8)}.tmp"
    published = line(server.endpoint)
    try:
        if os.environ.get("ER_ECHO_BRIDGE_TIMING") == "1":
            bridge.timing = _SendTiming()
        temporary.write_bytes(published)
        temporary.replace(endpoint)
        print(f"Agent {VERSION} listening at {HOST}:{server.game_port} "
              f"({args.control or 'read only'})", flush=True)
        await asyncio.Event().wait()
    finally:
        with suppress(OSError):
            if endpoint.read_bytes() == published:
                endpoint.unlink()
        await server.close()
        if bridge.timing:
            bridge.timing.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("init", help="Create a new private installation directory and game.key")
    serve = modes.add_parser("serve")
    serve.add_argument("--port", type=int, default=7811)
    serve.add_argument("--controller", choices=(CONTROLLER,), default=CONTROLLER)
    serve.add_argument("--perception", choices=("party", "open"), default="open",
                       type=lambda value: "open" if value == "shared" else value)
    serve.add_argument("--control", choices=("session", "mcp"))
    serve.add_argument("--slots", type=int, nargs="+", default=[], choices=range(1, 11))
    args = parser.parse_args()
    folder = directory()
    try:
        if args.mode == "init":
            initialize(folder)
            print(f"Initialized {folder}")
            return
        if not 0 <= args.port <= 65535:
            parser.error("invalid port")
        if bool(args.slots) != bool(args.control) or len(set(args.slots)) != len(args.slots):
            parser.error("use --control with an explicit list of distinct --slots")
        asyncio.run(run(folder, args))
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Check private installation in {folder}: {exc}\n")


if __name__ == "__main__":
    main()
