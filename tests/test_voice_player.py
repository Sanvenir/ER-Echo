"""Local-only PTT diagnostics. No input, game handles, sound or real windows."""
import threading
import unittest
from unittest.mock import MagicMock, patch

from voice.player import PlayerDisplay


CFG = dict(state="configured", engine="sensevoice", key="F3", device=None,
           threshold=400, listen="ptt", test=False)


def sample(phase, outcome="", **overrides):
    return dict(phase=phase, outcome=outcome, peak=320, raw_peak=790,
                threshold=400, held_ms=800, active_ms=500) | overrides


class Player(unittest.TestCase):
    def setUp(self):
        self.lines = []

    def make(self, captions=None, diagnostics=True):
        display = PlayerDisplay(captions, diagnostics, self.lines.append)
        self.addCleanup(display.close)
        display.event("audio", CFG)
        return display

    @patch("voice.player._Overlay")
    def test_reconnect_notices_are_local_even_without_ptt_diagnostics(self, overlay):
        display = self.make("overlay", False)
        for state in ("waiting", "restored"):
            display.event("reconnect", dict(state=state, reason="tool_timeout", text="私人转写"))
        messages = [c.args[0] for c in overlay.return_value.caption.call_args_list]
        self.assertIn("正在重连", messages[0])
        self.assertIn("已恢复", messages[1])
        self.assertNotIn("游戏连接中断", messages[0])
        self.assertNotIn("私人转写", "".join(messages))
        display.event("reconnect", dict(state="waiting", stage="game_eof", attempt=1))
        self.assertIn("游戏连接中断", overlay.return_value.caption.call_args.args[0])
        display.event("reconnect", dict(state="waiting", stage="game_eof", attempt=2))
        self.assertEqual(overlay.return_value.caption.call_count, 3)
        self.assertFalse(self.lines)

    def test_caption_opt_in_independent_of_diagnostics(self):
        off = self.make(None, False)
        off.transcript("二号归队", "accepted", 1)
        off.event("ptt", sample("pressed"))
        self.assertFalse(self.lines)
        meter = self.make()
        meter.transcript("私人文字", "accepted", 1)
        meter.event("audio", dict(state="low_confidence", confidence=.63, asr_ms=25,
                                  speech_ms=350, text="私人文字"))
        meter.event("say", "私人文字")
        self.assertNotIn("私人文字", "".join(self.lines))
        self.assertIn("0.630", self.lines[-1])
        self.assertIn("25 ms", self.lines[-1])
        self.assertIn("置信度低", self.lines[-1])
        self.assertIn("350 ms", self.lines[-1])

    def test_transcript_displays_recognized_text_and_rejection_only(self):
        p = self.make("console", False)
        p.transcript("小岚二号回来", "low_confidence", 9)
        self.assertIn("小岚二号回来", self.lines[0])
        self.assertIn("未采用", self.lines[0])
        self.assertIn("#9", self.lines[0])
        p.transcript("文字\n伪造", "accepted", 10)
        p.transcript("二号回来", "accepted", 11)
        self.assertEqual(len(self.lines), 2)
        self.assertIn("已识别", self.lines[-1])
        self.assertNotIn("执行", self.lines[-1])
        p.close()
        p.event("audio", CFG)
        p.transcript("已结束", "accepted", 12)
        self.assertEqual(len(self.lines), 2)

    def test_test_mode_never_claims_execution(self):
        p = self.make("console")
        p.event("audio", dict(CFG, test=True))
        p.event("audio", dict(state="accepted", asr_ms=123, speech_ms=788, confidence=None))
        p.transcript("二号回来", "accepted", 1)
        self.assertIn("未执行", self.lines[-1])
        self.assertIn("置信 无", self.lines[-2])
        before = self.lines.copy()
        p.event("submit", dict(tool="move"))
        p.event("receipt", dict(outcomes=[]))
        p.event("clarify", dict(reason="uncertain", slots=[]))
        self.assertEqual(before, self.lines)

    def test_measurement_throttle_preserves_release_and_device_changes(self):
        p = self.make()
        for phrase in ("默认设备", "F3", "400", "SenseVoice"):
            self.assertIn(phrase, self.lines[-1])
        p.event("audio", dict(state="recording", device=2))
        self.assertIn("设备 #2", self.lines[-1])
        p.event("ptt", sample("pressed"))
        self.assertIn("已按下", self.lines[-1])
        self.assertIn("原始 790", self.lines[-1])
        self.assertIn("有效 320", self.lines[-1])
        self.assertIn("有声 500 ms", self.lines[-1])
        with patch("voice.player.now_ms", return_value=1000):
            before = len(self.lines)
            for _ in range(20):
                p.event("ptt", sample("held"))
            self.assertEqual(len(self.lines) - before, 1)
            p.event("ptt", sample("released", "short"))
            p.event("audio", dict(state="aborted"))
            self.assertIn("已松开", self.lines[-1])
            self.assertIn("语音太短", self.lines[-1])
        for outcome, expected in (("quiet", "未触发"), ("too_long", "超长"), ("submitted", "已分段")):
            p.event("ptt", sample("pressed"))
            p.event("ptt", sample("released", outcome))
            self.assertIn(expected, self.lines[-1])
        p.event("audio", dict(state="recording", device=None))
        self.assertIn("默认设备", self.lines[-1])

    def test_host_only_known_labels_and_current_request(self):
        p = self.make()
        p.event("clarify", dict(reason="not_granted", slots=[2]))
        self.assertIn("未授权", self.lines[-1])
        p.event("voice_decision", dict(action="move", source="local", elapsed_ms=19))
        self.assertIn("归队", self.lines[-1])
        self.assertIn("19 ms", self.lines[-1])
        target = dict(slot=2, actor_id="secret")
        p.event("submit", dict(request_id="secret", tool="move", targets=[target]))
        self.assertIn("等待中", self.lines[-1])
        row = dict(target=target, state="completed", code="arrived")
        p.event("receipt", dict(request_id="old", outcomes=[row]))
        self.assertNotIn("已到达", self.lines[-1])
        p.event("receipt", dict(request_id="secret", outcomes=[row]))
        self.assertIn("2号 已到达", self.lines[-1])
        p.event("receipt", dict(request_id="secret", outcomes=[dict(row, code="secret")]))
        p.event("discard", "secret")
        self.assertNotIn("secret", "".join(self.lines))
        p.clear()
        before = self.lines.copy()
        p.event("receipt", dict(request_id="secret", outcomes=[row]))
        self.assertEqual(before, self.lines)

    def test_overlay_route_never_mirrors_or_reuses_captions(self):
        with patch("voice.player._Overlay") as factory:
            p = self.make("overlay")
            ui = factory.return_value
            p.transcript("私人文字", "accepted", 3)
            self.assertIn("私人文字", ui.caption.call_args.args[0])
            p.event("ptt", sample("pressed"))
            lines, level = ui.panel.call_args.args
            self.assertNotIn("私人文字", "".join(lines))
            self.assertEqual(level, (320, 400))
            self.assertFalse(self.lines)
            ui.reset_mock()
            p.clear()
            ui.clear.assert_called_once()
            p.close()
            p.close()
            ui.close.assert_called_once()

    def test_foreground_changes_hide_window_and_close_worker(self):
        shown, hidden = threading.Event(), threading.Event()
        win = MagicMock()
        win.game.return_value = (5, 0, 0, 1920, 1080)
        win.user.GetForegroundWindow.return_value = 5
        win.show.side_effect = shown.set
        win.hide.side_effect = hidden.set
        with patch("voice.player._Caption") as caption:
            caption.return_value.__enter__.return_value = win
            p = self.make("overlay", False)
            p.transcript("一号回来", "accepted", 1)
            self.assertTrue(shown.wait(2))
            win.game.return_value = None
            self.assertTrue(hidden.wait(2))
            p.close()
            self.assertFalse(p._overlay._thread.is_alive())
            self.assertFalse(self.lines)

    def test_no_show_if_game_loses_focus_during_draw(self):
        hidden = threading.Event()
        win = MagicMock()
        win.game.return_value = (5, 0, 0, 1920, 1080)
        win.user.GetForegroundWindow.return_value = 6
        win.hide.side_effect = hidden.set
        with patch("voice.player._Caption") as caption:
            caption.return_value.__enter__.return_value = win
            p = self.make("overlay", False)
            p.transcript("失焦", "accepted", 1)
            self.assertTrue(hidden.wait(2))
            p.close()
            win.show.assert_not_called()

    def test_ui_failure_local_fallback_only(self):
        with patch("voice.player._Caption", side_effect=OSError("secret")):
            p = self.make("overlay", False)
            p._overlay._thread.join(2)
            p.transcript("二号招手", "accepted", 1)
            self.assertIn("本机终端", self.lines[0])
            self.assertIn("二号招手", self.lines[1])
            self.assertNotIn("secret", "".join(self.lines))
