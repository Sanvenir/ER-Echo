"""python -m agent replay | run --slots 1 --mode C --model <argv ...>"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import threading

from .host import Host, Stopped
from .role import (Role, cast, expression, focus, position, rule, valid_expression,
                   valid_plan, valid_policy, valid_rule, valid_spell)
from .stdio import DEFAULT_SESSION, LocalAgent, Session, SessionLost, decode, history_lines, read_history


def output(kind, value):
    if kind == "say":
        print(value, flush=True)
    elif kind == "history":
        print(*value, sep="\n", file=sys.stderr, flush=True)
    else:
        print(kind, json.dumps(value, ensure_ascii=False), file=sys.stderr, flush=True)


def review_requests():
    """An opt-in console trigger. No user text is saved or sent to an adapter."""
    event = threading.Event()
    fd = sys.stdin.fileno()

    def listen():
        # Avoid a buffered stdin lock during interpreter shutdown.
        pending = b""
        try:
            while chunk := os.read(fd, 512):
                lines = (pending + chunk).split(b"\n")
                pending = lines.pop()[:128]
                for line in lines:
                    if line.strip() in (b"history", "刚才怎么没来救我".encode("utf8")):
                        event.set()
        except OSError:
            pass  # Closing the input pipe does not end a control session.

    threading.Thread(target=listen, daemon=True).start()
    return event


def parse_slots(value):
    return "all" if value == "all" else tuple(int(s) for s in value.split(","))


def order(text):
    if text == "recall":
        return {"action": "recall"}
    selectors = {"lock", "attacker", *(f"ally{i}" for i in range(1, 11))}
    match text.split(":"):
        case ["gesture", value] if value.isdecimal():
            return {"action": "gesture", "gesture_id": int(value)}
        case ["expression" | "gesture", name]:
            item = expression(name)
        case ["expression" | "gesture", name, hold]:
            item = expression(name, int(hold))
        case ["cast", sid, "player" | "self" as aim]:
            item = cast(int(sid), aim)
        case ["cast", sid, "enemy", enemy]:
            item = cast(int(sid), "enemy", enemy)
            if enemy in selectors and 1 <= int(sid) <= 2147483647:
                return item
        case ["set_rule" | "rule", sid, hp, cooldown]:
            item = rule(int(sid), int(hp), int(cooldown))
        case ["focus", "force" | "prefer" as mode, enemy]:
            if enemy in selectors:
                return focus(mode, enemy)
            item = focus(mode, enemy)
        case ["focus", "weights", protect, assist, finish, spread]:
            item = focus("weights", protect=int(protect), assist=int(assist),
                         finish=int(finish), spread=int(spread))
        case ["position", mode, forward, right]:
            item = position(mode, int(forward), int(right))
        case _:
            raise argparse.ArgumentTypeError("expected recall, gesture, expression, focus, position, cast or set_rule")
    if (valid_policy(item.get("policy")) or valid_plan(item.get("plan"))
            or valid_spell(item.get("spell")) or valid_rule(item.get("rule"))
            or valid_expression(item.get("expression"))):
        return item
    raise argparse.ArgumentTypeError("invalid order parameters")


def order_file(path):
    raw = Path(path).read_bytes()
    item = decode(raw.removeprefix(bytes.fromhex("efbbbf")).rstrip() + bytes([10]))
    if not isinstance(item, dict):
        raise argparse.ArgumentTypeError("expected a JSON object")
    return item


async def main():
    parser = argparse.ArgumentParser(description="ER Echo 1.0 / 1.1 / 1.2 local role host")
    subs = parser.add_subparsers(dest="command", required=True)
    # Setup contains the runtime and Skill, without the source replay fixtures.
    if Path(__file__).with_name("replay.py").is_file():
        demo = subs.add_parser("replay", help="synthetic recall scenario in a temporary directory")
        demo.add_argument("--model", nargs=argparse.REMAINDER, help="local adapter argv, last option")
    history = subs.add_parser("history", help="read recent public evidence without taking control")
    history.add_argument("--slots", required=True, type=parse_slots)
    history.add_argument("--limit", type=int, default=16, help="1..64")
    run = subs.add_parser("run", help="start an authorized Bridge session",
                          epilog="Example from the plugin directory (Python 3.11): python -B -m agent "
                                 "run --mode C --slots 1 --timing --model python -B -m agent.utility_role --tactics")
    run.add_argument("--slots", required=True, type=parse_slots, help="1, 1,2 or all granted slots")
    run.add_argument("--mode", choices=["A", "B", "C"], required=True)
    run.add_argument("--goal", choices=["protect"])
    start = run.add_mutually_exclusive_group()
    start.add_argument("--order", type=order, help="recall, gesture:ID, focus:force:E1, "
                       "focus:prefer:lock, focus:force:attacker, focus:prefer:ally2, "
                       "focus:weights:100:25:0:10, position:follow:-2:3, cast:ID:player, "
                       "cast:ID:self, cast:ID:enemy:E1, set_rule:ID:40:5000 or expression:rest:3000")
    start.add_argument("--order-file", type=order_file, dest="order", help="explicit UTF-8 JSON intent")
    run.add_argument("--ttl-ms", type=int, help="command lifetime 100..15000 ms (1000..120000 for a rule)")
    run.add_argument("--rule-ttl-ms", type=int, help="rule lifetime 1000..120000 ms (default 60000)")
    run.add_argument("--history-limit", type=int, default=16, help="recent public observations (0..64)")
    run.add_argument("--review-stdin", action="store_true",
                     help="type history to review this control session's evidence on stderr")
    run.add_argument("--persona", default=Role.persona)
    run.add_argument("--session", type=Path, help="UTF-8 JSON file with a local session argv array")
    run.add_argument("--timing", action="store_true",
                     help="emit local snapshot, model, write, poll and receipt timings on stderr")
    run.add_argument("--model", nargs=argparse.REMAINDER, help="local adapter argv, last option")
    args = parser.parse_args()
    if args.command == "history":
        for text in history_lines(await read_history(args.limit, args.slots)):
            print(text)
        return
    if args.model == []:
        parser.error("--model needs a local command")
    model = LocalAgent(args.model) if args.model else None
    if args.command == "replay":
        from .replay import replay
        await replay(output, model)
        return
    role = Role(args.slots, args.mode, args.goal, args.persona)
    if role.proactive and not model:
        parser.error("C and B/protect require --model")
    argv = DEFAULT_SESSION
    if args.session:
        argv = json.loads(args.session.read_text("utf-8-sig"))
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            parser.error("--session requires a non-empty array of strings")
    async with Session(argv) as call:
        host = Host(role, call, model, output, order=args.order, ttl_ms=args.ttl_ms,
                    rule_ttl_ms=args.rule_ttl_ms, history_limit=args.history_limit, timing=args.timing)
        await host.run(review_requested=review_requests() if args.review_stdin else None)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        output("stop", "local")
    except (Stopped, SessionLost) as exc:
        output("stop", str(exc))
        sys.exit(0 if str(exc) == "paused" else 1)
    except (ValueError, OSError, RecursionError) as exc:
        output("stop", f"session/config error ({type(exc).__name__})")
        sys.exit(1)
