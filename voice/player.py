"""Local player captions and PTT telemetry. No host, TTS or logging callbacks."""
import ctypes as c
from ctypes import wintypes as w
from contextlib import ExitStack
import threading

from agent.stdio import _ACTIONS, _CODES
from voice_contract import integer, now_ms, printable
from .subtitles import _Window


_REASONS = {
    "accepted": "已识别", "unrecognized": "无有效转写", "low_confidence": "置信度低",
    "unscored": "无置信度，未放行", "echo": "回声", "stale": "已超时",
    "not_awake": "未唤醒", "not_addressed": "未点名", "awake": "已唤醒",
    "unclear_name": "称呼不清，请直接说号位和动作",
    "busy": "识别器忙", "inactive": "话轮失效", "aborted": "已中止",
    "recognizer_error": "识别失败", "load_failed": "引擎加载失败",
    "bad_wave": "音频格式错误", "key_unavailable": "按键不可用",
    "quiet": "未触发语音", "short": "语音太短", "too_long": "语音超长",
    "submitted": "已分段，等待识别", "speech": "正在收音",
    "restarting": "正在重载识别器", "recovered": "识别器已恢复，请重说",
}
_DEVICES = {
    "opening": "正在打开", "recording": "已就绪", "muted": "已静音",
    "offline": "设备离线", "closed": "已关闭", "text": "仅文字",
    "switching": "切换中", "replay_ready": "WAV 回放",
}
_AUDIO = {"sapi": "SAPI", "sensevoice": "SenseVoice", "paraformer": "Paraformer"}
_MODE = {"ptt": "PTT", "wake": "唤醒", "open": "点名", "free": "自由对话", "text": "文字"}
_PHASE = {"pressed": "已按下", "held": "按住中", "released": "已松开"}
BINDING = {
    "missing": "队友未在场或已倒下，请等待复活或在赐福重召。",
    "waiting": "暂时无法指挥，请等游戏恢复并离开赐福。",
    "ungranted": "队友在场，等待游戏恢复指挥权限。",
    "ready": "队友已重新接入，请重新下令。",
}
_DECISIONS = dict(_ACTIONS, orders="多条指令", silent="保持沉默", say="答话")
_DISCARD = {
    "expired input": "输入过期", "interrupted": "被打断", "pending": "上一条仍在处理",
    "stale": "战况过期", "invalidated": "已失效", "model_error": "角色响应出错",
    "speech_local_only": "只允许本机短令", "not_granted or unsupported": "未授权或不支持",
}


def _n(value):
    return str(value) if integer(value) else "—"


def _label(items, value, default="—"):
    return items.get(value, default) if isinstance(value, str) else default


def reconnect_notice(info):
    """A tool timeout doesn't establish that the game itself disconnected."""
    if info.get("state") == "restored":
        return "语音控制已恢复，旧指令未重发。"
    if info.get("state") != "waiting" or info.get("attempt", 1) != 1:
        return None
    if info.get("reason") == "unknown_result":
        return "指令结果未确认，正在重连。旧指令不会重发。"
    if info.get("stage") in ("game_eof", "game_invalid", "game_heartbeat", "game_io"):
        return "游戏连接中断，正在重连。请稍后重新下令。"
    if info.get("reason") == "frame_timeout":
        return "暂时收不到战况，正在重连。请稍后重新下令。"
    if info.get("reason") in ("world_changed", "session_changed", "not_granted"):
        return "正在重连并确认队友状态。请稍后重新下令。"
    return "语音控制暂时不可用，正在重连。请稍后重新下令。"


