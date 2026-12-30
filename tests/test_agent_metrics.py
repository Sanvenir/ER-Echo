import unittest

from agent_metrics import distribution, report


class TimingTests(unittest.TestCase):
    def test_nearest_rank_and_no_interpolation_over_gaps(self):
        self.assertEqual(distribution(range(1_000_000, 21_000_000, 1_000_000))["p95"], 19)
        records = [
            "agent_perf frame=1 qpc_ns=10 tick_ns=1 agent_ns=1",
            "agent_perf frame=3 qpc_ns=100000010 tick_ns=2 agent_ns=0",
            "agent_perf frame=4 qpc_ns=116000010 tick_ns=3 agent_ns=2",
            "agent_perf snapshot=7 qpc_ns=100000000 sample_ms=95",
            "agent_perf snapshot=8 qpc_ns=205000000 sample_ms=200",
        ]
        r = report(records, samples=[[8, 231000000, 200]])
        self.assertEqual(r["frame_interval"]["count"], 1)
        self.assertEqual(r["frame_interval"]["p95"], 16)
        self.assertEqual(r["snapshot_interval"]["p95"], 105)
        self.assertEqual(r["snapshot_age"]["p95"], 26)

    def test_stage_separation_and_ambiguous_ids(self):
        bridge = ["agent_send request_id=one qpc_ns=1500000",
                  "agent_send request_id=other qpc_ns=100"]
        bridge.append(bridge[-1])
        game = [
            "agent_perf stage=receive request_id=other qpc_ns=900000000",
            "agent_perf stage=receive request_id=one qpc_ns=2500000",
            "agent_perf stage=dispatch request_id=one qpc_ns=12500000",
            "agent_perf stage=result request_id=one qpc_ns=20500000 slot=1 state=running code=casting",
            "agent_perf stage=result request_id=one qpc_ns=30500000 slot=1 state=completed code=effect_unknown",
        ]
        r = report(game, bridge)
        self.assertEqual(r["ambiguous"], 1)
        self.assertEqual(r["from_send"]["receive"]["p95"], 1)
        self.assertEqual(r["from_send"]["dispatch"]["p95"], 11)
        self.assertEqual(r["from_send"]["casting"]["p95"], 19)
        self.assertNotIn("effect_observed", r["from_send"])
        self.assertEqual(report(game, bridge, start=3000000)["sent"], 0)
