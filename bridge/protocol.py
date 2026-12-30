"""NDJSON-over-TCP framing + envelope validation (stdlib only).

Wire format
-----------
One JSON object per line, UTF-8, no embedded newlines. Max line 64 KiB.
Every message carries: {"v":1, "type": "...", "seq": n, "token": "..."}

Types:
  hello    game -> listener   {"type":"hello","token":..,"client":"er_echo.dll"}
  welcome  listener -> game   {"type":"welcome","token":..,"server":"python"}
  state    game -> sidecar    {"player":{..},"enemy":{..},"events":[..]}
  weights  sidecar -> game    {"weights":{..},"strategy":".."}
  command  sidecar -> game    {"cmd":"set_equipment","args":{..}}
  ack      game -> sidecar    {"ok":true,"cmd":".."}
  ping/pong
"""

from __future__ import annotations

import json
import socket
import time

MAX_LINE = 64 * 1024
PROTOCOL_VERSION = 1


class ProtocolError(Exception):
    pass


def dumps(msg: dict) -> bytes:
    msg = dict(msg)
    msg.setdefault("v", PROTOCOL_VERSION)
    raw = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_LINE:
        raise ProtocolError(f"message too large: {len(raw)}")
    return raw + b"\n"


class LineReader:
    """Incremental line reader over a blocking socket."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.buf = bytearray()

    def read_line(self, timeout: float = 0.0) -> dict | None:
        # An ACK may have arrived in the same recv as a state update.
        if b"\n" not in self.buf:
            previous = self.sock.gettimeout()
            if timeout:
                self.sock.settimeout(timeout)
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                return None
            finally:
                if timeout:
                    self.sock.settimeout(previous)
            if not chunk:
                raise ConnectionError("peer closed")
            self.buf.extend(chunk)
        if b"\n" not in self.buf:
            if len(self.buf) > MAX_LINE:
                raise ProtocolError("line too long")
            return None
        line, _, rest = self.buf.partition(b"\n")
        if len(line) > MAX_LINE:
            raise ProtocolError("line too long")
        self.buf = bytearray(rest)
        try:
            msg = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProtocolError(f"bad json: {exc}") from exc
        if not isinstance(msg, dict):
            raise ProtocolError("message must be an object")
        return msg


def recv_json(reader: LineReader, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        msg = reader.read_line(timeout=remaining)
        if msg is not None:
            return msg
    raise TimeoutError("no message")


def check(msg: dict, token: str, want_type: str | None = None) -> dict:
    if msg.get("v") == 2:
        raise ProtocolError("Agent v2 DLL requires Agent Bridge; switch to v1 for legacy IPC")
    if type(msg.get("v")) is not int or msg["v"] != PROTOCOL_VERSION:
        raise ProtocolError(f"protocol version {msg.get('v')!r} != {PROTOCOL_VERSION}")
    if msg.get("token") != token:
        raise ProtocolError("bad token")
    if want_type and msg.get("type") != want_type:
        raise ProtocolError(f"expected {want_type}, got {msg.get('type')!r}")
    return msg


def clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    if value != value:  # NaN
        raise ProtocolError("NaN weight")
    return max(lo, min(hi, value))


def connect(host: str, port: int, token: str, timeout: float = 5.0) -> tuple[socket.socket, LineReader]:
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        reader = LineReader(sock)
        sock.sendall(dumps({"type": "hello", "token": token, "client": "er-echo-director"}))
        check(recv_json(reader, timeout=timeout), token, "welcome")
    except BaseException:
        sock.close()
        raise
    return sock, reader


class _LegacyConnection(socket.socket):
    """Keep the port reserved until the caller closes its accepted socket.

    On Windows even an exclusive listener stops protecting the port as soon
    as it closes, regardless of any established connection.
    """

    def __init__(self, accepted: socket.socket, listener: socket.socket):
        super().__init__(accepted.family, accepted.type, accepted.proto, fileno=accepted.detach())
        self._listener = listener

    def close(self):
        try:
            super().close()
        finally:
            self._listener.close()


def listen(host: str, port: int, token: str, timeout: float = 900.0) -> tuple[socket.socket, LineReader]:
    """DLL 是 client：它每 2 秒重连一次，所以 Python 侧当 server 等它上门。"""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        option = getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR)
        server.setsockopt(socket.SOL_SOCKET, option, 1)
        try:
            server.bind((host, port))
            server.listen(1)
        except OSError as exc:
            raise ProtocolError(f"cannot bind {host}:{port}; stop Agent Bridge, Setup IPC "
                                f"and other listeners first: {exc}") from exc
        server.settimeout(timeout)
        deadline = time.monotonic() + timeout
        accepted, _ = server.accept()
        conn = _LegacyConnection(accepted, server)
    except BaseException:
        server.close()
        raise
    try:
        conn.settimeout(timeout)
        reader = LineReader(conn)
        remaining = min(10.0, deadline - time.monotonic())
        hello = check(recv_json(reader, timeout=remaining), token, "hello")
        print(f"[ok] DLL connected: {hello.get('client')} v{hello.get('version')}")
        conn.sendall(dumps({"type": "welcome", "token": token, "pid": 0, "server": "python"}))
    except BaseException:
        conn.close()
        raise
    return conn, reader