class PlayerDisplay:
    """Call from the console loop. Only transcript() may ever display user text."""

    def __init__(self, captions, diagnostics, emit):
        self.captions, self.diagnostics, self.emit = captions, diagnostics, emit
        self.closed = self.test = False
        self.device = self.key = self.mode = self.engine = "—"
        self._overlay = _Overlay(emit, diagnostics) if captions == "overlay" else None
        self._binding = None
        self.clear()

    def clear(self):
        self._last_held = None
        self._short = False
        self._request = None
        self._level = (0, 0)
        self._lines = [self.device, "等待输入", "电平  —", "识别  —", "耗时  —",
                       self._binding or "判断  —", "提交  —", "回执  —"]
        if self._overlay:
            self._overlay.clear()

    def close(self):
        if not self.closed:
            self.closed = True
            self.clear()
            if self._overlay:
                self._overlay.close()

    def _reason(self, reason):
        if reason == "inactive" and self._binding:
            return self._binding
        if self.test and reason == "accepted":
            return "识别测试通过，未执行"
        return _label(_REASONS, reason, "未通过")

    def transcript(self, text, reason, turn):
        if self.closed or self.captions not in ("console", "overlay") or not printable(text, 512):
            return
        status = self._reason(reason)
        if reason not in ("accepted", "awake"):
            status = "未采用 · " + status
        line = f"我  #{_n(turn)}  ·  {status}    {text}"
        if not self._overlay or not self._overlay.caption(line):
            self.emit(line)

    def event(self, kind, data):
        if self.closed:
            return
        info = data if isinstance(data, dict) else {}
        state = info.get("state")
        if kind == "reconnect":
            # Fixed local notices only. They are not role speech or transcripts.
            message = reconnect_notice(info)
            if state == "restored":
                self._binding = None
            if message and self._overlay:
                self._overlay.caption(message)
            return
        if kind == "audio" and state == "configured":
            self.test = info.get("test") is True
            self.clear()
        if not self.diagnostics:
            return
        if kind == "ptt":
            phase = info.get("phase")
            if phase not in _PHASE:
                return
            if phase == "pressed":
                self.clear()
            now = now_ms()
            if phase == "held":
                if self._last_held is not None and now - self._last_held < (60 if self._overlay else 450):
                    return
                self._last_held = now
            self._level = info.get("peak"), info.get("threshold")
            self._lines[1] = (f"{self.key}  {_PHASE[phase]}  {_n(info.get('held_ms'))} ms"
                              f"    有声 {_n(info.get('active_ms'))} ms")
            self._lines[2] = (f"原始 {_n(info.get('raw_peak'))}    有效 {_n(self._level[0])}"
                              f"    门限 {_n(self._level[1])}")
            if phase == "released":
                self._short = info.get("outcome") == "short"
                self._lines[3] = "分段  " + self._reason(info.get("outcome"))
            indices = (1, 2, 3) if phase == "released" else (1, 2)
        elif kind == "audio":
            indices = self._audio(state, info)
        elif not self.test:
            indices = self._host(kind, data, info)
        else:
            return
        if not indices or self._overlay and self._overlay.panel(tuple(self._lines), self._level):
            return
        self.emit("[PTT] " + "  ·  ".join(self._lines[i] for i in indices))

    def _set_device(self, device):
        mic = "默认设备" if device is None else "设备 #" + _n(device)
        self.device = f"{self.mode}   {mic}   ·   {self.engine}" + ("   仅测试" if self.test else "")
        self._lines[0] = self.device

    def _audio(self, state, info):
        if state == "configured":
            from .capture import validate_key
            try:
                self.key = validate_key(info.get("key")).upper()
            except ValueError:
                self.key = "—"
            self.mode = _label(_MODE, info.get("listen"))
            self.engine = _label(_AUDIO, info.get("engine"))
            self._set_device(info.get("device"))
            self._lines[1] = self.key + "   等待按下" if self.mode == "PTT" else "等待输入"
            self._lines[2] = "门限  " + _n(info.get("threshold"))
            return 0, 1, 2
        if state in _DEVICES:
            if state in ("switching", "muted", "offline", "closed", "text"):
                self.clear()
            self._lines[1] = f"{self.key}   {_DEVICES[state]}"
            if state == "recording" and "device" in info:
                self._set_device(info["device"])
                return 0, 1
            return (1,)
        if state == "aborted" and self._short:
            # One short segment emits both its release cause and a generic abort.
            self._short = False
            return ()
        if state not in _REASONS and "asr_ms" not in info:
            return ()
        self._lines[3] = "识别  " + self._reason(state)
        if "asr_ms" not in info:
            return (3,)
        score = info.get("confidence")
        value = f"{score:.3f}" if type(score) in (float, int) and 0 <= score <= 1 else "无"
        self._lines[4] = (f"语音 {_n(info.get('speech_ms'))} ms    ASR {_n(info.get('asr_ms'))} ms"
                          f"    置信 {value}")
        return 3, 4

    def _host(self, kind, data, info):
        # Use only known labels. Never dump request bodies, actor IDs or unknown strings.
        if kind == "voice_binding" and info.get("state") in BINDING:
            state = info["state"]
            self._binding = BINDING[state] if state != "ready" else None
            self.clear()
            self._lines[5] = BINDING[state]
            if self._overlay:
                self._overlay.caption(BINDING[state])
        elif kind == "clarify":
            if info.get("reason") in ("pending", "unverified_task", "transfer_failed"):
                return
            from agent.voice_host import clarify_text
            slots = [n for n in info.get("slots", ()) if integer(n, 1, 10)]
            try:
                hint = clarify_text(dict(reason=info.get("reason"), slots=slots))
            except (IndexError, KeyError, TypeError):
                hint = "指令待确认"
            self._lines[5] = "未下达  " + hint
        elif kind == "discard":
            self._lines[5] = "已丢弃  " + _label(_DISCARD, data, "本轮未采用")
        elif kind == "speech_context":
            reading = _label({"name": "角色称呼", "direction": "站位方向", "heal": "低血治疗",
                              "heal_review": "治疗复盘", "conversation": "对话，不下令"}, info.get("kind"))
            self._lines[5] = "听写语境  " + reading
        elif kind == "voice_route":
            route = _label({"follow": "跟随", "position": "站位", "beckon": "招手", "switch": "转火",
                            "chat": "交流", "interpret": "理解指令", "review": "复盘"}, info.get("kind"), "理解")
            self._lines[5] = f"角色  {route} · 等待回复"
        elif kind == "dialogue":
            self._lines[6] = "对话  " + _label(dict(answered="已回答", skipped="沉默", timeout="超时",
                                                  unavailable="不可用", invalid="未通过检查"),
                                              info.get("state"))
            return (6,)
        elif kind == "preview":
            from agent.voice_practice import describe
            self._lines[6:8] = ["预览  " + describe(data), "未连接游戏"]
            return 6, 7
        elif kind == "voice_decision":
            source = "本地" if info.get("source") == "local" else "角色"
            self._lines[5] = (f"判断  {source} · {_label(_DECISIONS, info.get('action'))}"
                              f"    {_n(info.get('elapsed_ms'))} ms")
        elif kind == "submit":
            self._request = info.get("request_id")
            slots = "、".join(f"{t['slot']}号" for t in info.get("targets", ())
                             if isinstance(t, dict) and integer(t.get("slot"), 1, 10))
            self._lines[6] = f"提交  {_label(_ACTIONS, info.get('tool'))}    {slots}"
            self._lines[7] = "回执  等待中"
            return 6, 7
        elif kind in ("receipt", "error") and info.get("request_id") == self._request:
            results = []
            for row in info.get("outcomes", ()):
                slot = row["target"]["slot"]
                if integer(slot, 1, 10):
                    results.append(f"{slot}号 {_label(_CODES, row.get('code'), '结果未知')}")
            self._lines[7] = "回执  " + ("   ".join(results) or "请求失败")
            return (7,)
        else:
            return ()
        return (5,)


