"""Offscreen Voice Assistant preferences. No model, device, registry or game."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

try:
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QPushButton
except ImportError:
    QApplication = None
else:
    import er_echo_setup as setup
    import voice_gui as gui


@unittest.skipIf(QApplication is None, "PySide6 required for offscreen Setup tests")
class VoicePreferences(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["ER-Echo-test", "-platform", "offscreen"])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = QSettings(str(root / "prefs.ini"), QSettings.IniFormat)
        self.enterContext(patch.object(gui.voice, "bundled", return_value=True))
        self.start = self.enterContext(patch.object(gui.voice, "start"))
        self.open = self.enterContext(patch.object(gui.VoiceTab, "open_link"))
        self.addCleanup(setup.set_ui_lang, setup.ui_lang())
        setup.set_ui_lang("zh")
        self.open_tab()

    def open_tab(self):
        self.host = SimpleNamespace(
            chk_voice=QCheckBox("启用语音"), btn_voice_settings=QPushButton(), btn_launch=QPushButton(),
            voice_hint=QLabel(), current_target=setup.Target(setup.KIND_ME2, Path(self.settings.fileName()).parent / "game"),
            setup_launch=Mock(), _busy=False)
        self.tab = gui.VoiceTab(self.host)
        self.addCleanup(self.tab.close)
        self.addCleanup(self.tab.timer.stop)
        self.tab.retranslate()
        self.tab.resize(1000, 535)
        self.tab.show()
        self.app.processEvents()

    def select(self, role, listen="free"):
        self.tab.role.setCurrentIndex(self.tab.role.findData(role))
        self.tab.listen.setCurrentIndex(self.tab.listen.findData(listen))

    def grant(self, slots, name=""):
        target = self.host.current_target
        target.plugin_dir.mkdir(parents=True, exist_ok=True)
        content = f"[agent]\nenabled=true\nslots={slots}\nname={name}\nperception=open\n"
        target.ini_path.write_text(content, encoding="utf-8")
        self.tab.refresh()
        self.assertEqual(target.ini_path.read_text("utf-8"), content)

    def test_new_companion_and_local_trial_use_the_selected_slot_and_nickname(self):
        tab = self.tab
        self.assertEqual(tab.slot.currentData(), 1)
        self.assertEqual([tab.slot.itemData(i) for i in range(tab.slot.count())], list(range(1, 11)))
        self.assertIn("一号回来", tab.test_hint.text())
        self.assertEqual(tab.name.text(), "")
        self.select("dsh", "wake")
        tab.auto.click()
        tab.share.click()
        tab.slot.setCurrentIndex(tab.slot.findData(10))
        tab.name.setText("  绯月  ")
        self.assertEqual(tab.teammate_options(), {"slot": 10, "name": "绯月"})
        self.assertIn("十号回来", tab.test_hint.text())
        self.assertIn("叫「绯月」", tab.session.text())
        self.assertIn("十号", self.host.voice_hint.text())
        setup.set_ui_lang("en")
        tab.retranslate()
        self.assertIn("Slot 10", tab.session.text())
        self.assertIn("绯月", tab.session.text())
        self.assertEqual(tab.launch_options()["name"], "绯月")
        self.assertEqual(tab.launch_options()["slot"], 10)
        self.assertTrue(tab.launch_options()["share_transcript"])
        self.assertFalse(self.host.current_target.ini_path.exists())
        tab.chat.click()
        self.start.assert_called_once_with("role", self.host.current_target,
                                           role=None, tts=False, slot=10, name="绯月")
        self.assertFalse(tab.name.isEnabled())
        self.assertFalse(tab.slot.isEnabled())

    def test_existing_grant_is_authoritative_and_can_be_explicitly_edited(self):
        self.grant(2, "白露")
        tab = self.tab
        self.assertEqual(tab.slot.currentData(), 2)
        self.assertEqual(tab.name.text(), "白露")
        self.assertEqual(tab.teammate_options(), {})
        self.assertIn("已授权二号", tab.grant_status.text())
        tab.slot.setCurrentIndex(tab.slot.findData(1))
        tab.name.clear()
        tab.refresh()
        self.assertIn("应用「一号」", tab.grant_status.text())
        self.assertEqual(tab.teammate_options(), {"slot": 1, "name": ""})
        self.assertIn("slots=2", self.host.current_target.ini_path.read_text("utf-8"))
        self.grant(4, "霜月")
        self.assertEqual(tab.teammate_options(), {})
        self.assertEqual(tab.slot.currentData(), 4)
        self.assertEqual(tab.name.text(), "霜月")
        tab.name.setText("暮云")
        self.assertEqual(tab.teammate_options(), {"name": "暮云"})
        self.host.current_target = setup.Target(setup.KIND_ME2, self.host.current_target.root.parent / "other")
        tab.refresh()
        self.assertEqual(tab.slot.currentData(), 1)
        self.assertEqual(tab.name.text(), "")
        self.assertEqual(tab.teammate_options(), {})

    def test_invalid_name_blocks_voice_but_not_game_only_launch(self):
        tab = self.tab
        self.host.chk_voice.click()
        for bad in ("二号", "小", "a" * 17, "回来", "A♥"):
            with self.subTest(bad=bad):
                tab.name.setText(bad)
                self.assertFalse(tab.enable.isEnabled())
                self.assertFalse(tab.launch.isEnabled())
                self.assertFalse(tab.chat.isEnabled())
                self.assertIn("16", tab.grant_status.text())
                self.assertTrue(tab.allow_game(self.host.current_target, None, False))
        tab.name.clear()
        self.assertTrue(tab.enable.isEnabled())
        self.assertTrue(tab.launch.isEnabled())
        self.assertTrue(tab.chat.isEnabled())

    def test_group_grant_is_not_silently_replaced_by_one_companion(self):
        self.grant("1,2")
        tab = self.tab
        self.assertIn("多号位", tab.grant_status.text())
        self.assertFalse(tab.enable.isEnabled())
        self.assertFalse(tab.slot.isEnabled())
        self.assertFalse(tab.name.isEnabled())
        self.assertTrue(tab.disable.isEnabled())
        self.assertEqual(tab.teammate_options(), {})

    def test_existing_local_modes_and_unknown_values_keep_push_to_talk(self):
        tab = self.tab
        self.assertIsNone(tab.role.currentData())
        self.assertFalse(tab.auto.isChecked())
        self.assertIn("DSH", self.host.voice_hint.text())
        for role in ("guard", "scout", "", "unknown"):
            with self.subTest(role=role):
                self.settings.setValue("game/role", role)
                self.settings.setValue("game/listen", "free")
                self.settings.setValue("game/dsh_consent", "free")
                tab.restore_mode(self.settings, "game")
                self.assertFalse(tab.share.isChecked())
                self.assertTrue(tab.dsh_panel.isHidden())
                self.assertEqual(tab.launch_options(), dict(role=role if role in ("guard", "scout") else None,
                    provider=None, listen="ptt", share_transcript=False, tts=False))
        self.start.assert_not_called()

    def test_only_explicit_consent_activates_the_selected_input(self):
        tab = self.tab
        self.host.chk_voice.click()
        self.assertTrue(tab.auto.isChecked())
        tab.role.setCurrentIndex(tab.role.findData("dsh"))
        self.assertEqual(tab.listen.currentData(), "free")
        self.assertTrue(tab.dsh_panel.isVisible())
        self.assertIn("持续收音", tab.privacy.text())
        self.assertIn("附近", tab.privacy.text())
        self.assertIn("模型用量", tab.privacy.text())
        tab.tts.setChecked(True)
        for listen, cue in (("free", "自由对话"), ("wake", "小月"), ("ptt", "F3"), ("free", "自由对话")):
            with self.subTest(listen=listen):
                self.select("dsh", listen)
                self.assertIn("仅文字", self.host.voice_hint.text())
                self.assertFalse(tab.share.isChecked())
                self.assertEqual(tab.launch_options(), dict(role=None, provider="dsh", listen="ptt",
                                                            share_transcript=False, tts=True))
                tab.share.click()
                self.assertIn(cue, self.host.voice_hint.text())
                self.assertIn("F2", self.host.voice_hint.text())
                self.assertEqual(tab.launch_options(), dict(role=None, provider="dsh", listen=listen,
                                                            share_transcript=True, tts=True))
        self.select("guard")
        self.assertFalse(tab.launch_options()["share_transcript"])
        self.select("dsh")
        self.assertFalse(tab.share.isChecked())
        self.start.assert_not_called()

    def test_open_perception_has_no_switch_and_never_implies_mic_consent(self):
        self.select("dsh")
        tab = self.tab
        self.assertIn("35", tab.perception_hint.text())
        self.assertIn("未交战", tab.perception_hint.text())
        self.assertIn("/mode A", tab.privacy.text())
        self.assertFalse(any("感知" in item.text() for item in tab.findChildren(QCheckBox)))
        self.assertNotIn("perception", tab.launch_options())
        self.assertFalse(tab.launch_options()["share_transcript"])
        first = self.host.current_target
        first.plugin_dir.mkdir(parents=True)
        first.ini_path.write_text("[agent]\nenabled=true\nslots=2\nperception=shared\n", encoding="utf-8")
        tab.refresh()
        self.assertIn("开阔感知", tab.grant_status.text())
        self.assertIn("升级", tab.grant_status.text())
        self.assertIn("perception=shared", first.ini_path.read_text())
        self.host.current_target = setup.Target(setup.KIND_ME2, first.root.parent / "other")
        tab.refresh()
        self.assertNotIn("升级", tab.grant_status.text())
        self.assertFalse(tab.share.isChecked())

    def test_consent_is_scoped_to_one_game_and_one_valid_input(self):
        tab = self.tab
        self.select("dsh", "wake")
        tab.share.click()
        tab.save_mode(self.settings, "gameA")
        self.settings.sync()
        for key in ("gameB", None, "gameA"):
            tab.restore_mode(self.settings, key)
            self.assertEqual(tab.share.isChecked(), key == "gameA")
        self.assertEqual(tab.listen.currentData(), "wake")
        setup.set_ui_lang("en")
        tab.retranslate()
        self.assertTrue(tab.share.isChecked())
        self.assertEqual(tab.listen.currentData(), "wake")
        self.assertEqual(tab.role.currentData(), "dsh")
        self.assertIn("DSH", tab.share.text())
        for value in ("ptt", "bad", ""):
            self.settings.setValue("gameA/listen", value)
            tab.restore_mode(self.settings, "gameA")
            self.assertFalse(tab.share.isChecked())
        self.settings.remove("gameA/listen")
        self.settings.remove("gameA/dsh_consent")
        tab.restore_mode(self.settings, "gameA")
        self.assertFalse(tab.share.isChecked())
        self.assertEqual(tab.listen.currentData(), "free")
        self.assertEqual(tab.launch_options()["provider"], "dsh")

    def test_local_trial_and_download_do_not_share_the_selected_dsh_mode(self):
        self.select("dsh")
        self.tab.share.click()
        self.tab.download.click()
        self.open.assert_called_once_with(gui.DSH_URL)
        self.tab.chat.click()
        self.start.assert_called_once_with("role", self.host.current_target, role=None, tts=False,
                                           slot=1, name="")
        self.assertFalse(self.tab.share.isEnabled())
        self.assertFalse(self.tab.listen.isEnabled())
        self.assertFalse(self.tab.role.isEnabled())

    def test_close_and_reopen_never_carries_consent_to_another_folder_or_mode(self):
        def reopen(save_key, restore_key):
            self.tab.save_mode(self.settings, save_key)
            self.settings.sync()
            self.tab.close()
            self.settings = QSettings(self.settings.fileName(), QSettings.IniFormat)
            self.open_tab()
            self.tab.restore_mode(self.settings, restore_key)
            return self.tab.launch_options()

        self.select("dsh", "ptt")
        self.tab.share.click()
        a = self.tab.launch_options()
        self.assertTrue(a["share_transcript"])
        self.assertFalse(reopen("A", "B")["share_transcript"])
        self.select("dsh", "free")
        self.assertEqual(reopen("B", "A"), a)
        self.select("dsh", "free")
        self.assertFalse(reopen("A", "A")["share_transcript"])
        self.tab.share.click()
        self.assertTrue(reopen("A", "A")["share_transcript"])
        self.assertFalse(reopen("A", "B")["share_transcript"])
        self.assertEqual(reopen("B", "A")["listen"], "free")
        self.select("scout")
        self.assertFalse(reopen("A", "A")["share_transcript"])
        self.select("dsh")
        self.assertFalse(self.tab.share.isChecked())
