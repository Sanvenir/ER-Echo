"""Synthetic, validated game outcomes. No game, provider, ASR or audio device."""
from types import SimpleNamespace
import unittest

from agent.role import focus
from agent.stdio import history_lines, project_history
from agent.voice_feedback import FRESH_MS, Feedback, follow_up
from agent.voice_host import _short
from harness.speech import speakable
from test_role_host import A2
from test_role_tactics import receipt
from test_voice_role import VoiceFixture


def request(tool, number=1, slots=(2,), **tactic):
    return SimpleNamespace(tool=tool, number=number, targets=[dict(slot=n) for n in slots],
                           tactic=tactic, receipt=None)


class SpokenOrder(VoiceFixture):
    async def test_real_host_combines_switch_order_with_line_but_only_reports_verified_outcomes(self):
        ack = "好，我配合你。"
        intent = focus("weights", assist=100, protect=0) | dict(say=ack)
        await self.begin(intent, local_commands=True, spoken_feedback=True, coalesce_feedback=True)
        self.tools.answers.append(receipt([A2], "accepted", "queued"))
        self.say("始终跟我转火")
        await self.tick(2)
        self.assertEqual(self.out("acknowledge"), [ack])
        self.assertFalse(self.out("say") or self.out("feedback"))
        key, = self.host.pending
        for revision, state, code in ((2, "running", "tracking"), (3, "failed", "target_lost")):
            self.tools.answers.append(receipt([A2], state, code, revision))
            self.tools.events("result_changed", request_id=key)
            await self.tick()
        self.assertEqual(self.out("feedback"), ["二号正按转火指令追踪目标。", "二号失去了目标。"])
        self.say("二号转火结果怎么样？")
        await self.tick()
        self.assertEqual(self.out("feedback")[-1], "二号失去了目标。")
        self.assertEqual(self.out("acknowledge"), [ack])
        self.assertEqual(len(self.inputs), 1)
        self.assertEqual(len(self.tools.writes), 1)
        self.assertNotIn("say", self.tools.writes[0]["arguments"])


