"""Exercise the actual profile selected by Setup, including upgrade and uninstall."""
import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import er_echo_setup as setup
import profile_export_gui as gui


def read(path):
    return tomllib.loads(path.read_text(encoding="utf-8-sig"))


class MixedInstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "Game with spaces"
        self.root.mkdir()
        self.me3 = self.root / "me3.exe"
        for entry in ("eldenring.exe", "modengine2_launcher.exe", "me3.exe"):
            (self.root / entry).touch()
        self.target = setup.probe(self.root)
        self.log = lambda _: None
        self.payload = Path(tmp.name) / "payload"
        (self.payload / "shared").mkdir(parents=True)
        (self.payload / "shared/er_echo.dll").write_bytes(b"fixture")
        (self.payload / "me2/plugin/mod").mkdir(parents=True)
        (self.payload / "me2/plugin/launch-er-echo.bat").touch()
        self.dll = self.root / "其他 mod #1" / "ermerchant.dll"
        self.dll.parent.mkdir()
        self.dll.touch()
        self.me3cfg = self.root / "er-echo.me3"
        self.me2cfg = self.root / "config-er-echo.toml"
        self.main = self.root / "config_eldenring.toml"
        profiles = patch("er_echo_setup._configure_profiles", return_value=[])
        profiles.start()
        self.addCleanup(profiles.stop)

    def install(self, mode):
        if mode == "me2":
            setup.install_me2(self.target, None, self.payload, self.log)
        else:
            setup.install_vanilla_me3(self.target, None, self.payload, self.log, self.me3)
        plan = setup.plan_launch(self.root, me3_path=self.me3)
        self.assertTrue(plan.ok, plan.reason)
        self.assertEqual(plan.loader_config, self.me2cfg if mode == "me2" else self.me3cfg)
        return plan

    def test_reinstall_and_uninstall_preserve_vanilla_me3(self):
        original = (setup._VANILLA_HEADER + '\n# custom profile\n[[package]]\nid = "map"\n'
                    'path = "./map"\n\n[[natives]]\npath = "./existing.dll"\n')
        self.me3cfg.write_text(original, encoding="utf-8")
        plan = self.install("me3")
        self.assertIn("--online=false", plan.command)
        self.assertTrue(setup.add_mod_dll(plan, self.dll, self.log))
        self.assertFalse(setup.add_mod_dll(plan, self.dll, self.log))
        after = self.me3cfg.read_bytes()
        self.install("me3")
        self.assertEqual(self.me3cfg.read_bytes(), after)
        self.assertEqual(len(read(self.me3cfg)["package"]), 2)
        self.assertEqual(len(read(self.me3cfg)["natives"]), 3)
        setup.uninstall(str(self.root), self.log)
        remaining = read(self.me3cfg)
        self.assertEqual(remaining["package"], tomllib.loads(original)["package"])
        self.assertEqual([x["path"] for x in remaining["natives"]],
                         ["./existing.dll", self.dll.relative_to(self.root).as_posix()])
        self.assertIn("# custom profile", self.me3cfg.read_text(encoding="utf-8"))

    def test_legacy_me3_profile_keeps_later_mods(self):
        extra = '\n[[natives]]\npath = "./ermerchant.dll"\n'
        self.me3cfg.write_text(setup._OLD_VANILLA_PROFILE + extra, encoding="utf-8")
        self.install("me3")
        setup.uninstall(str(self.root), self.log)
        self.assertEqual(read(self.me3cfg), tomllib.loads(setup._VANILLA_HEADER + extra))

    def test_me3_conflicts_are_detected_before_writing_files(self):
        for entry in ('[[package]]\nid = "er-echo"\npath = "./other"\n',
                      '[[natives]]\npath = "./mods/ER-Echo/er_echo.dll"\nenabled = false\n',
                      '[[natives]]\npath = "./er_echo.dll"\n',
                      '[[natives]\npath = "./syntax.dll"\n'):
            with self.subTest(entry=entry):
                self.me3cfg.write_text(setup._VANILLA_HEADER + entry, encoding="utf-8")
                before = self.me3cfg.read_bytes()
                with self.assertRaises(ValueError):
                    self.install("me3")
                self.assertEqual(self.me3cfg.read_bytes(), before)
                self.assertFalse(self.target.plugin_dir.exists())

    def test_me2_uses_dedicated_config_and_leaves_later_main_edits_intact(self):
        original = ('[modengine]\nexternal_dlls = [\n  "other.dll", # keep this\n]\n'
                    '[extension.mod_loader]\nenabled = true\nmods = [{path="other"},]\n')
        self.main.write_text(original, encoding="utf-8")
        self.me2cfg.write_text(original, encoding="utf-8")
        plan = self.install("me2")
        self.assertTrue(setup.add_mod_dll(plan, self.dll, self.log))
        self.assertFalse(setup.add_mod_dll(plan, self.dll, self.log))
        self.assertIn("config-er-echo.toml", " ".join(plan.notes))
        self.assertNotIn("ermerchant", self.main.read_text(encoding="utf-8"))
        data = self.main.read_text(encoding="utf-8")
        self.main.write_text(data.replace('"other.dll"', '"later.dll"'), encoding="utf-8")
        self.install("me2")
        self.assertEqual(len(read(self.me2cfg)["modengine"]["external_dlls"]), 3)
        setup.uninstall(str(self.root), self.log)
        self.assertEqual(read(self.main), tomllib.loads(original.replace("other.dll", "later.dll")))
        self.assertIn("# keep this", self.main.read_text(encoding="utf-8"))
        self.assertEqual(read(self.me2cfg)["modengine"]["external_dlls"],
                         [self.dll.relative_to(self.root).as_posix(), "other.dll"])
        self.assertTrue(self.dll.exists())
        self.assertEqual(read(self.me2cfg)["extension"]["mod_loader"]["mods"], [{"path": "other"}])

    def test_reinstall_detects_an_additional_echo_copy_even_with_a_valid_entry(self):
        self.install("me3")
        current = self.me3cfg.read_text(encoding="utf-8")
        for conflict in ('[[natives]]\npath = "./er_echo.dll"\n',
                         '[[package]]\nid = "er-echo"\npath = "./custom"\n'):
            with self.subTest(conflict=conflict):
                self.me3cfg.write_text(current + conflict, encoding="utf-8")
                before = self.me3cfg.read_bytes()
                self.assertFalse(setup.plan_launch(self.root, me3_path=self.me3).ok)
                with self.assertRaises(ValueError):
                    self.install("me3")
                self.assertEqual(self.me3cfg.read_bytes(), before)

    def test_me2_bad_tables_or_duplicate_assets_do_not_touch_the_installation(self):
        for value in ('modengine = 1', 'extension = false', '[modengine]\nexternal_dlls = 1',
                      '[extension.mod_loader]\nmods = [{path="mods/ER-Echo/mod"},'
                      ' {path="./mods/ER-Echo/mod"}]'):
            with self.subTest(value=value):
                self.me2cfg.write_text(value, encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.install("me2")
                self.assertFalse(self.target.plugin_dir.exists())
                self.assertEqual(self.me2cfg.read_text(encoding="utf-8"), value)

    def test_me2_uninstall_preserves_user_comments(self):
        self.install("me2")
        with self.me2cfg.open("a", encoding="utf-8") as stream:
            stream.write("\n# personal mod list\n")
        setup.uninstall(str(self.root), self.log)
        self.assertIn("# personal mod list", self.me2cfg.read_text(encoding="utf-8"))
        self.assertEqual(read(self.me2cfg)["modengine"]["external_dlls"], [])

    def test_duplicate_other_native_does_not_get_silently_accepted(self):
        plan = self.install("me3")
        setup.add_mod_dll(plan, self.dll, self.log)
        with self.me3cfg.open("a", encoding="utf-8") as stream:
            stream.write('\n[[natives]]\npath = "./extra/ermerchant.dll"\n')
        before = self.me3cfg.read_bytes()
        with self.assertRaises(ValueError):
            setup.add_mod_dll(plan, self.dll, self.log)
        self.assertEqual(self.me3cfg.read_bytes(), before)

    def test_me2_clean_uninstall_restores_the_exact_file(self):
        original = b'[modengine]\r\nexternal_dlls = ["other.dll",]\r\n'
        self.main.write_bytes(original)
        self.install("me2")
        self.install("me2")
        setup.uninstall(str(self.root), self.log)
        self.assertEqual(self.main.read_bytes(), original)
        self.assertFalse(self.me2cfg.exists())

    def test_me2_avoids_duplicate_manual_dll_and_preserves_disabled_settings(self):
        original = '[modengine]\nexternal_dlls = ["er_echo.dll"]\n'
        self.main.write_text(original, encoding="utf-8")
        self.install("me2")
        self.assertEqual(read(self.main), tomllib.loads(original))
        self.me2cfg.write_text('[extension.mod_loader]\nenabled = false\n', encoding="utf-8")
        with self.assertRaises(ValueError):
            self.install("me2")
        self.assertFalse(read(self.me2cfg)["extension"]["mod_loader"]["enabled"])

    def test_disabled_other_dll_remains_disabled(self):
        self.me3cfg.write_text(setup._VANILLA_HEADER + '\n[[natives]]\n'
                               'path = "./其他 mod #1/ermerchant.dll"\nenabled = false\n',
                               encoding="utf-8")
        plan = self.install("me3")
        before = self.me3cfg.read_bytes()
        with self.assertRaises(ValueError):
            setup.add_mod_dll(plan, self.dll, self.log)
        with self.assertRaises(ValueError):
            setup.add_mod_dll(plan, self.target.plugin_dir / "er_echo.dll", self.log)
        self.assertEqual(self.me3cfg.read_bytes(), before)

    def test_manual_import_detects_the_root_ini_only(self):
        ini = self.root / "er_echo.ini"
        ini.write_text("[clone]\nprofiles=profiles/builtin_sanvenir.json\n", encoding="utf-8")
        self.assertIsNone(gui.manual_ini(self.target))
        (self.root / "er_echo.dll").touch()
        self.assertEqual(gui.manual_ini(self.target), ini)
        profile = self.root / "profiles/slot1.json"
        value, backup = gui.write_profiles(ini, [profile])
        self.assertEqual(value, "profiles/slot1.json,profiles/builtin_sanvenir.json")
        _, second = gui.write_profiles(ini, [profile])
        self.assertNotEqual(backup, second)
        self.assertNotIn("slot1", backup.read_text(encoding="utf-8"))

    def test_manual_import_picks_tables_for_the_selected_save(self):
        for name in ("ER0000.cnv", "ER0000.CNV.co2", "older.cnv.co2.BAK", "older.cnv.bak"):
            self.assertEqual(gui.manual_save_edition(Path(name), self.target), "convergence")
        conv = self.root / "ConvergenceER"
        (conv / "me3/Windows").mkdir(parents=True)
        (conv / "mod").mkdir()
        (conv / "me3/Windows/me3.exe").touch()
        (conv / "me3/convergence.me3").write_text('savefile = "custom.mod"\n', encoding="utf-8")
        target = setup.probe(conv)
        self.assertEqual(gui.manual_save_edition(Path("custom.mod.bak"), target), "convergence")
        self.assertEqual(gui.manual_save_edition(Path("ER0000.sl2"), target), "vanilla")
        saves = self.root / "EldenRing" / "test"
        saves.mkdir(parents=True)
        vanilla, custom = saves / "ER0000.sl2", saves / "custom.mod"
        vanilla.touch()
        custom.touch()
        with patch.dict(os.environ, APPDATA=str(self.root)):
            self.assertEqual(gui.manual_default_save(self.target), vanilla)
            self.assertEqual(gui.manual_default_save(target), custom)

    def test_save_selftest_and_manual_import_use_the_bundled_edition(self):
        save = self.root / "ER0000.cnv.co2"
        bundle = self.root / "_internal"
        tables = bundle / "payload/tables/convergence"
        tables.mkdir(parents=True)
        row = {"slot": 1, "ch": {"name": "Hero", "complete": True, "level": 17}}
        with (patch.object(sys, "_MEIPASS", str(bundle), create=True),
              patch.object(gui.core, "pick_default_save", return_value=save),
              patch.object(gui, "lookup_tables") as lookup,
              patch.object(gui, "scan_save", return_value=[row])):
            self.assertEqual(gui.selftest(str(self.root / "selftest.json")), 0)
            lookup.assert_called_once_with(tables)

    def test_manual_reimport_keeps_previous_progress_and_rejects_archive_config(self):
        folder = self.root / "profiles"
        folder.mkdir()
        original = folder / "slot2_Hero.json"
        original.write_bytes(b'{"level":300}')
        row = {"slot": 2, "ch": {"name": "Hero", "complete": True}, "payload": b""}
        with patch.object(gui.core, "build_profile", return_value={"level": 1}):
            new, = gui.export_profiles(self.root / "test.sl2", [row], folder, keep_existing=True)
        self.assertNotEqual(new, original)
        self.assertEqual(original.read_bytes(), b'{"level":300}')
        self.assertEqual(gui.archives.read_json(new), {"level": 1})
        ini = self.root / "er_echo.ini"
        data = b"[clone]\narchive_roster=archive/roster.json\nprofiles=\n"
        ini.write_bytes(data)
        with self.assertRaises(ValueError):
            gui.write_profiles(ini, [new])
        self.assertEqual(ini.read_bytes(), data)


class LauncherEnvironmentTests(unittest.TestCase):
    def test_only_frozen_runtime_paths_are_removed(self):
        base = Path.cwd() / "_internal"
        custom = str(base.parent / "_internal-custom")
        env = {"PATH": os.pathsep.join([str(base), str(base / "PySide6"), custom]),
               "QT_PLUGIN_PATH": str(base / "PySide6/plugins"),
               "QML2_IMPORT_PATH": custom, "CUSTOM": str(base)}
        child = setup._loader_environment(base, env)
        self.assertEqual(child, {"PATH": custom, "QML2_IMPORT_PATH": custom, "CUSTOM": str(base)})
        self.assertIn("QT_PLUGIN_PATH", env)

    @unittest.skipUnless(os.name == "nt", "Windows loader")
    def test_failed_launch_restores_the_environment_for_both_launch_paths(self):
        import ctypes
        kernel = ctypes.windll.kernel32
        def dll_dir():
            buffer = ctypes.create_unicode_buffer(32768)
            kernel.GetDllDirectoryW(len(buffer), buffer)
            return buffer.value
        original = dll_dir()
        base = Path.cwd() / "runtime"
        with patch.object(sys, "_MEIPASS", str(base), create=True), \
                patch.dict(os.environ, QT_PLUGIN_PATH=str(base / "plugins")):
            try:
                kernel.SetDllDirectoryW(str(base))
                for elevated in (False, True):
                    with self.assertRaises(RuntimeError):
                        with setup._loader_runtime(elevated) as env:
                            self.assertEqual(dll_dir(), "")
                            self.assertNotIn("QT_PLUGIN_PATH", env)
                            self.assertEqual("QT_PLUGIN_PATH" in os.environ, not elevated)
                            raise RuntimeError("loader failed")
                    self.assertEqual(Path(dll_dir()), base)
                    self.assertEqual(os.environ["QT_PLUGIN_PATH"], str(base / "plugins"))
            finally:
                kernel.SetDllDirectoryW(original or None)
