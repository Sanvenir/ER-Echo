"""MCP stdio adapter. JSON-RPC ids are independent of tactical request ids."""
from __future__ import annotations

import math
import threading
import time

from .agent_cli import SessionOutput, session_inputs
from .agent_contract import DEFS, VERSION, inline_schema, line, valid_call
from .agent_local import Client

PROTOCOLS = ("2025-11-25", "2025-06-18")
DESCRIPTIONS = {
    "get_battlefield": "Read current visible party, contacts, context, control, grants and cursor.",
    "get_actor": "Look up a party target or refresh your entire request by request_id.",
    "get_abilities": "Read perception, context, grants and currently supported actions.",
    "wait_events": "Wait after the last cursor. On gap read a new battlefield before acting.",
    "move": "Recall granted companions. Reuse the exact observed context. Queued is not arrived.",
    "gesture": ("Choose gesture_id or expression. Only rest/calm (92) can hold. "
                "Use hold_ms 0 for default duration. Never retry an unknown result with a new id."),
    "cancel": "With a new request_id, cancel selected active rows of your own cancel_id.",
    "focus": ("Choose a visible enemy_id for force/prefer. For weights use null and at least "
              "one positive weight. Use the original observation and only granted targets."),
    "position": ("Move once, hold the initial point, or follow a player-relative offset. "
                 "With formation support, use formation to maintain one slot's offset until disband. "
                 "Radius at most 30 m. Require near_m < far_m <= chase_m. "
                 "scout requires scout support, one free slot, no formation, 16/0 or 12/±3, "
                 "near/far/chase 2/5/15, ttl_ms <= 8000."),
    "cast": ("Use an equipped spell. Heal player/self, buff self, or aim attacks at a visible "
             "enemy_id. A completed cast with effect_unknown is not proof of an effect."),
    "set_rule": ("Arm a local player HP rescue rule using an equipped heal. It occupies the "
                 "actor until cancellation, preemption or expiry. TTL 1000 to 120000 ms."),
    "get_history": ("Read the latest visible events and changes to your per-actor receipts, "
                    "oldest first. Slot 0 means player or global. No DLL query."),
}


def tools():
    for name, description in DESCRIPTIONS.items():
        schema = inline_schema(DEFS[name + "Input"])
        output = inline_schema(DEFS[name + "Output"])
        yield dict(name=name, description=description, inputSchema={"type": "object", **schema},
                   outputSchema={"type": "object", **output})


def failure(code, message, request_id=None):
    return dict(jsonrpc="2.0", id=request_id, error=dict(code=code, message=message))


class MCP:
    def __init__(self, *, endpoint=None):
        self.endpoint = endpoint
        self.client = None
        self.initialized = False
        self.closed = False
        self.pending = {}
        self.output = SessionOutput(self.end_input)

    def intercept(self, request):
        """Answer ping and mark cancelled RPCs even while the foreground is polling."""
        if not request or request.get("jsonrpc") != "2.0":
            return False
        method, rid = request.get("method"), request.get("id")
        if method == "notifications/cancelled" and "id" not in request:
            params = request.get("params")
            key = params.get("requestId") if isinstance(params, dict) else None
            if type(key) in (int, str) and (event := self.pending.get(key)):
                event.set()
            return True
        if type(rid) in (int, str):
            if method == "ping":
                self.output.write(dict(jsonrpc="2.0", id=rid, result={}))
                return True
            if method == "tools/call":
                self.pending[rid] = threading.Event()
        return False

    def invoke(self, call, cancelled):
        # Bound cancellation latency without closing the write lease. Never
        # translate a JSON-RPC cancellation into a tactical cancel command.
        if call["tool"] != "wait_events" or not valid_call(call):
            return self.client.call(call)
        args = call["arguments"]
        deadline = time.monotonic() + args["timeout_ms"] / 1000
        while not cancelled.is_set():
            left = max(0, math.ceil((deadline - time.monotonic()) * 1000))
            poll = dict(call, arguments=dict(args, timeout_ms=min(left, 250)))
            output = self.client.call(poll)
            if (not output["ok"] or output["data"]["gap"] or output["data"]["events"]
                    or time.monotonic() >= deadline):
                return output
        return None

    def end_input(self):
        self.closed = True
        if self.client:
            self.client.end_input()

    def dispatch(self, request):
        if request is None:
            return failure(-32700, "Parse error")
        method = request.get("method")
        rid = request.get("id")
        if (request.get("jsonrpc") != "2.0" or not isinstance(method, str)
                or ("id" in request and type(rid) not in (str, int))):
            return failure(-32600, "Invalid request")
        if "id" not in request:
            if method == "notifications/initialized" and self.initialized and not self.client:
                self.client = Client("read" if self.closed else "mcp", endpoint=self.endpoint)
                if self.closed:
                    self.client.end_input()
            return None
        params = request.get("params", {})
        if not isinstance(params, dict):
            return failure(-32602, "Invalid params", rid)
        if method == "initialize" and not self.initialized:
            version = params.get("protocolVersion")
            result = dict(protocolVersion=version if version in PROTOCOLS else PROTOCOLS[0],
                          capabilities={"tools": {"listChanged": False}},
                          serverInfo=dict(name="er-echo", version=VERSION))
            self.initialized = True
        elif method == "ping":
            result = {}
        elif not self.client:
            return failure(-32002, "Server not initialized", rid)
        elif method == "tools/list":
            result = dict(tools=list(tools()))
        elif method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or name not in DESCRIPTIONS:
                return failure(-32602, "Unknown tool", rid)
            cancelled = self.pending.get(rid, threading.Event())
            if cancelled.is_set():
                return None
            call = dict(tool=name, arguments=params.get("arguments", {}))
            output = self.invoke(call, cancelled)
            if cancelled.is_set() or output is None:
                return None
            result = dict(content=[dict(type="text", text=line(output).decode("utf-8").rstrip())],
                          structuredContent=output, isError=not output["ok"])
        else:
            return failure(-32601, "Method not found", rid)
        return dict(jsonrpc="2.0", id=rid, result=result)


def main(*, endpoint=None):
    server = MCP(endpoint=endpoint)
    try:
        for request in session_inputs(server.end_input, server.intercept):
            response = server.dispatch(request)
            if request and type(request.get("id")) in (int, str):
                server.pending.pop(request["id"], None)
            if response is not None:
                server.output.write(response)
    finally:
        if server.client:
            server.client.close()


if __name__ == "__main__":
    main()