class ReceiptSpeech(unittest.TestCase):
    def setUp(self):
        self.report = Feedback(coalesce=True)

    def receipt(self, task, now, *results, query=False):
        self.assertEqual(len(results), len(task.targets))
        task.receipt = dict(outcomes=[dict(state=state, code=code) for state, code in results])
        self.report.record(task, query=query, error=False, now=now)

    def test_acknowledge_once_and_keep_the_receipt_for_review(self):
        task = request("move")
        self.receipt(task, 0, ("accepted", "queued"))
        ack = self.report.acknowledge
        self.assertEqual(ack(0, "这就来！", 10), "这就来！")
        self.assertIsNone(ack(0, "收到。", 11))
        self.assertIsNone(self.report.take(500))
        self.assertEqual(self.report.review("归队了吗？", 501), "二号的归队指令还在排队。")
        self.receipt(task, 600, ("running", "moving"), query=True)
        self.assertIsNone(ack(0, "收到。", 600))
        self.assertIsNone(self.report.take(1100))
        self.receipt(task, 1200, ("completed", "arrived"), query=True)
        self.assertEqual(self.report.take(1200), "二号已归队。")
        self.assertIsNone(self.report.take(1300))

    def test_immediate_outcomes_never_accept_a_late_acknowledgement(self):
        for tool, state, code, phrase in (
                ("cast", "completed", "effect_observed", "观察到施法效果"),
                ("cast", "completed", "effect_unknown", "效果尚未确认"),
                ("cast", "failed", "no_fp", "蓝量不足"),
                ("cancel", "completed", "cancelled", "任务已取消"),
                ("cancel", "failed", "not_active", "未能撤销"),
                ("position", "expired", "deadline", "指令已过期"),
                ("focus", "failed", "target_lost", "失去了目标"),
                ("focus", "preempted", "superseded", "已被新指令替换"),
                ("focus", "preempted", "player_override", "玩家指令打断"),
                ("move", "failed", "unavailable", "暂时无法执行")):
            with self.subTest(code=code):
                self.report.begin(0)
                self.receipt(request(tool), 10, (state, code))
                self.assertIsNone(self.report.acknowledge(0, "收到！", 10))
                line = self.report.take(10)
                self.assertIn(phrase, line)
                self.assertEqual(speakable(line), line)
                self.assertEqual(_short(line).kind, "chat")
                self.assertIsNone(self.report.take(11))

    def test_navigation_failures_are_distinct_in_speech_review_and_public_history(self):
        for tool, code, phrase in (
                ("focus", "target_too_far", "超出追击范围"),
                ("focus", "pursuer_too_far", "离你太远"),
                ("focus", "no_progress", "靠近敌人"),
                ("focus", "height_gap", "高差太大"),
                ("position", "height_gap", "高差太大"),
                ("position", "position_too_far", "指定位置太远"),
                ("position", "position_changed", "确认新的位置"),
                ("position", "no_progress", "靠近指定位置"),
                ("set_rule", "no_progress", "施救"),
                ("position", "unreachable", "无法到达")):
            with self.subTest(tool=tool, code=code):
                self.report.begin(0)
                self.receipt(request(tool), 10, ("failed", code))
                self.assertIsNone(self.report.acknowledge(0, "收到！", 10))
                line = self.report.take(10)
                self.assertIn(phrase, line)
                self.assertEqual(speakable(line), line)
                self.assertEqual(self.report.review("刚才怎么样了？", 20), line)
                rows = project_history([dict(slot=2, kind=tool, code=code, sample_ms=10)], (2,))
                self.assertEqual([r["code"] for r in rows], [code])
                summary, = history_lines(rows)
                self.assertNotIn(code, summary)

    def test_tracking_does_not_imply_a_hit_or_a_kill(self):
        task = request("focus", policy=dict(mode="weights", assist=100, protect=0))
        self.receipt(task, 10, ("running", "targeting"))
        self.assertEqual(self.report.acknowledge(0, "我配合你。", 10), "我配合你。")
        self.assertIsNone(self.report.take(500))
        self.assertIn("转火指令选敌", self.report.review("刚才转火了吗？", 501))
        self.receipt(task, 600, ("running", "tracking"), query=True)
        self.assertEqual(self.report.take(600), "二号正按转火指令追踪目标。")
        self.receipt(task, 650, ("running", "tracking"), query=True)
        self.assertIsNone(self.report.take(650))
        self.receipt(task, 700, ("completed", "target_down"), query=True)
        self.assertEqual(self.report.take(700), "二号的目标已倒下。")
        self.assertEqual(self.report.review("二号转火结果怎么样？", 800), "二号的目标已倒下。")

    def test_replaced_task_never_overwrites_the_new_one_or_speaks_twice(self):
        old = request("focus", policy=dict(mode="force", assist=0))
        self.receipt(old, 0, ("running", "tracking"))
        self.assertEqual(self.report.take(0), "二号正在追踪目标。")
        self.assertIn("没有可核实", self.report.review("转火成功了吗？", 5))
        self.report.begin(0)
        current = request("position", 2)
        self.receipt(current, 10, ("running", "following"))
        self.assertEqual(self.report.take(10), "二号正在跟随。")
        self.assertNotIn("正在追踪", self.report.review("追击结果怎么样？", 11))
        self.receipt(old, 20, ("preempted", "superseded"), query=True)
        self.assertIsNone(self.report.take(20))
        self.assertIn("已被新指令替换", self.report.review("追击结果怎么样？", 21))
        self.assertEqual(self.report.review("做了什么？", 22), "二号正在跟随。")
        self.report.begin(0)
        self.receipt(request("cancel", 3), 30, ("completed", "cancelled"))
        self.assertEqual(self.report.take(30), "二号的任务已取消。")
        self.receipt(current, 40, ("preempted", "cancelled"), query=True)
        self.assertIsNone(self.report.take(40))
        self.assertIn("任务已取消", self.report.review("跟随结果怎么样？", 41))
        self.assertIn("任务已取消", self.report.review("撤销了吗？", 42))

    def test_no_ack_on_interruption_staleness_or_reused_assignment(self):
        task = request("position")
        self.receipt(task, 0, ("running", "following"))
        self.assertIsNone(self.report.acknowledge(0, "收到。", FRESH_MS))
        self.report.interrupt()
        self.assertIsNone(self.report.acknowledge(0, "收到。", 1))
        self.assertIsNone(self.report.acknowledge(1, "收到。", 1))
        self.assertIsNone(self.report.take(1))
        self.report.begin(1)
        self.report.reuse([2])
        self.assertIsNone(self.report.acknowledge(1, "收到。", 2))
        self.assertIn("正在跟随", self.report.review("跟随结果怎么样？", 3))
        self.report.interrupt(clear=True)
        self.assertIn("没有可核实", self.report.review("跟随结果怎么样？", 4))

    def test_initial_rejection_and_lost_lookup_are_different(self):
        task = request("focus")
        self.report.record(task, query=False, error=True, error_code="not_found", now=0)
        self.assertIsNone(self.report.acknowledge(0, "收到。", 0))
        self.assertIn("找不到指定目标", self.report.take(0))
        self.report.begin(0)
        task = request("focus", 2)
        self.receipt(task, 10, ("accepted", "queued"))
        self.report.acknowledge(0, "我去看看。", 10)
        self.report.record(task, query=True, error=True, error_code="not_found", now=20)
        self.assertEqual(self.report.take(20), "二号的选敌结果尚未确认。")
        self.report.record(task, query=True, error=True, error_code="unknown_result", now=30)
        self.assertIsNone(self.report.take(30))
        self.receipt(task, 40, ("failed", "no_contact"), query=True)
        self.assertEqual(self.report.take(40), "二号没有可用目标。")

    def test_latest_group_report_includes_failures_even_if_previous_line_was_replaced(self):
        task = request("cast", slots=(1, 2))
        self.receipt(task, 0, ("accepted", "queued"), ("accepted", "queued"))
        self.assertTrue(self.report.acknowledge(0, "交给我们。", 0))
        self.assertIsNone(self.report.take(500))
        self.receipt(task, 510, ("failed", "out_of_range"), ("running", "preparing"), query=True)
        self.assertEqual(self.report.take(510), "一号超出施法距离。")
        self.receipt(task, 600, ("failed", "out_of_range"), ("completed", "effect_unknown"), query=True)
        self.assertEqual(self.report.take(600), "一号超出施法距离。二号施法结束，效果尚未确认。")
        self.assertEqual(self.report.review("治疗结果怎么样？", 601),
                         "一号超出施法距离。二号施法结束，效果尚未确认。")
        self.report.begin(0)
        self.receipt(request("cast", 2, (1, 2)), 800, ("failed", "busy"), ("accepted", "queued"))
        self.assertIsNone(self.report.acknowledge(0, "交给我们。", 800))
        self.assertNotIn("正忙", self.report.take(800) or "")
        self.assertIn("正忙", self.report.review("一号施法了吗", 801))

    def test_followups_do_not_extract_orders(self):
        for question in ("二号转火结果怎么样？", "刚才取消成功了吗？", "撤销了吗？", "刚才追击了吗？",
                         "二号归队了吗？", "刚才治疗了吗？"):
            self.assertTrue(follow_up(question), question)
        for line in ("二号撤销", "二号打这个", "转火", "二号招手", "如果没追上就回来"):
            self.assertFalse(follow_up(line), line)

    def test_companion_speaks_real_results_only_and_answers_when_asked(self):
        self.report = Feedback(coalesce=True, companion=True)
        task = request("move")
        self.receipt(task, 0, ("accepted", "queued"))
        self.assertEqual(self.report.acknowledge(0, "我来了。", 0), "我来了。")
        self.assertIsNone(self.report.take(500))
        self.receipt(task, 600, ("running", "moving"), query=True)
        self.assertIsNone(self.report.take(1200))
        self.assertEqual(self.report.review("刚才归队了吗？", 1200), "我正往你那儿赶。")
        self.receipt(task, 1210, ("completed", "arrived"), query=True)
        self.assertEqual(self.report.take(1210), "我回来了。")
        self.assertIsNone(self.report.take(1220))
        for code, expected in (("no_fp", "没蓝"), ("effect_unknown", "没看清"),
                               ("out_of_range", "够不着"), ("no_catalyst", "施法媒介")):
            self.report.begin(0)
            self.receipt(request("cast", 2), 2000, ("completed" if code == "effect_unknown" else "failed", code))
            line = self.report.take(2000)
            self.assertIn(expected, line)
            self.assertNotIn("二号", line)
            self.assertEqual(self.report.review("施法了吗？", 2100), line)

    def test_companion_keeps_technical_transitions_silent(self):
        self.report = Feedback(companion=True)
        for reason in ("pending", "unverified_task", "stale", "transfer_failed", "unsupported"):
            self.report.hint(0, reason, [2], "诊断", 0)
            self.assertIsNone(self.report.take(1))
        self.report.hint(0, "no_lock", [2], "诊断", 2)
        self.assertIn("锁给我看看", self.report.take(3))
        for state, code in (("failed", "busy"), ("preempted", "superseded"),
                            ("expired", "deadline"), ("running", "tracking"),
                            ("failed", "interrupted"), ("accepted", "queued")):
            self.report.begin(0)
            self.receipt(request("focus"), 100, (state, code))
            self.assertIsNone(self.report.take(200))
            self.assertEqual(self.report.rows[2].code, code)
            self.assertNotIn("忙", self.report.review("刚才追击了吗", 210))
        self.report.begin(0)
        focused = request("focus")
        focused.receipt = dict(outcomes=[dict(state="expired", code="deadline")])
        self.report.record(focused, query=False, error=False, now=500, engaged=True)
        self.assertIsNone(self.report.take(500))
        self.assertIn("交过手", self.report.review("刚才追击了吗", 510))
