"""Private, per-user rendezvous for the CLI and MCP. No DLL key in clients."""
from __future__ import annotations

from contextlib import suppress
import hmac
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading

from .agent_contract import LIMIT, WRITES, decode, error, line, valid, valid_call

HOST = "127.0.0.1"


def directory():
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share"))
    return Path(os.environ.get("ER_ECHO_AGENT_DIR", base / "ER-Echo" / "agent"))


def initialize(folder):
    # Never change permissions on an existing directory or overwrite an installation.
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    if os.name == "nt":
        system = Path(os.environ["SystemRoot"]) / "System32"
        user = subprocess.check_output([system / "whoami.exe", "/user", "/fo", "csv", "/nh"])
        sid = user.strip().split(b'"')[-2].decode("ascii")
        subprocess.run([system / "icacls.exe", folder, "/inheritance:r",
                        "/grant:r", f"*{sid}:(OI)(CI)F"], check=True, stdout=subprocess.DEVNULL)
    with (folder / "game.key").open("x", encoding="ascii") as out:
        out.write(secrets.token_hex(32))


def _proof(key, side, challenge):
    return hmac.digest(key, b"ER-Echo/local/" + side + challenge, "sha256")


async def authenticate(reader, writer, keys):
    """Authenticate both directions with fresh challenges, before parsing tool calls."""
    nonce = secrets.token_bytes(32)
    writer.write(nonce)
    challenge = nonce + await reader.readexactly(32)
    signature = await reader.readexactly(32)
    for role, key in keys.items():
        if hmac.compare_digest(signature, _proof(key, b"client", challenge)):
            writer.write(_proof(key, b"server", challenge))
            return role
    raise ValueError("unauthorized client")


class Client:
    """One FIFO connection per process. A lost connection never resubmits a call."""

    def __init__(self, role, *, endpoint=None):
        self.sock = self.reader = None
        self.eof = threading.Event()
        self.authorized = False
        self.polling = False
        try:
            if endpoint is None:
                endpoint = decode((directory() / "endpoint.json").read_bytes())
            keys = endpoint["keys"]
            self.authorized = role != "read" and role in keys
            key = bytes.fromhex(keys.get(role, keys["read"]))
            self.sock = socket.create_connection((HOST, endpoint["port"]), timeout=3)
            self.reader = self.sock.makefile("rb")
            challenge = self.reader.read(32) + secrets.token_bytes(32)
            self.sock.sendall(challenge[32:] + _proof(key, b"client", challenge))
            if not hmac.compare_digest(self.reader.read(32), _proof(key, b"server", challenge)):
                raise ValueError("unauthorized daemon")
            self.sock.settimeout(35)
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            self.close()

    def close(self):
        if self.reader:
            self.reader.close()
        if self.sock:
            self.sock.close()
        self.sock = self.reader = None

    def end_input(self):
        """Release the write lease even when the host stops reading stdout."""
        self.eof.set()
        sock = self.sock
        if sock and (self.authorized or self.polling):
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    def call(self, call):
        if not valid_call(call):
            return error("invalid")
        if not self.sock:
            return error("disconnected")
        sent = False
        try:
            self.polling = call["tool"] == "wait_events" and call["arguments"]["timeout_ms"] > 0
            if self.eof.is_set() and (self.authorized or self.polling):
                return error("disconnected")
            self.sock.sendall(line(call))
            sent = True
            raw = self.reader.readline(LIMIT + 2)
            if len(raw) <= LIMIT + 1 and raw.endswith(b"\n"):
                output = decode(raw)
                if valid(call["tool"] + "Output", output):
                    return output
        except (OSError, ValueError):
            pass
        finally:
            self.polling = False
        self.close()
        if sent and call["tool"] in WRITES:
            return error("unknown_result")
        return error("disconnected")
