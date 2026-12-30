"""python -m bridge.agent_cli session | call <tool>"""
from __future__ import annotations

import argparse
import queue
import sys
import threading
import time

from .agent_contract import LIMIT, TOOLS, decode, error, line
from .agent_local import Client

STALL_SECONDS = 3


class SessionOutput:
    """An unread stdout pipe must not keep the controller lease alive indefinitely."""

    def __init__(self, on_stall):
        self.lock = threading.Lock()
        self.writing = threading.Event()
        self.deadline = 0
        threading.Thread(target=self._watch, args=(on_stall,), daemon=True).start()

    def _watch(self, on_stall):
        while self.writing.wait():
            deadline = self.deadline
            time.sleep(max(0, deadline - time.monotonic()))
            if self.writing.is_set() and self.deadline == deadline:
                on_stall()
                return

    def write(self, response):
        raw = line(response)
        with self.lock:
            self.deadline = time.monotonic() + STALL_SECONDS
            self.writing.set()
            try:
                sys.stdout.buffer.write(raw)
                sys.stdout.buffer.flush()
            finally:
                self.writing.clear()


def inputs(stream):
    while raw := stream.readline(LIMIT + 2):
        if len(raw.removesuffix(b"\n")) > LIMIT:
            while raw and not raw.endswith(b"\n"):
                raw = stream.readline(LIMIT + 2)
            yield None
            continue
        try:
            yield decode(raw)
        except ValueError:
            yield None


def session_inputs(on_eof, intercept=None):
    # Only the foreground thread issues calls, preserving FIFO. Monitor the
    # input pipe independently so an abandoned wait cannot keep renewing a lease.
    pending = queue.Queue(maxsize=32)
    end = object()

    def read():
        try:
            for item in inputs(sys.stdin.buffer):
                if not intercept or not intercept(item):
                    try:
                        pending.put(item, timeout=STALL_SECONDS)
                    except queue.Full:
                        # Backpressure hides EOF from this reader. Revoke writes
                        # before blocking, preserving FIFO replies for the host.
                        on_eof()
                        pending.put(item)
        finally:
            on_eof()
            pending.put(end)

    monitor = threading.Thread(target=read, daemon=True)
    monitor.start()
    while (item := pending.get()) is not end:
        yield item
    monitor.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("session")
    modes.add_parser("call").add_argument("tool", choices=TOOLS)
    args = parser.parse_args()
    client = Client("session" if args.mode == "session" else "read")
    try:
        writer = SessionOutput(client.end_input) if args.mode == "session" else None
        source = session_inputs(client.end_input) if args.mode == "session" else inputs(sys.stdin.buffer)
        for obj in source:
            if args.mode == "call":
                obj = {"tool": args.tool, "arguments": obj}
            output = client.call(obj) if obj is not None else error("invalid")
            if writer is None:
                sys.stdout.buffer.write(line(output))
                sys.stdout.buffer.flush()
                break
            writer.write(output)
    finally:
        client.close()


if __name__ == "__main__":
    main()