class _Overlay:
    """One writer per UI thread. Caption expiry never removes diagnostics."""

    def __init__(self, emit, diagnostics):
        self.emit, self.diagnostics = emit, diagnostics
        self._lock, self._changed = threading.Lock(), threading.Event()
        self._caption = self._panel = None
        self._closed = self._failed = False
        self._thread = threading.Thread(target=self._run, daemon=True, name="echo-player-caption")
        self._thread.start()

    def caption(self, line):
        with self._lock:
            if self._failed:
                return False
            self._caption = line, now_ms() + max(3000, min(9000, len(line) * 150))
            self._changed.set()
            return True

    def panel(self, lines, level):
        with self._lock:
            if self._failed:
                return False
            self._panel = lines, level
            self._changed.set()
            return True

    def clear(self):
        with self._lock:
            self._caption = self._panel = None
            self._changed.set()

    def close(self):
        self._closed = True
        self.clear()
        self._thread.join(.25)

    def _run(self):
        try:
            with ExitStack() as stack:
                windows = [stack.enter_context(_Caption())]
                if self.diagnostics:
                    windows.append(stack.enter_context(_Panel()))
                visible = [None, None]
                while not self._closed:
                    with self._lock:
                        self._changed.clear()
                        if self._caption and now_ms() >= self._caption[1]:
                            self._caption = None
                        items = self._caption, self._panel
                    windows[0].pump()
                    rect = windows[0].game() if any(items) else None
                    for i, window in enumerate(windows):
                        item = items[i]
                        if not item or not rect:
                            if visible[i]:
                                window.hide()
                                visible[i] = None
                        elif visible[i] != (item, rect):
                            window.draw(item, rect)
                            if (not self._closed and item is (self._caption, self._panel)[i]
                                    and window.user.GetForegroundWindow() == rect[0]):
                                window.show()
                                visible[i] = item, rect
                            else:
                                window.hide()
                                visible[i] = None
                    self._changed.wait(.045 if any(items) else .2)
        except (AttributeError, OSError, ValueError, c.ArgumentError):
            with self._lock:
                self._failed = True
                caption, panel = self._caption, self._panel
                self._caption = self._panel = None
            if not self._closed:
                self.emit("玩家浮窗不可用，已切换至本机终端。")
                if caption and now_ms() < caption[1]:
                    self.emit(caption[0])
                if panel:
                    self.emit("[PTT] " + "  ·  ".join(panel[0]))


