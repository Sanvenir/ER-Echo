"""Voice Assistant tab for ER Echo Setup."""
from __future__ import annotations

from functools import partial
import os

from PySide6.QtCore import QSignalBlocker, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLineEdit, QMessageBox,
    QPushButton, QScrollArea, QSizePolicy, QTextBrowser, QVBoxLayout, QWidget,
)

import er_echo_setup as setup
from er_echo_setup import tr
import setup_theme as theme
import setup_voice as voice


DSH_URL = "https://www.deepseek.com/harness/"
LINKS = (
    ("麦克风权限", "Mic privacy", "ms-settings:privacy-microphone"),
    ("声音设置", "Sound settings", "ms-settings:sound"),
    ("添加音色", "Add voices", "ms-settings:speech"),
    ("VC++ x64", "VC++ x64", "https://aka.ms/vc14/vc_redist.x64.exe"),
)


def _teammate(slot, name=""):
    label = tr("一二三四五六七八九十"[slot - 1] + "号", f"Slot {slot}")
    return f"{label} · {name}" if name else label


class VoiceTab(QScrollArea):
    def __init__(self, window):
        super().__init__()
        self.host = window
        self.child = None
        self.running_target = None
        self._identity = None
        self.report = None
        self.setWidgetResizable(True)
        body = QWidget()
        self.setWidget(body)
        outer = QVBoxLayout(body)
        outer.setContentsMargins(20, 16, 20, 16)
        outer.setSpacing(12)

        def section():
            panel = theme.panel()
            layout = QVBoxLayout(panel)
            layout.setContentsMargins(18, 12, 18, 14)
            layout.setSpacing(9)
            outer.addWidget(panel)
            return layout

        def row(layout):
            bar = QHBoxLayout()
            bar.setSpacing(10)
            layout.addLayout(bar)
            return bar

        def button(bar, action):
            item = QPushButton()
            item.clicked.connect(lambda: action())
            bar.addWidget(item)
            return item

        def hint(layout, role="Muted"):
            text = theme.label(role)
            text.setWordWrap(True)
            text.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            layout.addWidget(text)
            return text

        game = section()
        destination = row(game)
        self.game_title = theme.label("Section")
        destination.addWidget(self.game_title)
        self.target_path = theme.label("Muted")
        self.target_path.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        destination.addWidget(self.target_path, 1)
        self.change = button(destination, lambda: window.tabs.setCurrentIndex(0))
        teammate = row(game)
        self.slot_label = theme.label("Muted")
        teammate.addWidget(self.slot_label)
        self.slot = QComboBox()
        self.slot.setMinimumWidth(98)
        teammate.addWidget(self.slot)
        self.name_label = theme.label("Muted")
        teammate.addWidget(self.name_label)
        self.name = QLineEdit()
        teammate.addWidget(self.name, 1)
        self.name_info = theme.label("Muted")
        teammate.addWidget(self.name_info)
        self.grant_status = hint(game, "Gold")
        modes = row(game)
        self.auto = QCheckBox()
        modes.addWidget(self.auto)
        self.auto.toggled.connect(window.chk_voice.setChecked)
        window.chk_voice.toggled.connect(self.auto.setChecked)
        window.chk_voice.toggled.connect(self.refresh)
        modes.addSpacing(12)
        self.mode_label = theme.label("Muted")
        modes.addWidget(self.mode_label)
        self.role = QComboBox()
        self.role.setMinimumWidth(174)
        modes.addWidget(self.role)
        self.tts = QCheckBox()
        modes.addWidget(self.tts)
        modes.addStretch()
        self.disable = button(modes, self.revoke)
        self.dsh_panel = QWidget()
        game.addWidget(self.dsh_panel)
        dsh = QVBoxLayout(self.dsh_panel)
        dsh.setContentsMargins(0, 0, 0, 0)
        inputs = row(dsh)
        self.listen_label = theme.label("Muted")
        inputs.addWidget(self.listen_label)
        self.listen = QComboBox()
        self.listen.setMinimumWidth(174)
        inputs.addWidget(self.listen)
        self.share = QCheckBox()
        inputs.addWidget(self.share)
        inputs.addStretch()
        self.download = button(inputs, partial(self.open_link, DSH_URL))
        self.perception_hint = hint(dsh)
        self.privacy = hint(dsh, "Gold")
        actions = row(game)
        self.enable = button(actions, lambda: window.setup_install(voice=True))
        self.launch = button(actions, window.setup_launch)
        for widget in (self.enable, self.launch):
            actions.setStretchFactor(widget, 1)
        self.session = hint(game)

        local = section()
        header = row(local)
        self.local_title = theme.label("Section")
        header.addWidget(self.local_title, 1)
        self.test = button(header, self.check)
        self.mic = button(header, partial(self.start, "mic"))
        self.chat = button(header, partial(self.start, "role"))
        self.environment = hint(local, "Gold")
        self.test_hint = hint(local)
        tools = row(outer)
        self.links = [button(tools, partial(self.open_link, url)) for _, _, url in LINKS]
        tools.addStretch()
        self.guide = button(tools, self.show_guide)
        outer.addStretch()
        self.timer = QTimer(self)
        self.timer.setInterval(700)
        self.timer.timeout.connect(self.poll)
        self.role.currentIndexChanged.connect(self._mode_changed)
        self.listen.currentIndexChanged.connect(self._mode_changed)
        self.share.toggled.connect(self.refresh)
        self.slot.currentIndexChanged.connect(self.refresh)
        self.name.textChanged.connect(self.refresh)

    def _mode_changed(self):
        # Consent to push-to-talk must never turn into open-mic consent.
        self.share.setChecked(False)
        self.refresh()

    def save_mode(self, settings, key):
        settings.setValue(key + "/role", self.role.currentData() or "")
        settings.setValue(key + "/listen", self.listen.currentData())
        sharing = self.role.currentData() == "dsh" and self.share.isChecked()
        settings.setValue(key + "/dsh_consent", self.listen.currentData() if sharing else "")

    def restore_mode(self, settings, key):
        role = settings.value(key + "/role") if key else None
        listen = settings.value(key + "/listen") if key else None
        consent = settings.value(key + "/dsh_consent") if key else None
        index = self.role.findData(role)
        self.role.setCurrentIndex(index if index >= 0 else self.role.findData(None))
        self.listen.setCurrentIndex(max(0, self.listen.findData(listen)))
        self.share.setChecked(role == "dsh" and listen == self.listen.currentData() and consent == listen)
        self.refresh()

    def teammate_options(self):
        # The game's grant is authoritative. Never reapply a cached GUI
        # preference over a grant changed by the Agent or another installer.
        if not self._identity or not self._identity[1]:
            return {}
        _, saved = self._identity
        slot, name = self.slot.currentData(), self.name.text().strip()
        return {k: value for k, value in (("slot", slot), ("name", name)) if value != getattr(saved, k)}

    def launch_options(self):
        role = self.role.currentData()
        dsh = role == "dsh"
        sharing = dsh and self.share.isChecked()
        return dict(role=None if dsh else role, tts=self.tts.isChecked(),
                    provider="dsh" if dsh else None, share_transcript=sharing,
                    listen=self.listen.currentData() if sharing else "ptt", **self.teammate_options())

    def retranslate(self):
        self.local_title.setText(tr("本机试音 · 无需游戏", "Offline test · No game needed"))
        self.test.setText(tr("检查环境", "Check environment"))
        self.mic.setText(tr("按键试音", "Mic test"))
        self.chat.setText(tr("角色试聊", "Try a character"))
        self.game_title.setText(tr("离线单人", "Offline game"))
        self.change.setText(tr("选择游戏", "Choose game"))
        self.slot_label.setText(tr("AI 控制", "AI teammate"))
        self.slot.setAccessibleName(self.slot_label.text())
        self.slot.setToolTip(tr("选择队伍中的一名队友。只有该号位出战后才会接入。",
                                "Choose one party slot. Voice connects when that teammate joins."))
        with QSignalBlocker(self.slot):
            slot = self.slot.currentData() or 1
            self.slot.clear()
            for number in range(1, 11):
                self.slot.addItem(_teammate(number), number)
            self.slot.setCurrentIndex(self.slot.findData(slot))
        self.name_label.setText(tr("称呼", "Nickname"))
        self.name.setAccessibleName(self.name_label.text())
        self.name.setPlaceholderText(tr("选填，2–16 个汉字或英文字母", "Optional, 2–16 Chinese or English letters"))
        self.name_info.setText(tr("用于对话和唤醒，不改角色名。", "For chat and wake word only."))
        self.name.setToolTip(tr("留空使用默认称呼。请避开号位和指令词。",
                                "Leave blank for the default. Avoid party numbers and command words."))
        self.enable.setText(tr("一键配置语音", "Set up voice"))
        self.auto.setText(self.host.chk_voice.text())
        self.launch.setText(tr("启动游戏", "Launch game"))
        self.disable.setText(tr("关闭授权", "Disable access"))
        self.mode_label.setText(tr("指挥模式", "Control mode"))
        self.tts.setText(tr("Windows 播音", "Windows speech"))
        self.tts.setToolTip(tr("可选，需要中文桌面音色。关闭时仍有字幕。",
                               "Optional. Requires a Chinese SAPI voice. Subtitles remain available."))
        with QSignalBlocker(self.role), QSignalBlocker(self.listen):
            previous, listen = self.role.currentData(), self.listen.currentData()
            self.role.clear()
            self.role.addItem(tr("DSH 对话", "DSH chat"), "dsh")
            self.role.addItem(tr("本地短令", "Commands only"), None)
            self.role.addItem(tr("小岚 · 斥候", "Xiaolan · Scout"), "scout")
            self.role.addItem(tr("岩舟 · 守卫", "Yanzhou · Guard"), "guard")
            self.role.setCurrentIndex(self.role.findData(previous))
            self.listen.clear()
            self.listen.addItem(tr("自由对话", "Hands-free"), "free")
            self.listen.addItem(tr("唤醒续聊", "Wake word"), "wake")
            self.listen.addItem(tr("F3 按键说话", "Hold F3 to talk"), "ptt")
            self.listen.setCurrentIndex(max(0, self.listen.findData(listen)))
        self.role.setAccessibleName(tr("游戏语音模式", "Game voice mode"))
        self.role.setToolTip(tr("选 DSH 对话可免按键。小岚、岩舟和本地短令仅在本机处理。",
                                "Choose DSH chat for hands-free use. Other modes run locally."))
        self.listen_label.setText(tr("收音方式", "Voice input"))
        self.listen.setAccessibleName(self.listen_label.text())
        self.share.setText(tr("允许向 DSH 分享语音转写", "Share voice transcripts with DSH"))
        self.share.setToolTip(tr("按游戏目录和收音方式记住。切换模式后需重新勾选。",
                                 "Saved for this game and input mode. Confirm again after switching modes."))
        self.perception_hint.setText(tr(
            "开阔感知 · DSH 可以看到你周围 35 米内未交战的敌人，可能提前发现隐藏敌人。",
            "Open perception · DSH can see unengaged enemies within 35 m of you, including hidden ones."))
        self.download.setText(tr("下载 DSH", "Get DSH"))
        self.download.setToolTip(DSH_URL)
        self.guide.setText(tr("配置教程", "Setup guide"))
        for button, (zh, en, url) in zip(self.links, LINKS):
            button.setText(tr(zh, en))
            button.setToolTip(url)
        self.show_report(self.report)
        self.refresh()

    def _input_hint(self):
        who = _teammate(self.slot.currentData() or 1, self.name.text().strip())
        if self.role.currentData() == "dsh":
            if not self.share.isChecked():
                return tr(f"{who} · DSH 仅文字，不开麦。在语音窗口打字并按回车发送。",
                          f"{who} · DSH is text only. No mic. Type in the voice console and press Enter.")
            if self.listen.currentData() == "free":
                return tr(f"{who} · DSH 自由对话，持续收音并分享转写。/mode A 关闭自主战术。F3 按键说话，F2 静音。",
                          f"{who} · DSH hands-free shares transcripts. /mode A disables autonomous tactics. F3 talks, F2 mutes.")
            if self.listen.currentData() == "wake":
                wake = self.name.text().strip() or "小月"
                return tr(f"{_teammate(self.slot.currentData())} · DSH 持续收音，叫「{wake}」续聊并分享转写。/mode A 关闭自主战术。F2 静音。",
                          f"{_teammate(self.slot.currentData())} · Say {wake} to share transcripts. /mode A disables autonomous tactics. F2 mutes.")
            return tr(f"{who} · DSH 按键对话，出战后按住 F3 说话，松开分享转写。F2 静音。",
                      f"{who} · DSH push-to-talk. Hold F3 and release to share the transcript. F2 mutes.")
        return tr(f"{who} · 出战后按住 F3 说话，本机处理。免按键可在「语音设置」选 DSH 对话。",
                  f"{who} · Local voice. Hold F3 to talk. For hands-free DSH chat, open Voice settings.")

    def _update_teammate(self, target, grant):
        identity = (target.ini_path if target else None, grant)
        if self._identity != identity:
            self._identity = identity
            with QSignalBlocker(self.slot), QSignalBlocker(self.name):
                self.slot.setCurrentIndex(self.slot.findData(grant.slot if grant else 1))
                self.name.setText(grant.name if grant else "")
        example = "一二三四五六七八九十"[(self.slot.currentData() or 1) - 1] + "号回来"
        self.test_hint.setText(tr(
            f"检查时不开麦。试音或试聊时按住 F3 说「{example}」，松开看转写。F2 静音，输入 /quit 退出。试聊仅使用本机示例角色。",
            f"Checks do not record. Hold F3 and say “{example}”, then release. F2 mutes, /quit exits. "
            "The demo uses a local character and cannot control the game."))

    def refresh(self):
        target = self.host.current_target
        valid = bool(target and target.kind in setup.TARGET_EDITIONS)
        busy = self.host._busy
        supplied = voice.bundled()
        self.target_path.setToolTip(str(target.root) if valid else "")
        self.target_path.setText(self.target_path.toolTip() if valid else tr(
            "请选择游戏目录。下方可直接试音。", "Choose a game folder. Offline tests work without one."))
        active = self.child is not None
        enabled = ready = False
        grant = None
        state = tr("首次启动语音时自动授权所选队友并开启开阔感知。单独配置不会开麦。",
                   "First voice launch grants this teammate open perception. Setup alone does not record.")
        if valid:
            try:
                grant = voice.access(target)
                enabled = ready = grant.enabled
                if enabled:
                    saved = _teammate(grant.slot, grant.name)
                    state = tr(f"已授权{saved} · 开阔感知 · 本机端口 {grant.port}",
                               f"{saved} authorized · Open perception · Local port {grant.port}")
                    if grant.legacy_perception:
                        state += tr(" · 下次配置或启动语音时升级旧设置", " · Legacy settings update on voice setup or launch")
            except (OSError, ValueError) as exc:
                state = str(exc)
                enabled = True
        self._update_teammate(target if valid else None, grant)
        error = None
        changes = self.teammate_options()
        if grant and changes:
            try:
                proposed = voice.selected(grant, **changes)
                pending = _teammate(proposed.slot, proposed.name)
                state += tr(f" · 配置或启用语音启动游戏时应用「{pending}」",
                            f" · Set up voice or launch with voice to apply “{pending}”")
            except ValueError as exc:
                error = state = str(exc)
        self.grant_status.setText(state)
        self.setEnabled(not busy)
        self.slot.setEnabled(supplied and not active and (not valid or grant is not None))
        self.name.setEnabled(self.slot.isEnabled())
        self.enable.setEnabled(supplied and grant is not None and not error and not active)
        self.disable.setEnabled(enabled and not active)
        available = supplied and valid and not busy and not active
        self.auto.setEnabled(available)
        self.host.chk_voice.setEnabled(available)
        self.host.btn_voice_settings.setEnabled(not busy)
        dsh = self.role.currentData() == "dsh"
        self.dsh_panel.setVisible(dsh)
        self.share.setEnabled(available)
        self.listen.setEnabled(not active)
        if dsh:
            capture = (tr("允许分享后，按住 F3 收音。", "Sharing uses the mic while you hold F3. ")
                       if self.listen.currentData() == "ptt" else
                       tr("允许分享后，所选队友出战时持续收音。", "Sharing keeps the mic open after that teammate joins. "))
            if self.listen.currentData() in ("free", "wake"):
                capture += tr("默认启用自主战术，即使没说话，战况变化也会消耗模型额度。输入 /mode A 可关闭自主战术。",
                              "Autonomous tactics use model quota on battle events even when silent. /mode A disables them. ")
            self.privacy.setText(capture + tr(
                "附近说话声也可能转写给模型。请先安装并登录 DeepSeek Harness。打字和语音都会发送文字与战况，消耗模型用量。F2 静音。",
                "Nearby speech may also be transcribed and shared. Install DeepSeek Harness and sign in first. "
                "Both typed and voice chats send text and game context and use your model quota. F2 mutes."))
        if active and self.running_target:
            hint = tr("游戏语音已启动。退出游戏时将自动关闭。",
                      "Game voice started. It closes when the game exits.")
        elif active:
            hint = tr("请在试音窗口输入 /quit，再启动游戏。",
                      "Type /quit in the test window before launching.")
        elif not supplied:
            hint = tr("需要完整语音版安装包。", "The full Voice ZIP is required.")
        elif self.auto.isChecked():
            hint = self._input_hint()
        else:
            hint = tr("离线单人，随游戏启停。可在「语音设置」选 DSH 自由对话或本地短令。",
                      "Starts and stops with offline play. Choose hands-free DSH chat or local commands in Voice settings.")
        self.host.voice_hint.setText(hint)
        self.launch.setEnabled(valid and self.host.btn_launch.isEnabled() and not active
                               and (not self.auto.isChecked() or (grant is not None and not error)))
        self.mic.setEnabled(supplied and not active)
        self.chat.setEnabled(supplied and not active and not error)
        self.test.setEnabled(supplied and not active)
        self.role.setEnabled(not active)
        self.tts.setEnabled(not active)
        theme.primary(self.enable, not ready and not self.launch.isEnabled())
        theme.primary(self.launch, self.launch.isEnabled())
        if not active:
            self.session.setText((tr("勾选「启用语音」后再启动游戏。", "Select Enable voice before launching. ")
                                  if not self.auto.isChecked() else "") + self._input_hint())

    def show_report(self, report):
        self.report = report
        self.environment.setToolTip("")
        if not voice.bundled():
            text = tr("缺少语音运行库，请完整解压语音版 ZIP，保留 _internal。",
                      "Voice runtime missing. Extract the full Voice ZIP with _internal.")
        elif not report:
            text = tr("已内置 Python 3.11 和 SenseVoice 中文识别模型。无需安装依赖或填写密钥。",
                      "Python 3.11 and the Mandarin SenseVoice model are included. No account or API key needed.")
        else:
            components = [f"Python {report['python']}", tr("SenseVoice 检查通过", "SenseVoice ready")]
            n = len(report["inputs"])
            components.append(tr(f"{n} 个输入设备", f"{n} inputs") if n else tr(
                "未发现麦克风，请检查声音设置", "No mic found. Check sound settings"))
            if not report["outputs"]:
                components.append(tr("未发现扬声器", "No output device"))
            components.append(tr("中文播音可用", "Chinese speech ready") if report["chinese_voice"] else tr(
                "中文播音不可用，可添加音色或用字幕", "No Chinese speech. Add voices or use subtitles"))
            text = "  ·  ".join(components)
            self.environment.setToolTip("\n".join(report["inputs"] + report["outputs"] + report["voices"]))
        self.environment.setText(text)

    def check(self):
        self.host.busy(True, tr("正在校验模型并检查设备…", "Checking the model and devices…"))
        self.host.run_worker(lambda _: voice.check_environment(), self.show_report)

    def start(self, mode):
        try:
            demo = dict(slot=self.slot.currentData(), name=self.name.text().strip()) if mode == "role" else {}
            self.child = voice.start(mode, self.host.current_target, role=self.launch_options()["role"],
                                     tts=self.tts.isChecked(), **demo)
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, self.local_title.text(), str(exc))
            return
        self.running_target = None
        self.timer.start()
        self.refresh()
        self.session.setText(tr(
            "试音窗口已打开。按住 F3 说话，松开看结果。输入 /quit 并回车后可启动游戏。",
            "Test window open. Hold F3 to speak. Type /quit and press Enter before starting game voice."))

    def track_game(self, child, report):
        self.child = child
        self.running_target = self.host.current_target.root
        if report:
            self.show_report(report)
        self.timer.start()
        self.refresh()
        self.session.setText(self._input_hint() + tr("在语音窗口输入 /quit 可提前结束本次语音。",
                                                       " Type /quit in the console to stop early."))
        self.host.statusBar().showMessage(self.host.voice_hint.text())

    def poll(self):
        if self.child is None:
            return
        status = self.child.poll()
        if status is not None:
            self.timer.stop()
            game = self.running_target is not None
            self.child = None
            self.running_target = None
            self.refresh()
            if game and status == 3:
                message = tr("两分钟内未检测到本次游戏进程，语音已关闭。请检查游戏是否成功启动。",
                             "No matching game appeared in two minutes. Voice closed. Check game startup.")
            elif status:
                message = tr("语音窗口已退出。请在语音助手检查环境和配置。", "Voice closed. Check Voice Assistant.")
            elif game:
                message = tr("本次游戏语音已关闭。", "Game voice has closed.")
            else:
                return
            self.host.setup_log(message)
            self.host.statusBar().showMessage(message)
            if status:
                self.session.setText(message)

    def allow_game(self, target, plan, with_voice):
        self.poll()
        if self.child:
            QMessageBox.warning(self, self.launch.text(), tr(
                "当前语音窗口仍在运行，请先结束本次语音。", "A voice session is open. End it first."))
            return False
        if not with_voice:
            return True
        try:
            voice.require_single_player(target, plan)
            voice.selected(voice.access(target), **self.teammate_options())
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, self.launch.text(), str(exc))
            return False
        return True

    def revoke(self):
        if QMessageBox.question(self, self.disable.text(), tr(
                "关闭当前游戏的 Agent 授权并恢复旧版连接？请先退出游戏和语音。将清除号位、称呼、感知、端口和目录设置，保留私有密钥。",
                "Disable Agent and restore legacy IPC for this game? Exit voice and the game first. "
                "This clears slots, nickname, perception, port and directory settings. The private key is kept."),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            voice.disable(self.host.current_target)
            self.share.setChecked(False)
            self.auto.setChecked(False)
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, self.disable.text(), str(exc))
        self.refresh()

    def open_link(self, url):
        try:
            if url.startswith("ms-settings:"):
                os.startfile(url)
                return
            if QDesktopServices.openUrl(QUrl(url)):
                return
        except OSError:
            pass
        QMessageBox.information(self, self.guide.text(), tr(
            "请按 Win + R，粘贴以下地址并回车。\n", "Press Win + R and open this address.\n") + url)

    def show_guide(self):
        doc = setup.payload_dir() / "shared/docs/voice/setup.md"
        try:
            content = doc.read_text("utf-8")
        except OSError as exc:
            QMessageBox.warning(self, self.guide.text(), str(exc))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(self.guide.text())
        dialog.resize(770, 590)
        layout = QVBoxLayout(dialog)
        reader = QTextBrowser()
        reader.setOpenLinks(False)
        reader.anchorClicked.connect(lambda link: self.open_link(link.toString()) if link.scheme() == "https" else None)
        reader.setMarkdown(content)
        layout.addWidget(reader, 1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        dialog.exec()
