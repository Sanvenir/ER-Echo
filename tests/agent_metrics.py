"""Local opt-in Agent timing report. Reads only QPC samples, never publicizes IDs."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re


def distribution(nanos):
    values = sorted(nanos)
    if not values:
        return {"count": 0}
    def percentile(p):
        return round(values[math.ceil(p * len(values)) - 1] / 1_000_000, 4)
    return dict(count=len(values), p50=percentile(.5), p95=percentile(.95), max=percentile(1))


def report(lines, sent_lines=(), start=0, end=2**64, samples=()):
    """Use consecutive sequences for intervals and unique request IDs for joins."""
    rows = []
    frames, snapshots = {}, {}
    sent = {}
    invalid = set()
    events = defaultdict(list)
    for line in sent_lines:
        match = re.search(r"agent_send request_id=([\w-]+) qpc_ns=(\d+)", line)
        if not match:
            continue
        key, ns = match[1], int(match[2])
        if start <= ns < end:
            if key in sent:
                invalid.add(key)
            sent[key] = ns
    for line in lines:
        if 'agent_perf ' not in line:
            continue
        attrs = dict(re.findall(r"(\w+)=([\w-]+)", line.partition("agent_perf ")[2]))
        if not attrs.get('qpc_ns', '').isdigit():
            continue
        ns = int(attrs['qpc_ns'])
        if 'request_id' in attrs:
            if attrs['request_id'] in sent and ns >= sent[attrs['request_id']]:
                events[attrs['request_id']].append((ns, attrs))
        if not start <= ns < end:
            continue
        try:
            if 'frame' in attrs:
                frames[int(attrs['frame'])] = ns
                rows.append((int(attrs['tick_ns']), int(attrs['agent_ns'])))
            elif 'snapshot' in attrs:
                snapshots[int(attrs['snapshot'])] = ns
        except (KeyError, ValueError):
            continue

    def intervals(data):
        return distribution(t - data[i - 1] for i, t in data.items() if i - 1 in data and t > data[i - 1])

    delays = defaultdict(list)
    # Results are per actor. Never count mere acceptance, holding, a timeout
    # or an unsuccessful task as proof of a physical action or effect.
    outcomes = Counter()
    for key, ns in sent.items():
        if key in invalid:
            continue
        seen = set()
        for t, a in sorted(events[key], key=lambda p: p[0]):
            stage = a.get('stage')
            slot = a.get('slot')
            if stage == 'result':
                code = a.get('code')
                outcomes[code] += 1
                if a.get('state') == 'running' and code in ('animation_started', 'moving', 'casting', 'tracking'):
                    stage = code
                elif a.get('state') == 'completed' and code in ('arrived', 'effect_observed', 'animation_finished', 'target_down'):
                    stage = code
                else:
                    continue
            if stage and (stage, slot) not in seen:
                seen.add((stage, slot))
                delays[stage].append(t - ns)
    timing = {k: distribution(v) for k, v in sorted(delays.items())}
    return dict(unit="ms", frame_interval=intervals(frames), mod_tick=distribution(r[0] for r in rows),
                agent_tick=distribution(r[1] for r in rows), snapshot_interval=intervals(snapshots),
                snapshot_age=distribution(t - snapshots[i] for i, t, *_ in samples
                                          if i in snapshots and t >= snapshots[i]),
                sent=len(sent), ambiguous=len(invalid), from_send=timing, changes=dict(outcomes))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game", type=Path)
    parser.add_argument("--bridge", type=Path)
    parser.add_argument("--start-ns", type=int, default=0)
    parser.add_argument("--end-ns", type=int, default=2**64)
    args = parser.parse_args()
    bridge = args.bridge.read_text("utf8", errors="replace").splitlines() if args.bridge else ()
    with args.game.open(encoding="utf8", errors="replace") as stream:
        print(json.dumps(report(stream, bridge, args.start_ns, args.end_ns), indent=2))


if __name__ == "__main__":
    main()