class _Caption(_Window):
    def draw(self, item, rect):
        # Keep the compass and the companion's bottom captions free.
        _, _, y, width, height = rect
        size = max(15, min(48, height // 34))
        limit = max(12, int(width * .74 / size) * 2 - 4)
        line = item[0]
        super().draw(line if len(line) <= limit else line[:limit - 1] + "…", rect)
        left, _, bw, bh = self.bounds
        top = min(height // 7, height * 3 // 10 - bh - size // 3)
        self.bounds = left, y + max(0, top), bw, bh


class _Panel(_Window):
    def draw(self, item, rect):
        lines, (peak, threshold) = item
        _, x, y, width, height = rect
        size = max(10, min(32, height // 56, width // 25))
        step = size * 3 // 2
        bw, bh = 23 * size, len(lines) * step + 2 * size
        u, g = self.user, self.gdi
        screen = u.GetDC(None)
        dc = g.CreateCompatibleDC(screen)
        font = g.CreateFontW(-size, 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 4, 0, "Microsoft YaHei UI")
        bitmap = g.CreateCompatibleBitmap(screen, bw, bh)

        def fill(left, top, right, bottom, color):
            brush = g.CreateSolidBrush(color)
            try:
                if not brush or not u.FillRect(dc, c.byref(w.RECT(left, top, right, bottom)), brush):
                    raise OSError("panel fill")
            finally:
                if brush:
                    g.DeleteObject(brush)

        try:
            if not all((screen, dc, font, bitmap)):
                raise OSError("panel resources")
            previous = g.SelectObject(dc, bitmap)
            g.SelectObject(dc, font)
            g.SetBkMode(dc, 1)
            fill(0, 0, bw, bh, 0x211D17)
            fill(0, 0, bw, step + size // 2, 0x3B3228)
            for i, text in enumerate(lines):
                top = size // 4 + i * step + (size if i >= 3 else 0)
                box = w.RECT(size, top, bw - size, top + step)
                g.SetTextColor(dc, 0x8CBAD3 if i == 0 else 0xEDF6FD if i in (1, 3, 7) else 0xC3B7AD)
                # DT_NOPREFIX | DT_SINGLELINE | DT_VCENTER | DT_END_ELLIPSIS
                if not u.DrawTextW(dc, text, -1, c.byref(box), 0x8824):
                    raise OSError("panel text")
            top = size // 2 + 3 * step
            bottom = top + max(3, size // 4)
            fill(size, top, bw - size, bottom, 0x4F453D)
            if integer(peak) and integer(threshold, 1):
                # Fixed scale relative to the selected gate. Tick marks its exact position.
                span = bw - 2 * size
                tick = size + span // 3
                end = size + min(span, span * peak // (threshold * 3))
                if end > size:
                    fill(size, top, end, bottom, 0x9EC989 if peak >= threshold else 0x8CBAD3)
                fill(tick, top - 2, tick + 2, bottom + 2, 0xEDF6FD)
            g.SelectObject(dc, previous)
            old = u.SendMessageW(self.hwnd, 0x172, 0, bitmap)
            bitmap = None
            if old:
                g.DeleteObject(old)
            self.bounds = x + width - bw - size, y + min(height - bh, height * 3 // 10), bw, bh
        finally:
            g.DeleteDC(dc)
            g.DeleteObject(font)
            if bitmap:
                g.DeleteObject(bitmap)
            u.ReleaseDC(None, screen)
