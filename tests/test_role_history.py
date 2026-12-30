"""M3 history projection and one-shot pipes. No Bridge, control session or game."""
import json
import sys
import unittest
from unittest.mock import patch

from agent import stdio
from agent.stdio import history_lines, project_history, read_history


def record(kind, code, *, slot=2, sample=730000, key="private_request"):
    return dict(sample_ms=sample, slot=slot, kind=kind, code=code, request_id=key)


class HistoryProjectionTests(unittest.TestCase):
    def test_bound_slots_and_player_only_relative_time(self):
        entries = [
            record("player_low_hp", "player_low_hp", slot=0, key=None),
            record("cast", "casting", sample=730025),
            record("cast", "no_fp", sample=730045),
            record("move", "arrived", slot=1, sample=731000),
        ]
        self.assertEqual(project_history(entries, (2,)), [
            dict(slot=0, kind="player_low_hp", code="player_low_hp", age_ms=45),
            dict(slot=2, kind="cast", code="casting", age_ms=20),
            dict(slot=2, kind="cast", code="no_fp", age_ms=0),
        ])
        self.assertEqual(project_history(entries, (2, 1)), project_history(entries, "all"))
        self.assertEqual(project_history(entries, "all")[0]["age_ms"], 1000)
        self.assertEqual(entries[-1]["request_id"], "private_request")

    def test_reject_free_text_and_false_success(self):
        for kind, code in (("E999", "queued"), ("cast", "private E1"), ("hit", "no_fp"),
                           ("set_rule", "arrived"), ("cast", "healed"), ("debug", "debug"),
                           ("move", "effect_observed"), ("gesture", "target_down")):
            with self.subTest(kind=kind, code=code):
                self.assertEqual(project_history([record(kind, code)], "all"), [])
        for slot in (0, True, -1, 11, "private"):
            self.assertEqual(project_history([record("cast", "no_fp", slot=slot)], "all"), [])
        entries = [dict(record("cast", "no_fp"), ref="hidden", pos={"x": 70})]
        self.assertEqual(project_history(entries, (2,)), [
            dict(slot=2, kind="cast", code="no_fp", age_ms=0)])

    def test_no_inferred_effect_or_reason(self):
        rows = [record("cast", code) for code in
                ("queued", "preparing", "casting", "effect_unknown", "no_fp", "no_catalyst")]
        rows += [record("set_rule", code) for code in ("armed", "returning", "healed", "cooldown")]
        rows += [record("cast", "effect_observed")]
        lines = history_lines(project_history(rows, (2,)))
        self.assertEqual(len(lines), len(rows))
        self.assertIn("效果未知", lines[3])
        self.assertIn("FP 不足", lines[4])
        self.assertIn("一次治疗", lines[8])
        self.assertIn("观察到施法效果", lines[-1])
        for forbidden in ("成功", "因为", "private_request", "730000"):
            self.assertNotIn(forbidden, "".join(lines))
        self.assertIn("原因未知", history_lines([])[0])

    def test_waiting_for_fp_is_not_a_failed_cast(self):
        rows = [record("set_rule", "waiting_fp"), record("cast", "no_fp")]
        waiting, failed = history_lines(project_history(rows, (2,)))
        self.assertIn("仍在等待恢复", waiting)
        self.assertIn("FP 不足", failed)
        self.assertNotIn("等待", failed)
        self.assertEqual(project_history([record("cast", "waiting_fp")], "all"), [])

    def test_running_tactics_and_cancellation(self):
        rows = [record("focus", "tracking"), record("position", "following"),
                record("cancel", "cancelled")]
        lines = history_lines(project_history(rows, (2,)))
        self.assertIn("正在追踪目标", lines[0])
        self.assertIn("正在跟随", lines[1])
        self.assertIn("原任务已撤销", lines[2])
        self.assertNotIn("已到达", "".join(lines))

    def test_invalid_bounds_and_order(self):
        row = record("move", "queued")
        for entries in ([row] * 65, [row, dict(row, sample_ms=0)], [dict(row, sample_ms=True)]):
            with self.assertRaises(ValueError):
                project_history(entries, "all")
        for slots in ((), (True,), (0,), (11,), (2, 2), "2", [1]):
            with self.assertRaises(ValueError):
                project_history([row], slots)


def history_defs():
    # Inject only the new tool definitions when testing in a pre-1.2 worktree.
    if "get_historyCall" in stdio.DEFS:
        return {}

    def obj(**fields):
        return {"type": "object", "properties": fields, "required": list(fields),
                "additionalProperties": False}

    args = obj(limit={"type": "integer", "minimum": 1, "maximum": 64})
    row = obj(sample_ms={"type": "integer", "minimum": 0},
              slot={"type": "integer", "minimum": 0, "maximum": 10},
              kind={"type": "string"}, code={"type": "string"},
              request_id={"oneOf": [{"$ref": "#/$defs/id"}, {"type": "null"}]})
    data = obj(entries={"type": "array", "maxItems": 64, "items": row})
    return {
        "get_historyCall": obj(tool={"const": "get_history"}, arguments=args),
        "get_historyOutput": {"oneOf": [obj(ok={"const": True}, data=data), {"$ref": "#/$defs/error"}]},
    }


class HistoryPipeTests(unittest.IsolatedAsyncioTestCase):
    async def fake_call(self, reply, *, extra="", status=0):
        # Intercept argv before process creation. Only a local inline stub runs.
        start = stdio._start

        async def fake_start(argv):
            self.assertEqual(tuple(argv), (sys.executable, "-B", "-m", "bridge.agent_cli",
                                           "call", "get_history"))
            script = ("import json,sys; assert json.load(sys.stdin.buffer)=={'limit':2}; "
                      f"print({json.dumps(reply)!r}); print({extra!r},end=''); sys.exit({status})")
            return await start((sys.executable, "-B", "-c", script))

        with patch.dict(stdio.DEFS, history_defs()), patch.object(stdio, "_start", fake_start):
            return await read_history(2, (2,))

    async def test_one_shot_cli(self):
        reply = dict(ok=True, data=dict(entries=[record("cast", "no_fp", slot=1),
                                                record("cast", "effect_unknown")]))
        self.assertEqual(await self.fake_call(reply), [
            dict(slot=2, kind="cast", code="effect_unknown", age_ms=0)])

    async def test_bad_envelope_extra_lines_and_failure(self):
        row = record("cast", "effect_unknown")
        for entries in ([dict(row, ref="secret")], [dict(row, slot=True)], [row] * 3):
            with self.assertRaises(ValueError):
                await self.fake_call(dict(ok=True, data=dict(entries=entries)))
        good = dict(ok=True, data=dict(entries=[]))
        with self.assertRaises(ValueError):
            await self.fake_call(good, extra="{}")
        with self.assertRaises(ValueError):
            await self.fake_call(good, status=1)
        with self.assertRaises(ValueError):
            await self.fake_call(dict(ok=False, code="disconnected"))

    async def test_bad_limit_and_legacy_schema_do_not_start_cli(self):
        with patch.object(stdio, "_start") as start, patch.dict(stdio.DEFS, history_defs()):
            for limit in (0, True, 1.0, 65):
                with self.assertRaisesRegex(ValueError, r"invalid 1\.2 get_historyCall"):
                    await read_history(limit, "all")
            del stdio.DEFS["get_historyCall"]
            with self.assertRaisesRegex(ValueError, r"invalid 1\.[01] get_historyCall"):
                await read_history(1, (2,))
            start.assert_not_called()
